# Prod compute-worker service (ADR-018 third Rivus service; port 8001).
#
# Ported from the staging compute worker (infra/aws/modules/aws_batch_runtime/
# compute_worker.tf, restored by ADR-061/#801) into prod's flat layout, per
# ADR-069. Prod's active runtime is exclusively ECS Express Mode: the public
# server and the agent worker are both aws_ecs_express_gateway_service resources
# (the classic Fargate+ALB surface in ecs.tf is intentionally commented out and
# prod has no ECS cluster). The managed Express server has no attachment to this
# account's VPC, so an internal ALB in the private subnets — the staging
# transport — would be unreachable from it, and Express services do not mount
# EFS. The compute worker therefore mirrors the trading worker EXACTLY: an
# Express service with a managed public HTTPS endpoint, protected by the shared
# RIVUS_INTERNAL_SERVICE_TOKEN, whose ingress_paths[0].endpoint is wired into
# both the server and the agent worker as COMPUTE_WORKER_URL. This is the same
# transport by which the server already reaches the agent and trading workers.
#
# Flag-gated behind var.compute_worker_enabled (default false in variables.tf,
# true in terraform.tfvars) so aws-server-apply of the flat root creates it.

locals {
  compute_worker_enabled = var.compute_worker_enabled

  compute_worker_environment = concat(
    module.rivus_worker_env.base_environment,
    local.ecs_datadog_environment,
  )

  compute_worker_secret_environment = [
    for name, value_from in var.ecs_secret_environment : {
      name       = name
      value_from = value_from
    }
  ]

  # COMPUTE_WORKER_URL for the express server and agent worker, derived from the
  # compute worker's managed Express endpoint. A for-comprehension over the (0 or
  # 1) Express instances yields the env entry only when the worker is enabled —
  # no count[0] hazard and a one-directional consumer->worker dependency. Mirrors
  # the trading worker's trading_worker_url_environment idiom.
  compute_worker_url_environment = [
    for svc in aws_ecs_express_gateway_service.compute_worker : {
      name  = "COMPUTE_WORKER_URL"
      value = try(svc.ingress_paths[0].endpoint, "")
    }
  ]
}

resource "aws_cloudwatch_log_group" "compute_worker" {
  count             = local.compute_worker_enabled ? 1 : 0
  name              = "/rivus/ecs-express/${local.cluster_name}/compute-worker"
  retention_in_days = 30

  tags = var.tags
}

resource "aws_iam_role" "compute_worker_execution" {
  count = local.compute_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-compute-worker-execution"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy_attachment" "compute_worker_execution" {
  count      = local.compute_worker_enabled ? 1 : 0
  role       = aws_iam_role.compute_worker_execution[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Execution role: ECS injects the container secret map (var.ecs_secret_environment)
# at task start, so it needs GetSecretValue on exactly those underlying secret
# ARNs (RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN). Same derivation as
# the server/agent-worker/trading-worker execution roles
# (local.ecs_injected_secret_arns). The runtime fetches its own startup groups on
# the task role (PR #626).
resource "aws_iam_role_policy" "compute_worker_execution_secrets" {
  count = local.compute_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-compute-worker-execution-secrets"
  role  = aws_iam_role.compute_worker_execution[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = local.ecs_injected_secret_arns
    }]
  })
}

