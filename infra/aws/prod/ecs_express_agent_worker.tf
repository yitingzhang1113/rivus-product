locals {
  ecs_express_agent_worker_enabled = var.ecs_express_agent_worker_enabled

  ecs_express_agent_worker_base_environment = concat(
    module.rivus_worker_env.base_environment,
    [
      { name = "RIVUS_AGENT_RUNNER_BACKEND", value = "local" },
      { name = "RIVUS_AGENT_WORKER_REQUIRE_INTERNAL_AUTH", value = "true" },
      { name = "RIVUS_INTERNAL_API_URL", value = module.rivus_worker_env.rivus_internal_api_url },
    ],
  )

  # COMPUTE_WORKER_URL is appended only when the compute worker is enabled
  # (local.compute_worker_url_environment, defined in compute_worker.tf, is an
  # empty list otherwise). The agent worker dispatches the final full-training
  # run for ML campaigns and inherits/propagates COMPUTE_WORKER_URL to its local
  # runner containers (rivus/agent/runner_manager.py); without it that dispatch
  # falls back to an unreachable loopback default (ADR-061 staging precedent,
  # ADR-069). Appending an env entry updates the agent worker task definition in
  # place — it does not replace the Express service.

  # AGENT_WORKER_URL is exported from this agent worker service to the Rivus server
  # so autoresearch campaigns can be routed to the cloud agent worker.
  agent_worker_url_environment = [
    for svc in aws_ecs_express_gateway_service.agent_worker : {
      name  = "AGENT_WORKER_URL"
      value = try(svc.ingress_paths[0].endpoint, "")
    }
  ]

  ecs_express_agent_worker_environment = concat(
    local.ecs_express_agent_worker_base_environment,
    local.compute_worker_url_environment,
    local.ecs_datadog_environment,
  )

  ecs_express_agent_worker_secret_environment = [
    for name, value_from in var.ecs_secret_environment : {
      name       = name
      value_from = value_from
    }
  ]
}

resource "aws_cloudwatch_log_group" "ecs_express_agent_worker" {
  count             = local.ecs_express_agent_worker_enabled ? 1 : 0
  name              = "/rivus/ecs-express/agent-worker"
  retention_in_days = 30

  tags = var.tags
}

resource "aws_iam_role" "ecs_express_agent_worker_execution" {
  count = local.ecs_express_agent_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-agent-execution"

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

resource "aws_iam_role_policy_attachment" "ecs_express_agent_worker_execution" {
  count      = local.ecs_express_agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.ecs_express_agent_worker_execution[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Execution role: ECS injects the container secret map (var.ecs_secret_environment)
# at task start, so it needs GetSecretValue on exactly those underlying secret ARNs
# (RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN). Dedicated inline policy —
# no longer the broad shared aws_iam_policy.rivus_secrets. Derived from the Terraform
# input (local.ecs_injected_secret_arns). See rivus/secrets_loader.py, PR #626.
resource "aws_iam_role_policy" "ecs_express_agent_worker_execution_secrets" {
  count = local.ecs_express_agent_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-agent-execution-secrets"
  role  = aws_iam_role.ecs_express_agent_worker_execution[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = local.ecs_injected_secret_arns
    }]
  })
}

