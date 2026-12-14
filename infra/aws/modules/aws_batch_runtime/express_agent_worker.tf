# Agent-worker ECS Express service (ADR-018 second Rivus service; restored by
# ADR-061 after ADR-055's teardown removed it as collateral). Runs the agent
# worker (`python -m rivus.agent_worker` on :8002) from the shared rivus-server
# image. The server reaches it via AGENT_WORKER_URL (locals.tf) and
# authenticates with RIVUS_INTERNAL_SERVICE_TOKEN; the worker dispatches
# research jobs to AWS Batch. Gated by var.agent_worker_enabled.
#
# Multi-instance routing: the single gateway endpoint fronts the task(s), but
# chat agent sessions are process-local in the worker today. Staging defaults to
# one task (agent_worker_min/max_tasks = 1); raise max_tasks only after gateway
# affinity or shared session state has been validated end-to-end.
#
# ADR-061: the pre-ADR-055 agent worker's mutual-exclusivity precondition
# against the EFS-backed mounted-agent-worker enable flag is dropped — that
# flag and the mounted agent worker it gated stay deleted (out of scope; see
# ADR-060/061). Otherwise unchanged from the pre-teardown file.

resource "aws_cloudwatch_log_group" "express_agent_worker" {
  count             = var.agent_worker_enabled ? 1 : 0
  name              = "/rivus/ecs-express/${local.resource_prefix}/agent-worker"
  retention_in_days = 14

  tags = { Name = "${local.resource_prefix}-agent-worker" }
}

resource "aws_iam_role" "express_agent_worker_execution" {
  count = var.agent_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-agent-execution"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-agent-execution" }
}

resource "aws_iam_role_policy_attachment" "express_agent_worker_execution_ecs" {
  count      = var.agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.express_agent_worker_execution[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Execution role must read the injected service secrets so ECS can inject them —
# exactly the underlying ARNs of var.service_secrets (local.service_secret_arns:
# RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN + any caller extras). The
# rivus/${var.environment}/* and resource_prefix/* wildcards are dropped; the runtime
# fetches its own startup groups on the task role (rivus/secrets_loader.py, PR #626).
resource "aws_iam_role_policy" "express_agent_worker_execution_secrets" {
  count = var.agent_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-agent-execution-secrets"
  role  = aws_iam_role.express_agent_worker_execution[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = local.service_secret_arns
    }]
  })
}

resource "aws_iam_role" "express_agent_worker_infrastructure" {
  count = var.agent_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-agent-infra"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-agent-infra" }
}

resource "aws_iam_role_policy_attachment" "express_agent_worker_infrastructure" {
  count      = var.agent_worker_enabled ? 1 : 0
  role       = aws_iam_role.express_agent_worker_infrastructure[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSInfrastructureRoleforExpressGatewayServices"
}

resource "aws_iam_role" "express_agent_worker_task" {
  count = var.agent_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-agent-task"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-agent-task" }
}