resource "aws_iam_role" "compute_worker_infrastructure" {
  count = local.compute_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-compute-worker-infra"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy_attachment" "compute_worker_infrastructure" {
  count      = local.compute_worker_enabled ? 1 : 0
  role       = aws_iam_role.compute_worker_infrastructure[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSInfrastructureRoleforExpressGatewayServices"
}

resource "aws_iam_role" "compute_worker_task" {
  count = local.compute_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-compute-worker-task"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

# Task role: mirrors the staging compute worker's task policy
# (aws_batch_runtime/compute_worker.tf) minus the EFS ClientMount/ClientWrite
# grant — the compute worker dispatches backtest/ML/autoresearch/backfill runs as
# AWS Batch jobs against the same compute queue, so it needs the same Batch
# submit/describe/terminate + PassRole + scoped-role-assume surface, plus store
# S3/DynamoDB. Market-data secrets are scoped to exactly the four vendor secrets
# a local-backend cache-miss backfill reads (in aws_batch mode the worker
# dispatches to Batch and loads none); broker/AI/admin secret groups are
# excluded. The two /aws/batch/* log-tail statements are the delta versus the
# trading worker: the compute worker's GET /jobs/{id}/logs endpoint reads Batch
# child CloudWatch streams. No EFS: Express services do not mount the /data
# volume (the dispatched Batch jobs mount it themselves).
resource "aws_iam_role_policy" "compute_worker_task" {
  count = local.compute_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-compute-worker-task"
  role  = aws_iam_role.compute_worker_task[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:DeleteObject",
          "s3:ListBucket",
          "s3:GetBucketLocation",
          "s3:CreateMultipartUpload",
          "s3:UploadPart",
          "s3:CompleteMultipartUpload",
          "s3:AbortMultipartUpload",
        ]
        Resource = [
          aws_s3_bucket.rivus.arn,
          "${aws_s3_bucket.rivus.arn}/*",
        ]
      },
      {
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:Scan",
          "dynamodb:DescribeTable",
          "dynamodb:BatchGetItem",
          "dynamodb:BatchWriteItem",
        ]
        Resource = [
          aws_dynamodb_table.rivus_store.arn,
          "${aws_dynamodb_table.rivus_store.arn}/index/*",
          aws_dynamodb_table.rivus_signals.arn,
          "${aws_dynamodb_table.rivus_signals.arn}/index/*",
        ]
      },
      {
        # The compute worker assumes the per-user scoped role before persisting
        # user-owned evaluation metadata. The target role's session-tagged
        # LeadingKeys policy remains the data-isolation boundary (ADR-038
        # decision 5). The matching trust grant is added to
        # batch_job_scoped_dynamodb in batch.tf.
        Effect   = "Allow"
        Action   = ["sts:AssumeRole", "sts:TagSession"]
        Resource = [aws_iam_role.batch_job_scoped_dynamodb.arn]
      },
      {
        Effect = "Allow"
        Action = [
          "batch:DescribeJobs",
          "batch:DescribeJobDefinitions",
          "batch:DescribeJobQueues",
          "batch:ListJobs",
          "batch:TerminateJob",
        ]
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = "batch:SubmitJob"
        # live_job_queue_arn / paper_job_queue_arn / ingest_job_queue_arn are
        # included conditionally (concat + ternaries, not bare list literals)
        # because each is null when its respective *_queue_enabled flag is false;
        # a null element in an IAM policy Resource list is invalid, and this must
        # keep working if any flag is ever flipped back off.
        Resource = concat(
          [
            module.batch_compute.job_queue_arn,
            "arn:${local.partition}:batch:${var.aws_region}:${local.account_id}:job-definition/${local.cluster_name}-*",
          ],
          module.batch_compute.live_job_queue_arn != null ? [module.batch_compute.live_job_queue_arn] : [],
          module.batch_compute.paper_job_queue_arn != null ? [module.batch_compute.paper_job_queue_arn] : [],
          module.batch_compute.ingest_job_queue_arn != null ? [module.batch_compute.ingest_job_queue_arn] : []
        )
      },
      {
        Effect = "Allow"
        Action = "iam:PassRole"
        Resource = [
          aws_iam_role.batch_job.arn,
          aws_iam_role.batch_job_execution.arn,
        ]
      },
      {
        # Market-data startup scope (rivus/secrets_loader.py
        # load_market_data_secrets, PR #626) — the five market-data secrets (the
        # four US-equity vendor keys plus sec_xbrl, the SEC EDGAR fair-access
        # contact header) for local-backend cache-miss backfill and field
        # prewarm. Derived from local.market_data_secret_names
        # (secretsmanager.tf); broker/AI/admin groups excluded. Mirrors the
        # Batch job role's market-data grant.
        Effect = "Allow"
        Action = ["secretsmanager:GetSecretValue"]
        Resource = [
          for k, s in aws_secretsmanager_secret.rivus : s.arn
          if contains(local.market_data_secret_names, k)
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/rivus/ecs-express/${local.cluster_name}/*"
      },
      # Compute-worker log-tail (GET /jobs/{id}/logs?tail=N) reads Batch child
      # CloudWatch streams; without these the read returns 403 and every failure
      # error arrives with no worker logs. Mirrors staging's compute worker.
      {
        Effect   = "Allow"
        Action   = ["logs:FilterLogEvents", "logs:DescribeLogStreams"]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/aws/batch/*"
      },
      {
        Effect   = "Allow"
        Action   = ["logs:GetLogEvents"]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/aws/batch/*:log-stream:*"
      },
    ]
  })
}

resource "aws_ecs_express_gateway_service" "compute_worker" {
  count                   = local.compute_worker_enabled ? 1 : 0
  service_name            = var.compute_worker_service_name
  execution_role_arn      = aws_iam_role.compute_worker_execution[0].arn
  infrastructure_role_arn = aws_iam_role.compute_worker_infrastructure[0].arn
  task_role_arn           = aws_iam_role.compute_worker_task[0].arn
  cpu                     = tostring(var.compute_worker_cpu)
  memory                  = tostring(var.compute_worker_memory)
  health_check_path       = "/health"

  primary_container {
    image          = trimspace(var.rivus_server_image)
    container_port = 8001
    command        = ["python", "-m", "rivus.compute_worker", "--backend", "aws_batch", "--port", "8001"]

    aws_logs_configuration {
      log_group         = aws_cloudwatch_log_group.compute_worker[0].name
      log_stream_prefix = "compute-worker"
    }

    dynamic "environment" {
      for_each = local.compute_worker_environment
      content {
        name  = environment.value.name
        value = environment.value.value
      }
    }

    dynamic "secret" {
      for_each = local.compute_worker_secret_environment
      content {
        name       = secret.value.name
        value_from = secret.value.value_from
      }
    }
  }

  scaling_target {
    auto_scaling_metric       = var.compute_worker_scaling_metric
    auto_scaling_target_value = var.compute_worker_scaling_target_value
    min_task_count            = var.compute_worker_min_tasks
    max_task_count            = var.compute_worker_max_tasks
  }

  lifecycle {
    precondition {
      condition     = trimspace(var.rivus_server_image) != ""
      error_message = "rivus_server_image must be set when compute_worker_enabled=true."
    }

    precondition {
      condition     = var.compute_worker_max_tasks >= var.compute_worker_min_tasks
      error_message = "compute_worker_max_tasks must be greater than or equal to compute_worker_min_tasks."
    }

    precondition {
      condition     = contains(keys(var.ecs_secret_environment), "RIVUS_INTERNAL_SERVICE_TOKEN")
      error_message = "ecs_secret_environment must include RIVUS_INTERNAL_SERVICE_TOKEN when compute_worker_enabled=true so server->worker calls are authenticated."
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.compute_worker_execution,
    aws_iam_role_policy.compute_worker_execution_secrets,
    aws_iam_role_policy_attachment.compute_worker_infrastructure,
    aws_iam_role_policy.compute_worker_task,
  ]

  tags = var.tags
}
