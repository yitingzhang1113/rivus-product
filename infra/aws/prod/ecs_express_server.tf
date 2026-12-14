locals {
  express_server_enabled = var.express_server_enabled

  express_server_base_environment = [
    { name = "AWS_REGION", value = var.aws_region },
    { name = "AWS_DEFAULT_REGION", value = var.aws_region },
    { name = "AWS_SECRETS_ENABLED", value = "true" },
    { name = "RIVUS_APP_URL", value = trimsuffix(trimspace(var.rivus_app_url), "/") },
    { name = "RIVUS_BACKEND", value = "dynamodb" },
    { name = "RIVUS_BATCH_JOB_DEFINITION", value = "${local.cluster_name}-autoresearch" },
    { name = "RIVUS_BATCH_JOB_QUEUE", value = module.batch_compute.job_queue_name },
    { name = "RIVUS_CORS_ORIGINS", value = trimspace(var.rivus_cors_origins) != "" ? trimspace(var.rivus_cors_origins) : trimsuffix(trimspace(var.rivus_app_url), "/") },
    { name = "RIVUS_DATA_ROOT", value = "/data" },
    { name = "RIVUS_DYNAMO_SCOPED_ROLE_ARN", value = aws_iam_role.batch_job_scoped_dynamodb.arn },
    { name = "RIVUS_DYNAMO_TABLE", value = aws_dynamodb_table.rivus_store.name },
    { name = "RIVUS_ENV", value = "prod" },
    { name = "RIVUS_FIELD_INGESTION_ASSET_CLASSES", value = "us_equity" },
    { name = "RIVUS_FIELD_INGESTION_ENABLED", value = "true" },
    { name = "RIVUS_FIELD_INGESTION_OWNER_USER_ID", value = "6bb8780e79178be6" },
    { name = "RIVUS_LOG_LEVEL", value = "info" },
    { name = "RIVUS_MCP_PUBLIC_URL", value = trimsuffix(trimspace(var.rivus_mcp_public_url), "/") },
    { name = "RIVUS_S3_BUCKET", value = aws_s3_bucket.rivus.bucket },
    { name = "RIVUS_WORLDVIEW_BAR_BACKFILL_ENABLED", value = "true" },
    { name = "RIVUS_WORLDVIEW_BAR_BACKFILL_OWNER_USER_ID", value = "6bb8780e79178be6" },
    { name = "RIVUS_WORLDVIEW_BAR_BACKFILL_WORLDVIEW_IDS", value = "us_stocks_v3" },
    { name = "S3_BUCKET", value = aws_s3_bucket.rivus.bucket },
    { name = "WORKER_BACKEND", value = "aws_batch" },
  ]

  # TRADING_WORKER_URL, COMPUTE_WORKER_URL, and AGENT_WORKER_URL are appended
  # only when their respective workers are enabled (local.trading_worker_url_environment /
  # local.compute_worker_url_environment / local.agent_worker_url_environment, defined in
  # trading_worker.tf / compute_worker.tf / ecs_express_agent_worker.tf, are empty lists
  # otherwise). They point at each worker's managed Express endpoint so paper/live launches
  # and backtest/ML/autoresearch/backfill dispatch route to them instead of returning HTTP
  # 503 (rivus/server.py). Appending env entries updates the express server task definition
  # in place — it does not replace the Express service, so the server's own hostname (the
  # MCP OAuth URL) is unchanged.
  express_server_environment = concat(
    local.express_server_base_environment,
    local.trading_worker_url_environment,
    local.compute_worker_url_environment,
    local.agent_worker_url_environment,
    local.ecs_datadog_environment,
  )

  express_server_secret_environment = [
    for name, value_from in var.ecs_secret_environment : {
      name       = name
      value_from = value_from
    }
  ]
}

resource "aws_cloudwatch_log_group" "express_server" {
  count             = local.express_server_enabled ? 1 : 0
  name              = "/rivus/ecs-express/${local.cluster_name}/server"
  retention_in_days = 30

  tags = var.tags
}

resource "aws_iam_role" "express_server_execution" {
  count = local.express_server_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-server-execution"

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

resource "aws_iam_role_policy_attachment" "express_server_execution" {
  count      = local.express_server_enabled ? 1 : 0
  role       = aws_iam_role.express_server_execution[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Execution role: ECS injects the container secret map (var.ecs_secret_environment)
# at task start, so it needs GetSecretValue on exactly those underlying secret ARNs
# (RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN, both JSON-key selectors on
# rivus/prod/rivus). Derived from the Terraform input (local.ecs_injected_secret_arns)
# so it stays correct if the injected set changes. The rivus/prod/* and cluster_name/*
# wildcards are dropped — the runtime fetches its own startup groups on the task role
# (rivus/secrets_loader.py, PR #626), not through this execution role.
resource "aws_iam_role_policy" "express_server_execution_secrets" {
  count = local.express_server_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-server-execution-secrets"
  role  = aws_iam_role.express_server_execution[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "secretsmanager:GetSecretValue",
      ]
      Resource = local.ecs_injected_secret_arns
    }]
  })
}