# The agent worker dispatches research jobs, so it needs the same data + Batch
# access as the server task role (S3, DynamoDB, Batch submit/describe, passrole,
# secrets, logs).
resource "aws_iam_role_policy" "express_agent_worker_task" {
  count = var.agent_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-agent-task"
  role  = aws_iam_role.express_agent_worker_task[0].id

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
        # The agent worker assumes the scoped role before persisting user-owned
        # research metadata. The target role's session-tagged LeadingKeys policy
        # remains the data-isolation boundary (ADR-061 §3; mirrors the trading
        # worker's ADR-060 statement).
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
        # Agent startup scope (rivus/secrets_loader.py load_agent_secrets, PR #626):
        # rivus group + google_application_credentials file secret + conditional
        # postgres_dsn. Name patterns under rivus/${var.environment}/ — these
        # secrets are created outside the module (root stack or operator), so it
        # cannot reference their resource ARNs. Broker/AI groups excluded;
        # resource_prefix/* dropped (nothing creates secrets under it).
        Effect = "Allow"
        Action = ["secretsmanager:GetSecretValue"]
        Resource = [
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/${var.environment}/rivus-*",
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/${var.environment}/google_application_credentials-*",
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/${var.environment}/postgres_dsn-*",
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/rivus/ecs-express/${local.resource_prefix}/*"
      },
      {
        # The agent worker invokes the LLM via Bedrock in-process (AWS provider
        # path), so it needs model-invoke access. Bedrock foundation-model ARNs
        # have an empty account segment, so Resource "*" is required; the region
        # condition locks invocations to the deployment region. Mirrors prod
        # (infra/aws/prod/iam.tf rivus_bedrock).
        Sid    = "RivusBedrockInvoke"
        Effect = "Allow"
        Action = [
          "bedrock:InvokeModel",
          "bedrock:InvokeModelWithResponseStream",
          "bedrock:ListInferenceProfiles",
          "bedrock:GetInferenceProfile",
        ]
        Resource = "*"
        # Cross-region (us.) inference profiles route to sibling US regions;
        # a single-region condition 403s the routed foundation-model call.
        Condition = { StringEquals = { "aws:RequestedRegion" = var.bedrock_invoke_regions } }
      },
    ]
  })
}

resource "aws_ecs_express_gateway_service" "rivus_agent_worker" {
  count                   = var.agent_worker_enabled ? 1 : 0
  service_name            = var.agent_worker_service_name != "" ? var.agent_worker_service_name : "${local.resource_prefix}-agent-worker"
  execution_role_arn      = aws_iam_role.express_agent_worker_execution[0].arn
  infrastructure_role_arn = aws_iam_role.express_agent_worker_infrastructure[0].arn
  task_role_arn           = aws_iam_role.express_agent_worker_task[0].arn
  cpu                     = tostring(var.agent_worker_cpu)
  memory                  = tostring(var.agent_worker_memory)
  health_check_path       = "/health"
  wait_for_steady_state   = true

  primary_container {
    image          = trimspace(var.rivus_image)
    container_port = 8002
    command        = ["python", "-m", "rivus.agent_worker", "--port", "8002"]

    aws_logs_configuration {
      log_group         = aws_cloudwatch_log_group.express_agent_worker[0].name
      log_stream_prefix = "agent-worker"
    }

    dynamic "environment" {
      for_each = local.agent_worker_environment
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
    auto_scaling_metric       = var.agent_worker_scaling_metric
    auto_scaling_target_value = var.agent_worker_scaling_target_value
    min_task_count            = var.agent_worker_min_tasks
    max_task_count            = var.agent_worker_max_tasks
  }

  lifecycle {
    precondition {
      condition     = trimspace(var.rivus_image) != ""
      error_message = "rivus_image must be set before enabling the ECS Express agent worker."
    }

    precondition {
      condition     = contains(keys(var.service_secrets), "RIVUS_INTERNAL_SERVICE_TOKEN")
      error_message = "service_secrets must include RIVUS_INTERNAL_SERVICE_TOKEN when agent_worker_enabled=true so the server↔worker calls are authenticated."
    }

    precondition {
      # Checks the derived local, not the raw var: an empty
      # agent_worker_internal_api_url legitimately falls back to the server
      # callback URL derived from rivus_mcp_public_url (locals.tf
      # rivus_internal_api_url), which every hosted deploy already requires.
      condition     = trimspace(local.rivus_internal_api_url) != ""
      error_message = "agent_worker_internal_api_url (or rivus_mcp_public_url to derive it from) must be set when agent_worker_enabled=true so the agent worker can call the Rivus server."
    }

    precondition {
      condition     = var.agent_worker_max_tasks >= var.agent_worker_min_tasks
      error_message = "agent_worker_max_tasks must be greater than or equal to agent_worker_min_tasks."
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.express_agent_worker_execution_ecs,
    aws_iam_role_policy.express_agent_worker_execution_secrets,
    aws_iam_role_policy_attachment.express_agent_worker_infrastructure,
    aws_iam_role_policy.express_agent_worker_task,
    terraform_data.datadog_secret_contract,
  ]

  tags = { Name = "${local.resource_prefix}-agent-worker" }
}
