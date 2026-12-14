# Public ECS Express UI service — the AWS analog of GCP's rivus-ui-staging
# Cloud Run service. Serves the built rivus-ui image (Dockerfile.rivus-ui →
# cloud-run-server.mjs on :8080) and proxies API calls to the public server's
# BACKEND_ORIGIN. ECS Express gateway services are internet-facing by default,
# matching GCP's allUsers-invokable UI. Gated by var.ui_server_enabled.

resource "aws_cloudwatch_log_group" "express_ui" {
  count             = var.ui_server_enabled ? 1 : 0
  name              = "/rivus/ecs-express/${local.resource_prefix}/ui"
  retention_in_days = 14

  tags = { Name = "${local.resource_prefix}-ui" }
}

resource "aws_iam_role" "express_ui_execution" {
  count = var.ui_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-ui-execution"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-ui-execution" }
}

resource "aws_iam_role_policy_attachment" "express_ui_execution_ecs" {
  count      = var.ui_server_enabled ? 1 : 0
  role       = aws_iam_role.express_ui_execution[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role" "express_ui_infrastructure" {
  count = var.ui_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-ui-infra"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-ui-infra" }
}

resource "aws_iam_role_policy_attachment" "express_ui_infrastructure" {
  count      = var.ui_server_enabled ? 1 : 0
  role       = aws_iam_role.express_ui_infrastructure[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSInfrastructureRoleforExpressGatewayServices"
}

# The UI is a static-file server + reverse proxy; it needs no S3/DynamoDB/Batch
# access. Task role grants only CloudWatch Logs.
resource "aws_iam_role" "express_ui_task" {
  count = var.ui_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-ui-task"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-ui-task" }
}

resource "aws_iam_role_policy" "express_ui_task" {
  count = var.ui_server_enabled ? 1 : 0
  name  = "${local.resource_prefix}-ui-task"
  role  = aws_iam_role.express_ui_task[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
      ]
      Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/rivus/ecs-express/${local.resource_prefix}/*"
    }]
  })
}

resource "aws_ecs_express_gateway_service" "rivus_ui" {
  count                   = var.ui_server_enabled ? 1 : 0
  service_name            = var.ui_server_service_name != "" ? var.ui_server_service_name : "${local.resource_prefix}-ui"
  execution_role_arn      = aws_iam_role.express_ui_execution[0].arn
  infrastructure_role_arn = aws_iam_role.express_ui_infrastructure[0].arn
  task_role_arn           = aws_iam_role.express_ui_task[0].arn
  cpu                     = tostring(var.ui_server_cpu)
  memory                  = tostring(var.ui_server_memory)
  health_check_path       = "/"
  wait_for_steady_state   = true

  primary_container {
    image          = trimspace(var.rivus_ui_image)
    container_port = 8080

    aws_logs_configuration {
      log_group         = aws_cloudwatch_log_group.express_ui[0].name
      log_stream_prefix = "ui"
    }

    # cloud-run-server.mjs reads BACKEND_ORIGIN to proxy /api + /auth + /ws to
    # the public Rivus server.
    environment {
      name  = "BACKEND_ORIGIN"
      value = aws_ecs_express_gateway_service.rivus_server[0].ingress_paths[0].endpoint
    }
    dynamic "environment" {
      for_each = local.rivus_runtime_environment
      content {
        name  = environment.value.name
        value = environment.value.value
      }
    }
  }

  scaling_target {
    auto_scaling_metric       = var.ui_server_scaling_metric
    auto_scaling_target_value = var.ui_server_scaling_target_value
    min_task_count            = var.ui_server_min_tasks
    max_task_count            = var.ui_server_max_tasks
  }

  lifecycle {
    precondition {
      condition     = trimspace(var.rivus_ui_image) != ""
      error_message = "rivus_ui_image must be set before enabling the ECS Express Rivus UI."
    }

    precondition {
      condition     = var.express_server_enabled
      error_message = "ui_server_enabled requires express_server_enabled=true; the UI proxies API calls to the server's public endpoint."
    }

    precondition {
      condition     = var.ui_server_max_tasks >= var.ui_server_min_tasks
      error_message = "ui_server_max_tasks must be greater than or equal to ui_server_min_tasks."
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.express_ui_execution_ecs,
    aws_iam_role_policy_attachment.express_ui_infrastructure,
    aws_iam_role_policy.express_ui_task,
  ]

  tags = { Name = "${local.resource_prefix}-ui" }
}