resource "aws_iam_role" "express_server_infrastructure" {
  count = local.express_server_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-server-infra"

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

resource "aws_iam_role_policy_attachment" "express_server_infrastructure" {
  count      = local.express_server_enabled ? 1 : 0
  role       = aws_iam_role.express_server_infrastructure[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSInfrastructureRoleforExpressGatewayServices"
}

resource "aws_iam_role" "express_server_task" {
  count = local.express_server_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-server-task"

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

resource "aws_iam_role_policy" "express_server_task" {
  count = local.express_server_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-server-task"
  role  = aws_iam_role.express_server_task[0].id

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
        # Server startup scope (rivus/secrets_loader.py load_server_secrets, PR #626):
        # smtp + rivus groups, plus the conditional operator-created postgres_dsn
        # (name pattern — not Terraform-managed). The cluster_name/* prefix is dropped
        # (no secrets exist under it). Container-injected server-secret/internal-service-
        # token are granted on the execution role, not here — the runtime reads them as
        # env vars, never via GetSecretValue.
        Effect = "Allow"
        Action = [
          "secretsmanager:GetSecretValue",
        ]
        Resource = [
          aws_secretsmanager_secret.rivus["rivus/prod/smtp"].arn,
          aws_secretsmanager_secret.rivus["rivus/prod/rivus"].arn,
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/prod/postgres_dsn-*",
        ]
      },
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents",
        ]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/rivus/ecs-express/${local.cluster_name}/*"
      },
    ]
  })
}

resource "aws_ecs_express_gateway_service" "rivus_server" {
  count                   = local.express_server_enabled ? 1 : 0
  service_name            = var.express_server_service_name != "" ? var.express_server_service_name : "${local.cluster_name}-server"
  execution_role_arn      = aws_iam_role.express_server_execution[0].arn
  infrastructure_role_arn = aws_iam_role.express_server_infrastructure[0].arn
  task_role_arn           = aws_iam_role.express_server_task[0].arn
  cpu                     = tostring(var.express_server_cpu)
  memory                  = tostring(var.express_server_memory)
  health_check_path       = "/livez"

  primary_container {
    image          = trimspace(var.rivus_server_image)
    container_port = 8000
    command        = ["python", "-m", "rivus", "--port", "8000", "--log-level", "info"]

    aws_logs_configuration {
      log_group         = aws_cloudwatch_log_group.express_server[0].name
      log_stream_prefix = "server"
    }

    dynamic "environment" {
      for_each = local.express_server_environment
      content {
        name  = environment.value.name
        value = environment.value.value
      }
    }

    dynamic "secret" {
      for_each = local.express_server_secret_environment
      content {
        name       = secret.value.name
        value_from = secret.value.value_from
      }
    }
  }

  scaling_target {
    auto_scaling_metric       = var.express_server_scaling_metric
    auto_scaling_target_value = var.express_server_scaling_target_value
    min_task_count            = var.express_server_min_tasks
    max_task_count            = var.express_server_max_tasks
  }

  lifecycle {
    precondition {
      condition     = trimspace(var.rivus_server_image) != ""
      error_message = "rivus_server_image must be set before enabling the ECS Express Rivus server."
    }

    precondition {
      condition     = var.express_server_max_tasks >= var.express_server_min_tasks
      error_message = "express_server_max_tasks must be greater than or equal to express_server_min_tasks."
    }

    precondition {
      condition     = trimspace(var.rivus_mcp_public_url) != ""
      error_message = "rivus_mcp_public_url is required when express_server_enabled=true because Rivus MCP OAuth metadata must advertise the hosted /mcp URL."
    }

    precondition {
      condition     = trimspace(var.rivus_app_url) != ""
      error_message = "rivus_app_url is required when express_server_enabled=true because hosted MCP OAuth login must redirect to the public Rivus UI."
    }

    precondition {
      condition     = trimspace(var.rivus_mcp_public_url) == "" || (var.express_server_min_tasks == 1 && var.express_server_max_tasks == 1)
      error_message = "express_server_min_tasks and express_server_max_tasks must both be 1 when rivus_mcp_public_url is set because hosted MCP OAuth state is process-local."
    }

    precondition {
      condition     = contains(keys(var.ecs_secret_environment), "RIVUS_SERVER_SECRET")
      error_message = "ecs_secret_environment must include RIVUS_SERVER_SECRET when express_server_enabled=true because the public server needs durable token signing."
    }

    precondition {
      condition     = contains(keys(var.ecs_secret_environment), "RIVUS_INTERNAL_SERVICE_TOKEN")
      error_message = "ecs_secret_environment must include RIVUS_INTERNAL_SERVICE_TOKEN when express_server_enabled=true so service-to-service calls are authenticated."
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.express_server_execution,
    aws_iam_role_policy.express_server_execution_secrets,
    aws_iam_role_policy_attachment.express_server_infrastructure,
    aws_iam_role_policy.express_server_task,
  ]

  tags = var.tags
}
