resource "aws_cloudwatch_log_group" "express_server" {
  count             = var.express_server_enabled ? 1 : 0
  name              = "/rivus/ecs-express/${local.resource_prefix}/server"
  retention_in_days = 14

  tags = { Name = "${local.resource_prefix}-server" }
}

resource "aws_iam_role" "express_server_execution" {
  count = var.express_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-server-execution"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-server-execution" }
}

resource "aws_iam_role_policy_attachment" "express_server_execution_ecs" {
  count      = var.express_server_enabled ? 1 : 0
  role       = aws_iam_role.express_server_execution[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Execution role: ECS injects var.service_secrets at task start, so it needs
# GetSecretValue on exactly those underlying secret ARNs (local.service_secret_arns —
# RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN + any caller extras). The
# rivus/${var.environment}/* and resource_prefix/* wildcards are dropped; the runtime
# fetches its own startup groups on the task role (rivus/secrets_loader.py, PR #626).
resource "aws_iam_role_policy" "express_server_execution_secrets" {
  count = var.express_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-server-execution-secrets"
  role  = aws_iam_role.express_server_execution[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "secretsmanager:GetSecretValue",
      ]
      Resource = local.service_secret_arns
    }]
  })
}

resource "aws_iam_role" "express_server_infrastructure" {
  count = var.express_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-server-infra"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-server-infra" }
}

resource "aws_iam_role_policy_attachment" "express_server_infrastructure" {
  count      = var.express_server_enabled ? 1 : 0
  role       = aws_iam_role.express_server_infrastructure[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSInfrastructureRoleforExpressGatewayServices"
}

resource "aws_iam_role" "express_server_task" {
  count = var.express_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-server-task"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-server-task" }
}

resource "aws_iam_role_policy" "express_server_task" {
  count = var.express_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-server-task"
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
        Resource = [
          module.batch_compute.job_queue_arn,
          "arn:${local.partition}:batch:${var.aws_region}:${local.account_id}:job-definition/${local.resource_prefix}-*",
        ]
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
        # smtp + rivus groups plus the conditional postgres_dsn. Name patterns under
        # rivus/${var.environment}/ (operator/root-managed, not module-created). The
        # resource_prefix/* prefix is dropped (nothing creates secrets under it).
        # Container-injected server-secret/internal-service-token are covered by the
        # execution role, not here (the runtime reads them as env vars).
        Effect = "Allow"
        Action = [
          "secretsmanager:GetSecretValue",
        ]
        Resource = [
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/${var.environment}/smtp-*",
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/${var.environment}/rivus-*",
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/${var.environment}/postgres_dsn-*",
        ]
      },
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents",
        ]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/rivus/ecs-express/${local.resource_prefix}/*"
      },
    ]
  })
}

resource "aws_security_group" "express_server_tasks" {
  count       = var.express_server_enabled ? 1 : 0
  name        = "${local.resource_prefix}-server-tasks"
  description = "VPC egress for the Rivus ECS Express server"
  vpc_id      = module.vpc.vpc_id

  ingress {
    from_port   = 8000
    to_port     = 8000
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "${local.resource_prefix}-server-tasks" }
}

resource "terraform_data" "express_server_network_configuration" {
  count = var.express_server_enabled ? 1 : 0

  input = {
    security_group_id = aws_security_group.express_server_tasks[0].id
    subnets           = module.vpc.public_subnets
  }
}

resource "aws_ecs_express_gateway_service" "rivus_server" {
  count                   = var.express_server_enabled ? 1 : 0
  service_name            = var.express_server_service_name != "" ? var.express_server_service_name : "${local.resource_prefix}-server"
  execution_role_arn      = aws_iam_role.express_server_execution[0].arn
  infrastructure_role_arn = aws_iam_role.express_server_infrastructure[0].arn
  task_role_arn           = aws_iam_role.express_server_task[0].arn
  cpu                     = tostring(var.express_server_cpu)
  memory                  = tostring(var.express_server_memory)
  health_check_path       = "/livez"
  wait_for_steady_state   = true

  network_configuration = [{
    security_groups = [aws_security_group.express_server_tasks[0].id]
    subnets         = module.vpc.public_subnets
  }]

  primary_container {
    image          = trimspace(var.rivus_image)
    container_port = 8000
    command        = ["python", "-m", "rivus", "--port", "8000", "--log-level", "info"]

    aws_logs_configuration {
      log_group         = aws_cloudwatch_log_group.express_server[0].name
      log_stream_prefix = "server"
    }

    dynamic "environment" {
      for_each = local.server_environment
      content {
        name  = environment.value.name
        value = environment.value.value
      }
    }

    dynamic "secret" {
      for_each = local.service_secret_environment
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
    replace_triggered_by = [
      terraform_data.express_server_network_configuration[0],
    ]

    precondition {
      condition     = trimspace(var.rivus_image) != ""
      error_message = "rivus_image must be set before enabling the ECS Express Rivus server."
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
      condition     = contains(keys(var.service_secrets), "RIVUS_SERVER_SECRET")
      error_message = "service_secrets must include RIVUS_SERVER_SECRET when express_server_enabled=true because the public server needs durable token signing."
    }

    precondition {
      condition     = contains(keys(var.service_secrets), "RIVUS_INTERNAL_SERVICE_TOKEN")
      error_message = "service_secrets must include RIVUS_INTERNAL_SERVICE_TOKEN when express_server_enabled=true so service-to-service calls are authenticated."
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.express_server_execution_ecs,
    aws_iam_role_policy.express_server_execution_secrets,
    aws_iam_role_policy_attachment.express_server_infrastructure,
    aws_iam_role_policy.express_server_task,
    terraform_data.datadog_secret_contract,
  ]

  tags = { Name = "${local.resource_prefix}-server" }
}
