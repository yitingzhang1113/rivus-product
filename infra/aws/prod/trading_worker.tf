# Prod trading-worker service (ADR-018 fourth Rivus service; port 8003).
#
# Ported from the staging trading worker (infra/aws/modules/aws_batch_runtime/
# trading_worker.tf, restored by ADR-060/#796/#798) into prod's flat layout.
# Prod's active runtime is exclusively ECS Express Mode: the public server and
# the agent worker are both aws_ecs_express_gateway_service resources (the
# classic Fargate+ALB surface in ecs.tf is intentionally commented out and prod
# has no ECS cluster). The managed Express server has no attachment to this
# account's VPC, so an internal ALB in the private subnets — the staging
# transport — would be unreachable from it. The trading worker therefore mirrors
# the agent worker EXACTLY: an Express service with a managed public HTTPS
# endpoint, protected by the shared RIVUS_INTERNAL_SERVICE_TOKEN, whose
# ingress_paths[0].endpoint is wired into the server as TRADING_WORKER_URL. This
# is the same transport by which the server already reaches the agent worker.
#
# Flag-gated behind var.trading_worker_enabled (default false in variables.tf,
# true in terraform.tfvars) so aws-server-apply of the flat root creates it.

locals {
  trading_worker_enabled = var.trading_worker_enabled

  trading_worker_environment = concat(
    module.rivus_worker_env.base_environment,
    local.ecs_datadog_environment,
  )

  trading_worker_secret_environment = [
    for name, value_from in var.ecs_secret_environment : {
      name       = name
      value_from = value_from
    }
  ]

  # TRADING_WORKER_URL for the express server, derived from the trading worker's
  # managed Express endpoint. A for-comprehension over the (0 or 1) Express
  # instances yields the env entry only when the worker is enabled — no count[0]
  # hazard and a one-directional server->worker dependency. Mirrors the staging
  # module's agent_worker_url_environment idiom.
  trading_worker_url_environment = [
    for svc in aws_ecs_express_gateway_service.trading_worker : {
      name  = "TRADING_WORKER_URL"
      value = try(svc.ingress_paths[0].endpoint, "")
    }
  ]
}

resource "aws_cloudwatch_log_group" "trading_worker" {
  count             = local.trading_worker_enabled ? 1 : 0
  name              = "/rivus/ecs-express/${local.cluster_name}/trading-worker"
  retention_in_days = 30

  tags = var.tags
}

resource "aws_iam_role" "trading_worker_execution" {
  count = local.trading_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-trading-worker-execution"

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

resource "aws_iam_role_policy_attachment" "trading_worker_execution" {
  count      = local.trading_worker_enabled ? 1 : 0
  role       = aws_iam_role.trading_worker_execution[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Execution role: ECS injects the container secret map (var.ecs_secret_environment)
# at task start, so it needs GetSecretValue on exactly those underlying secret
# ARNs (RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN). Same derivation as
# the server/agent-worker execution roles (local.ecs_injected_secret_arns). The
# runtime fetches its own startup groups on the task role (PR #626).
resource "aws_iam_role_policy" "trading_worker_execution_secrets" {
  count = local.trading_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-trading-worker-execution-secrets"
  role  = aws_iam_role.trading_worker_execution[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = local.ecs_injected_secret_arns
    }]
  })
}

resource "aws_iam_role" "trading_worker_infrastructure" {
  count = local.trading_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-trading-worker-infra"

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

resource "aws_iam_role_policy_attachment" "trading_worker_infrastructure" {
  count      = local.trading_worker_enabled ? 1 : 0
  role       = aws_iam_role.trading_worker_infrastructure[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSInfrastructureRoleforExpressGatewayServices"
}

resource "aws_iam_role" "trading_worker_task" {
  count = local.trading_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-trading-worker-task"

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

# Task role: intentionally identical in scope to the staging trading worker's
# task policy (aws_batch_runtime/trading_worker.tf) — the trading worker
# dispatches paper/live engine runs as AWS Batch jobs against the same compute
# queue, so it needs the same Batch submit/describe/terminate + PassRole +
# scoped-role-assume surface, plus store S3/DynamoDB. Market-data secrets are
# scoped to exactly the four vendor secrets a local-backend cache-miss backfill
# reads (in aws_batch mode the worker dispatches to Batch and loads none);
# broker/AI/admin secret groups are excluded. No EFS: Express services do not
# mount the /data volume (the dispatched Batch jobs mount it themselves).
resource "aws_iam_role_policy" "trading_worker_task" {
  count = local.trading_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-trading-worker-task"
  role  = aws_iam_role.trading_worker_task[0].id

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
        # The trading worker assumes the per-user scoped role before persisting
        # user-owned records. The target role's session-tagged LeadingKeys
        # policy remains the data-isolation boundary (ADR-038 decision 5). The
        # matching trust grant is added to batch_job_scoped_dynamodb in batch.tf.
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
      {
        # get_engine_logs (GET /jobs/{id}/logs?tail=N) reads Batch child
        # CloudWatch streams; without these the read returns 403 and every
        # running paper/live engine's log poll silently degrades to empty.
        # Mirrors compute_worker's equivalent grant.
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

resource "aws_ecs_express_gateway_service" "trading_worker" {
  count                   = local.trading_worker_enabled ? 1 : 0
  service_name            = var.trading_worker_service_name
  execution_role_arn      = aws_iam_role.trading_worker_execution[0].arn
  infrastructure_role_arn = aws_iam_role.trading_worker_infrastructure[0].arn
  task_role_arn           = aws_iam_role.trading_worker_task[0].arn
  cpu                     = tostring(var.trading_worker_cpu)
  memory                  = tostring(var.trading_worker_memory)
  health_check_path       = "/health"

  primary_container {
    image          = trimspace(var.rivus_server_image)
    container_port = 8003
    command        = ["python", "-m", "rivus.trading_worker", "--backend", "aws_batch", "--port", "8003"]

    aws_logs_configuration {
      log_group         = aws_cloudwatch_log_group.trading_worker[0].name
      log_stream_prefix = "trading-worker"
    }

    dynamic "environment" {
      for_each = local.trading_worker_environment
      content {
        name  = environment.value.name
        value = environment.value.value
      }
    }

    dynamic "secret" {
      for_each = local.trading_worker_secret_environment
      content {
        name       = secret.value.name
        value_from = secret.value.value_from
      }
    }
  }

  scaling_target {
    auto_scaling_metric       = var.trading_worker_scaling_metric
    auto_scaling_target_value = var.trading_worker_scaling_target_value
    min_task_count            = var.trading_worker_min_tasks
    max_task_count            = var.trading_worker_max_tasks
  }

  lifecycle {
    precondition {
      condition     = trimspace(var.rivus_server_image) != ""
      error_message = "rivus_server_image must be set when trading_worker_enabled=true."
    }

    precondition {
      condition     = var.trading_worker_max_tasks >= var.trading_worker_min_tasks
      error_message = "trading_worker_max_tasks must be greater than or equal to trading_worker_min_tasks."
    }

    precondition {
      condition     = contains(keys(var.ecs_secret_environment), "RIVUS_INTERNAL_SERVICE_TOKEN")
      error_message = "ecs_secret_environment must include RIVUS_INTERNAL_SERVICE_TOKEN when trading_worker_enabled=true so server->worker calls are authenticated."
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.trading_worker_execution,
    aws_iam_role_policy.trading_worker_execution_secrets,
    aws_iam_role_policy_attachment.trading_worker_infrastructure,
    aws_iam_role_policy.trading_worker_task,
  ]

  tags = var.tags
}