resource "aws_iam_role" "ecs_express_agent_worker_infrastructure" {
  count = local.ecs_express_agent_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-agent-infra"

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

resource "aws_iam_role_policy_attachment" "ecs_express_agent_worker_infrastructure" {
  count      = local.ecs_express_agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.ecs_express_agent_worker_infrastructure[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSInfrastructureRoleforExpressGatewayServices"
}

resource "aws_iam_role" "ecs_express_agent_worker_task" {
  count = local.ecs_express_agent_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-agent-task"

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

resource "aws_iam_role_policy_attachment" "ecs_express_agent_worker_task_s3" {
  count      = local.ecs_express_agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.ecs_express_agent_worker_task[0].name
  policy_arn = aws_iam_policy.rivus_s3.arn
}

resource "aws_iam_role_policy_attachment" "ecs_express_agent_worker_task_dynamodb" {
  count      = local.ecs_express_agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.ecs_express_agent_worker_task[0].name
  policy_arn = aws_iam_policy.rivus_dynamodb.arn
}

# Task role: agent startup scope (rivus/secrets_loader.py load_agent_secrets, PR
# #626) — the rivus group plus the operator-created (non-Terraform-managed)
# google_application_credentials file secret and conditional postgres_dsn, both
# matched by single-secret name pattern. Dedicated inline policy replaces the broad
# shared aws_iam_policy.rivus_secrets; broker/AI groups are excluded.
resource "aws_iam_role_policy" "ecs_express_agent_worker_task_secrets" {
  count = local.ecs_express_agent_worker_enabled ? 1 : 0
  name  = "${local.cluster_name}-express-agent-task-secrets"
  role  = aws_iam_role.ecs_express_agent_worker_task[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = ["secretsmanager:GetSecretValue"]
      Resource = [
        aws_secretsmanager_secret.rivus["rivus/prod/rivus"].arn,
        "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/prod/google_application_credentials-*",
        "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/prod/postgres_dsn-*",
      ]
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ecs_express_agent_worker_task_logs" {
  count      = local.ecs_express_agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.ecs_express_agent_worker_task[0].name
  policy_arn = aws_iam_policy.rivus_cloudwatch_logs.arn
}

resource "aws_iam_role_policy_attachment" "ecs_express_agent_worker_task_batch" {
  count      = local.ecs_express_agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.ecs_express_agent_worker_task[0].name
  policy_arn = aws_iam_policy.rivus_batch.arn
}

resource "aws_iam_role_policy_attachment" "ecs_express_agent_worker_task_bedrock" {
  count      = local.ecs_express_agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.ecs_express_agent_worker_task[0].name
  policy_arn = aws_iam_policy.rivus_bedrock.arn
}

resource "aws_ecs_express_gateway_service" "agent_worker" {
  count                   = local.ecs_express_agent_worker_enabled ? 1 : 0
  service_name            = var.ecs_express_agent_worker_service_name
  execution_role_arn      = aws_iam_role.ecs_express_agent_worker_execution[0].arn
  infrastructure_role_arn = aws_iam_role.ecs_express_agent_worker_infrastructure[0].arn
  task_role_arn           = aws_iam_role.ecs_express_agent_worker_task[0].arn
  cpu                     = tostring(var.ecs_express_agent_worker_cpu)
  memory                  = tostring(var.ecs_express_agent_worker_memory)
  health_check_path       = "/health"

  primary_container {
    image          = var.rivus_server_image
    container_port = 8002
    command        = ["python", "-m", "rivus.agent_worker", "--port", "8002"]

    aws_logs_configuration {
      log_group         = aws_cloudwatch_log_group.ecs_express_agent_worker[0].name
      log_stream_prefix = "agent-worker"
    }

    dynamic "environment" {
      for_each = local.ecs_express_agent_worker_environment
      content {
        name  = environment.value.name
        value = environment.value.value
      }
    }

    dynamic "secret" {
      for_each = local.ecs_express_agent_worker_secret_environment
      content {
        name       = secret.value.name
        value_from = secret.value.value_from
      }
    }
  }

  scaling_target {
    auto_scaling_metric       = var.ecs_express_agent_worker_scaling_metric
    auto_scaling_target_value = var.ecs_express_agent_worker_scaling_target_value
    min_task_count            = var.ecs_express_agent_worker_min_tasks
    max_task_count            = var.ecs_express_agent_worker_max_tasks
  }

  lifecycle {
    precondition {
      condition     = var.rivus_server_image != ""
      error_message = "rivus_server_image must be set when ecs_express_agent_worker_enabled=true. Run make aws-agent-worker-build/plan/apply so rivus_image.auto.tfvars is populated."
    }

    precondition {
      condition     = var.ecs_express_agent_worker_max_tasks >= var.ecs_express_agent_worker_min_tasks
      error_message = "ecs_express_agent_worker_max_tasks must be greater than or equal to ecs_express_agent_worker_min_tasks."
    }

    precondition {
      condition     = contains(keys(var.ecs_secret_environment), "RIVUS_INTERNAL_SERVICE_TOKEN")
      error_message = "ecs_secret_environment must include RIVUS_INTERNAL_SERVICE_TOKEN when ecs_express_agent_worker_enabled=true because ECS Express Mode exposes a public HTTPS endpoint."
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.ecs_express_agent_worker_execution,
    aws_iam_role_policy.ecs_express_agent_worker_execution_secrets,
    aws_iam_role_policy_attachment.ecs_express_agent_worker_infrastructure,
    aws_iam_role_policy_attachment.ecs_express_agent_worker_task_s3,
    aws_iam_role_policy_attachment.ecs_express_agent_worker_task_dynamodb,
    aws_iam_role_policy.ecs_express_agent_worker_task_secrets,
    aws_iam_role_policy_attachment.ecs_express_agent_worker_task_logs,
    aws_iam_role_policy_attachment.ecs_express_agent_worker_task_batch,
    aws_iam_role_policy_attachment.ecs_express_agent_worker_task_bedrock,
  ]

  tags = var.tags
}
