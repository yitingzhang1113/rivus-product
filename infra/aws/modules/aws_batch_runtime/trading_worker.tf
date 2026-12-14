# Fargate trading-worker service for AWS staging paper/live engine dispatch
# (ADR-018 fourth Rivus service; restored by ADR-060 after ADR-055's teardown
# removed it as collateral). It sits behind an internal ALB so the public server
# can set TRADING_WORKER_URL without exposing the worker publicly.

# ADR-060: the pre-ADR-055 trading worker attached to
# aws_ecs_cluster.mounted_agent_worker, which ADR-055 deleted and ADR-060 does
# NOT resurrect. The trading worker owns a dedicated, flag-gated cluster instead
# so it stands alone (no dependency on the mounted-agent/compute worker flags,
# all of which stay deleted).
resource "aws_ecs_cluster" "trading_worker" {
  count = var.trading_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-trading-worker"

  tags = { Name = "${local.resource_prefix}-trading-worker" }
}

resource "aws_cloudwatch_log_group" "trading_worker" {
  count             = var.trading_worker_enabled ? 1 : 0
  name              = "/rivus/ecs/${local.resource_prefix}/trading-worker"
  retention_in_days = 14

  tags = { Name = "${local.resource_prefix}-trading-worker" }
}

resource "aws_security_group" "trading_worker_alb" {
  count       = var.trading_worker_enabled ? 1 : 0
  name        = "${local.resource_prefix}-trading-alb"
  description = "Internal ALB for the Rivus trading worker"
  vpc_id      = module.vpc.vpc_id

  ingress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  lifecycle {
    ignore_changes = [description]
  }

  tags = { Name = "${local.resource_prefix}-trading-alb" }
}

resource "aws_security_group" "trading_worker_tasks" {
  count       = var.trading_worker_enabled ? 1 : 0
  name        = "${local.resource_prefix}-trading-tasks"
  description = "Rivus trading worker Fargate tasks"
  vpc_id      = module.vpc.vpc_id

  ingress {
    from_port       = 8003
    to_port         = 8003
    protocol        = "tcp"
    security_groups = [aws_security_group.trading_worker_alb[0].id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "${local.resource_prefix}-trading-tasks" }
}

resource "aws_security_group_rule" "efs_from_trading_worker" {
  count                    = var.trading_worker_enabled ? 1 : 0
  type                     = "ingress"
  security_group_id        = aws_security_group.efs.id
  source_security_group_id = aws_security_group.trading_worker_tasks[0].id
  protocol                 = "tcp"
  from_port                = 2049
  to_port                  = 2049
  description              = "NFS from Rivus trading worker Fargate tasks"
}

resource "aws_lb" "trading_worker" {
  count              = var.trading_worker_enabled ? 1 : 0
  name               = "${local.resource_prefix}-trading"
  load_balancer_type = "application"
  internal           = true
  security_groups    = [aws_security_group.trading_worker_alb[0].id]
  subnets            = module.vpc.private_subnets

  tags = { Name = "${local.resource_prefix}-trading" }
}

resource "aws_lb_target_group" "trading_worker" {
  count       = var.trading_worker_enabled ? 1 : 0
  name        = "${local.resource_prefix}-trading"
  port        = 8003
  protocol    = "HTTP"
  target_type = "ip"
  vpc_id      = module.vpc.vpc_id

  health_check {
    enabled             = true
    healthy_threshold   = 2
    interval            = 30
    matcher             = "200"
    path                = "/health"
    port                = "traffic-port"
    protocol            = "HTTP"
    timeout             = 5
    unhealthy_threshold = 3
  }

  tags = { Name = "${local.resource_prefix}-trading" }
}

resource "aws_lb_listener" "trading_worker_http" {
  count             = var.trading_worker_enabled ? 1 : 0
  load_balancer_arn = aws_lb.trading_worker[0].arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.trading_worker[0].arn
  }
}

resource "aws_iam_role" "trading_worker_execution" {
  count = var.trading_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-trading-exec"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-trading-exec" }
}

resource "aws_iam_role_policy_attachment" "trading_worker_execution_ecs" {
  count      = var.trading_worker_enabled ? 1 : 0
  role       = aws_iam_role.trading_worker_execution[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Execution role: ECS injects var.service_secrets at task start, so it needs
# GetSecretValue on exactly those underlying secret ARNs (local.service_secret_arns —
# RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN + any caller extras). The
# rivus/${var.environment}/* and resource_prefix/* wildcards are dropped; the runtime
# fetches its own startup groups on the task role (rivus/secrets_loader.py, PR #626).
resource "aws_iam_role_policy" "trading_worker_execution_secrets" {
  count = var.trading_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-trading-execution-secrets"
  role  = aws_iam_role.trading_worker_execution[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = local.service_secret_arns
    }]
  })
}

resource "aws_iam_role" "trading_worker_task" {
  count = var.trading_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-trading-task"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-trading-task" }
}

resource "aws_iam_role_policy" "trading_worker_task" {
  count = var.trading_worker_enabled ? 1 : 0
  name  = "${local.resource_prefix}-trading-task"
  role  = aws_iam_role.trading_worker_task[0].id

  # Intentionally identical to the compute worker's task policy: the trading
  # worker also dispatches paper/live engine runs as AWS Batch jobs
  # (WORKER_BACKEND=aws_batch, the "engine" entry in local.batch_job_specs)
  # against the same aws_batch_job_queue.compute queue, so it needs the same
  # Batch submit/describe/terminate + PassRole + scoped-role-assume surface.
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
        # The trading worker assumes the scoped role before persisting user-owned
        # evaluation metadata. The target role's session-tagged LeadingKeys policy
        # remains the data-isolation boundary.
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
        # Market-data startup scope (rivus/secrets_loader.py load_market_data_secrets,
        # PR #626): the trading worker's local-backend runner paths fetch the 5
        # market-data secrets (the four US-equity vendor keys plus sec_xbrl, the SEC
        # EDGAR fair-access contact header) for cache-miss backfill and field prewarm;
        # in aws_batch mode it dispatches to Batch and loads none, but the grant stays
        # scoped to exactly these. Name patterns derived from
        # local.market_data_secret_arns (locals.tf); broker/AI/admin groups excluded;
        # resource_prefix/* dropped (nothing creates secrets under it).
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = local.market_data_secret_arns
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/rivus/ecs/${local.resource_prefix}/*"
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
      {
        Effect = "Allow"
        Action = [
          "elasticfilesystem:ClientMount",
          "elasticfilesystem:ClientWrite",
        ]
        Resource = aws_efs_file_system.rivus.arn
      },
    ]
  })
}

resource "aws_ecs_task_definition" "trading_worker" {
  count                    = var.trading_worker_enabled ? 1 : 0
  family                   = "${local.resource_prefix}-trading-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = tostring(var.trading_worker_cpu)
  memory                   = tostring(var.trading_worker_memory)
  execution_role_arn       = aws_iam_role.trading_worker_execution[0].arn
  task_role_arn            = aws_iam_role.trading_worker_task[0].arn

  volume {
    name = "shared-data"

    efs_volume_configuration {
      file_system_id     = aws_efs_file_system.rivus.id
      transit_encryption = "ENABLED"

      authorization_config {
        access_point_id = aws_efs_access_point.rivus_root.id
        iam             = "ENABLED"
      }
    }
  }

  container_definitions = jsonencode(concat([
    {
      name         = "trading-worker"
      image        = trimspace(var.rivus_image)
      command      = ["scripts/rivus-datadog-run", "rivus-trading-worker", "python", "-m", "rivus.trading_worker", "--backend", "aws_batch", "--port", "8003"]
      essential    = true
      portMappings = [{ containerPort = 8003, hostPort = 8003, protocol = "tcp" }]
      # RIVUS_WORKER_ID is deliberately not set: rivus/worker/identity.py
      # resolve_worker_id() falls back to {hostname}-{WORKER_PORT}, and every
      # Fargate task gets its own ENI-derived hostname, unique and stable for
      # the task's lifetime regardless of trading_worker_min_tasks. ADR-027's
      # lease/supervisor/watchdog design already expects N workers to coexist,
      # so the fallback identity is safe. Matches the compute worker, which
      # also never sets an explicit worker-identity env var.
      #
      # ADR-060: the pre-teardown file iterated local.rivus_agent_runtime_environment,
      # which ADR-055 deleted along with its Datadog trace-client (DD_AGENT_HOST etc.)
      # dependency. The worker uses the surviving local.rivus_runtime_environment (the
      # same base env the server and Batch job definitions consume); the optional
      # Datadog sidecar below still provides APM/DogStatsD when datadog_enabled.
      environment = [
        for item in local.rivus_runtime_environment : {
          name  = item.name
          value = item.value
        }
      ]
      secrets = [
        for item in local.service_secret_environment : {
          name      = item.name
          valueFrom = item.value_from
        }
      ]
      mountPoints = [{ sourceVolume = "shared-data", containerPath = "/data", readOnly = false }]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.trading_worker[0].name
          awslogs-region        = var.aws_region
          awslogs-stream-prefix = "trading-worker"
        }
      }
    }
    ], var.datadog_enabled ? [
    {
      name      = "datadog-agent"
      image     = var.datadog_agent_image
      essential = false
      portMappings = [
        { containerPort = 8126, hostPort = 8126, protocol = "tcp" },
        { containerPort = 8125, hostPort = 8125, protocol = "udp" },
      ]
      environment = [
        for item in local.datadog_agent_environment : {
          name  = item.name
          value = item.value
        }
      ]
      secrets = local.datadog_api_key_secret_environment
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.trading_worker[0].name
          awslogs-region        = var.aws_region
          awslogs-stream-prefix = "datadog-agent"
        }
      }
    }
  ] : []))

  lifecycle {
    precondition {
      condition     = trimspace(var.rivus_image) != ""
      error_message = "rivus_image must be set before enabling the trading worker."
    }

    precondition {
      condition     = contains(keys(var.service_secrets), "RIVUS_INTERNAL_SERVICE_TOKEN")
      error_message = "service_secrets must include RIVUS_INTERNAL_SERVICE_TOKEN when trading_worker_enabled=true so server↔worker calls are authenticated."
    }
  }

  depends_on = [
    aws_efs_mount_target.rivus,
    aws_iam_role_policy_attachment.trading_worker_execution_ecs,
    aws_iam_role_policy.trading_worker_execution_secrets,
    aws_iam_role_policy.trading_worker_task,
    terraform_data.datadog_secret_contract,
  ]

  tags = { Name = "${local.resource_prefix}-trading-worker" }
}

resource "aws_ecs_service" "trading_worker" {
  count           = var.trading_worker_enabled ? 1 : 0
  name            = "${local.resource_prefix}-trading-worker"
  cluster         = aws_ecs_cluster.trading_worker[0].id
  task_definition = aws_ecs_task_definition.trading_worker[0].arn
  desired_count   = var.trading_worker_min_tasks
  launch_type     = "FARGATE"

  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200

  network_configuration {
    subnets          = module.vpc.private_subnets
    security_groups  = [aws_security_group.trading_worker_tasks[0].id]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.trading_worker[0].arn
    container_name   = "trading-worker"
    container_port   = 8003
  }

  depends_on = [
    aws_lb_listener.trading_worker_http,
    aws_security_group_rule.efs_from_trading_worker,
  ]

  tags = { Name = "${local.resource_prefix}-trading-worker" }
}
