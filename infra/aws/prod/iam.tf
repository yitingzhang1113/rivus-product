/*
 * IRSA roles for EKS pods — require EKS OIDC provider; commented out with eks.tf.
 * Restore alongside eks.tf.

# IRSA for the Rivus server pod. Grants S3 + EFS + ability to launch pods.
module "irsa_rivus_server" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks"
  version = "~> 5.0"

  role_name = "${local.cluster_name}-rivus-server"

  oidc_providers = {
    main = {
      provider_arn               = module.eks.oidc_provider_arn
      namespace_service_accounts = ["rivus:rivus-server"]
    }
  }

  role_policy_arns = {
    s3              = aws_iam_policy.rivus_s3.arn
    efs             = aws_iam_policy.rivus_efs.arn
    eks             = aws_iam_policy.rivus_eks_pods.arn
    dynamodb        = aws_iam_policy.rivus_dynamodb.arn
    secrets         = aws_iam_policy.rivus_secrets.arn
    cloudwatch_logs = aws_iam_policy.rivus_cloudwatch_logs.arn
    batch           = aws_iam_policy.rivus_batch.arn
    bedrock         = aws_iam_policy.rivus_bedrock.arn
  }
}

# IRSA for agent session pods. Read-only S3 + EFS access.
module "irsa_rivus_agent" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks"
  version = "~> 5.0"

  role_name = "${local.cluster_name}-rivus-agent"

  oidc_providers = {
    main = {
      provider_arn               = module.eks.oidc_provider_arn
      namespace_service_accounts = ["rivus:rivus-agent"]
    }
  }

  role_policy_arns = {
    s3      = aws_iam_policy.rivus_agent_s3.arn
    efs     = aws_iam_policy.rivus_efs.arn
    bedrock = aws_iam_policy.rivus_bedrock.arn
  }
}

*/

resource "aws_iam_policy" "rivus_s3" {
  name        = "${local.cluster_name}-rivus-s3"
  description = "Full access to the Rivus artifacts bucket for the server pod"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "s3:GetObject", "s3:PutObject", "s3:DeleteObject",
        "s3:ListBucket", "s3:GetBucketLocation",
        "s3:CreateMultipartUpload", "s3:AbortMultipartUpload",
      ]
      Resource = [
        aws_s3_bucket.rivus.arn,
        "${aws_s3_bucket.rivus.arn}/*",
      ]
    }]
  })
}

resource "aws_iam_policy" "rivus_agent_s3" {
  name        = "${local.cluster_name}-rivus-agent-s3"
  description = "Scoped S3 access for agent session pods"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = ["s3:GetObject", "s3:PutObject", "s3:ListBucket"]
      Resource = [
        aws_s3_bucket.rivus.arn,
        "${aws_s3_bucket.rivus.arn}/sessions/*",
        "${aws_s3_bucket.rivus.arn}/artifacts/*",
      ]
    }]
  })
}

resource "aws_iam_policy" "rivus_efs" {
  name = "${local.cluster_name}-rivus-efs"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite", "elasticfilesystem:DescribeAccessPoints", "elasticfilesystem:CreateAccessPoint", "elasticfilesystem:DeleteAccessPoint"]
      Resource = aws_efs_file_system.rivus.arn
    }]
  })
}

/*
 * EKS pod management policy — references module.eks.cluster_arn; commented out with eks.tf.

resource "aws_iam_policy" "rivus_eks_pods" {
  name        = "${local.cluster_name}-rivus-eks-pods"
  description = "Allow Rivus server to create/delete agent session pods via K8s API"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["eks:DescribeCluster"]
      Resource = module.eks.cluster_arn
    }]
  })
}

*/

resource "aws_iam_policy" "rivus_dynamodb" {
  name        = "${local.cluster_name}-rivus-dynamodb"
  description = "DynamoDB read/write access for the Rivus server pod"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
        "dynamodb:Scan",
        "dynamodb:DescribeTable",
        "dynamodb:DescribeContinuousBackups",
        "dynamodb:BatchGetItem",
        "dynamodb:BatchWriteItem",
      ]
      Resource = [
        aws_dynamodb_table.rivus_store.arn,
        "${aws_dynamodb_table.rivus_store.arn}/index/*",
        aws_dynamodb_table.rivus_signals.arn,
        "${aws_dynamodb_table.rivus_signals.arn}/index/*",
      ]
    }]
  })
}

# CloudWatch Logs write access — shared by the IRSA role and the rivus-service IAM user.
resource "aws_iam_policy" "rivus_cloudwatch_logs" {
  name        = "${local.cluster_name}-rivus-cloudwatch-logs"
  description = "CloudWatch Logs write access for the Rivus server process"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid    = "RivusLogWrite"
      Effect = "Allow"
      Action = [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "logs:DescribeLogGroups",
        "logs:DescribeLogStreams",
      ]
      Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/rivus/*"
    }]
  })
}

# AWS Batch access — shared by the IRSA role, the rivus-service IAM user, and
# mirrored inline for the dev group (aws_iam_group_policy.dev_rivus_batch).
resource "aws_iam_policy" "rivus_batch" {
  name        = "${local.cluster_name}-rivus-batch"
  description = "AWS Batch submit/describe/terminate access for the Rivus server"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "BatchJobDescribe"
        Effect = "Allow"
        Action = [
          "batch:DescribeJobs",
          "batch:DescribeJobQueues",
          "batch:DescribeJobDefinitions",
          "batch:ListJobs",
          "batch:TerminateJob",
        ]
        Resource = "*"
      },
      {
        Sid    = "BatchSubmit"
        Effect = "Allow"
        Action = "batch:SubmitJob"
        # Same conditional-ARN concat pattern as the inline SubmitJob policies in
        # compute_worker.tf / trading_worker.tf / ecs_express_server.tf. This
        # policy previously granted the shared queue only: the live and paper
        # queue ARNs were never added when ADR-129 shipped those tiers, and this
        # policy's three attachment points (ecs_express_agent_worker_task, the
        # rivus_service IAM group, the dev group) do not carry any of those inline
        # policies, so IAM's additive-allow semantics never covered the gap for
        # them. All three tier ARNs are added together here (ADR-151) — the
        # human-operator identities attached to this policy are the ones that
        # submit field_ingestion jobs today.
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
        Sid    = "BatchPassRole"
        Effect = "Allow"
        Action = "iam:PassRole"
        Resource = [
          aws_iam_role.batch_job.arn,
          aws_iam_role.batch_job_execution.arn,
        ]
      },
    ]
  })
}

# ── rivus-service IAM user + group ───────────────────────────────────────────
# The user is used by the Rivus FastAPI server process when running outside EKS
# (local staging, CI, or any deployment without IRSA). Humans use the "dev"
# group; EKS pods use the IRSA role above.
#
# Permissions are granted via the rivus-service IAM group — not attached
# directly to the user — so access keys can be rotated without touching policies.
resource "aws_iam_user" "rivus_service" {
  name = "rivus-service"
  path = "/service/"

  tags = merge(var.tags, { Name = "rivus-service", Purpose = "rivus-server-process" })
}

resource "aws_iam_group" "rivus_service" {
  name = "rivus-service"
  path = "/service/"
}

resource "aws_iam_user_group_membership" "rivus_service" {
  user   = aws_iam_user.rivus_service.name
  groups = [aws_iam_group.rivus_service.name]
}

resource "aws_iam_group_policy_attachment" "rivus_service_dynamodb" {
  group      = aws_iam_group.rivus_service.name
  policy_arn = aws_iam_policy.rivus_dynamodb.arn
}

resource "aws_iam_group_policy_attachment" "rivus_service_s3" {
  group      = aws_iam_group.rivus_service.name
  policy_arn = aws_iam_policy.rivus_s3.arn
}

resource "aws_iam_group_policy_attachment" "rivus_service_secrets" {
  group      = aws_iam_group.rivus_service.name
  policy_arn = aws_iam_policy.rivus_secrets.arn
}

resource "aws_iam_group_policy_attachment" "rivus_service_cloudwatch_logs" {
  group      = aws_iam_group.rivus_service.name
  policy_arn = aws_iam_policy.rivus_cloudwatch_logs.arn
}

resource "aws_iam_group_policy_attachment" "rivus_service_batch" {
  group      = aws_iam_group.rivus_service.name
  policy_arn = aws_iam_policy.rivus_batch.arn
}

# DynamoDB access for the local dev IAM group (used by dev1 and any future dev users).
# EKS pods use the IRSA role above (aws_iam_policy.rivus_dynamodb); this covers local
# rivus server runs invoked by humans via AWS credentials in ~/.aws/credentials.
# Includes both prod (rivus-store/rivus-signals) and staging (rivus-staging-store/
# rivus-staging-signals) tables — rivus.env.local points `make rivus` at the staging
# tables by design (see rivus.env.local), so local dev needs staging access too.
resource "aws_iam_group_policy" "dev_rivus_dynamodb" {
  name  = "RivusDynamoDBAccess"
  group = "dev"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid    = "RivusStoreTableAccess"
      Effect = "Allow"
      Action = [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
        "dynamodb:Scan",
        "dynamodb:DescribeTable",
        "dynamodb:DescribeContinuousBackups",
        "dynamodb:BatchGetItem",
        "dynamodb:BatchWriteItem",
      ]
      Resource = [
        "arn:${local.partition}:dynamodb:${var.aws_region}:${local.account_id}:table/rivus-store",
        "arn:${local.partition}:dynamodb:${var.aws_region}:${local.account_id}:table/rivus-store/index/*",
        "arn:${local.partition}:dynamodb:${var.aws_region}:${local.account_id}:table/rivus-signals",
        "arn:${local.partition}:dynamodb:${var.aws_region}:${local.account_id}:table/rivus-signals/index/*",
        "arn:${local.partition}:dynamodb:${var.aws_region}:${local.account_id}:table/rivus-staging-store",
        "arn:${local.partition}:dynamodb:${var.aws_region}:${local.account_id}:table/rivus-staging-store/index/*",
        "arn:${local.partition}:dynamodb:${var.aws_region}:${local.account_id}:table/rivus-staging-signals",
        "arn:${local.partition}:dynamodb:${var.aws_region}:${local.account_id}:table/rivus-staging-signals/index/*",
      ]
    }]
  })
}

# Secrets Manager access for the local dev IAM group — human operators who upload
# and inspect vendor/broker keys, so the rivus/* namespace (broker/AI/admin/
# market-data) stays readable here. Two legacy operator-namespace prefixes are
# dropped: they had zero code references and no secrets created under them. Service
# roles no longer share this breadth — they get per-service startup scopes instead
# (aws_iam_policy.rivus_secrets and the express task roles; rivus/secrets_loader.py,
# PR #626).
resource "aws_iam_group_policy" "dev_rivus_secrets" {
  name  = "RivusSecretsManagerAccess"
  group = "dev"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "RivusSecretsRead"
        Effect = "Allow"
        Action = [
          "secretsmanager:GetSecretValue",
          "secretsmanager:DescribeSecret",
        ]
        Resource = [
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/*",
        ]
      },
      {
        Sid      = "RivusSecretsList"
        Effect   = "Allow"
        Action   = "secretsmanager:ListSecrets"
        Resource = "*"
      },
    ]
  })
}

# AWS Batch access for the local dev IAM group — attaches the managed policy so
# the action list stays in one place and the dev group always stays in sync.
resource "aws_iam_group_policy_attachment" "dev_rivus_batch" {
  group      = "dev"
  policy_arn = aws_iam_policy.rivus_batch.arn
}

# CloudWatch Logs read access for AWS Batch job log streams. Allows dev1 and
# rivus-service to tail/fetch logs via `aws logs get-log-events` / `aws logs tail`.
resource "aws_iam_policy" "rivus_batch_logs_read" {
  name        = "${local.cluster_name}-rivus-batch-logs-read"
  description = "CloudWatch Logs read access for AWS Batch job log streams"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid    = "BatchJobLogsRead"
      Effect = "Allow"
      Action = [
        "logs:GetLogEvents",
        "logs:FilterLogEvents",
        "logs:DescribeLogStreams",
        "logs:DescribeLogGroups",
      ]
      Resource = [
        "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/aws/batch/job",
        "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/aws/batch/job:*",
      ]
    }]
  })
}

resource "aws_iam_group_policy_attachment" "dev_rivus_batch_logs_read" {
  group      = "dev"
  policy_arn = aws_iam_policy.rivus_batch_logs_read.arn
}

resource "aws_iam_group_policy_attachment" "rivus_service_batch_logs_read" {
  group      = aws_iam_group.rivus_service.name
  policy_arn = aws_iam_policy.rivus_batch_logs_read.arn
}

# Secrets Manager read access for the rivus-service IAM group (the legacy local
# service account that runs the Rivus server process outside ECS). Scoped to the
# UNION of the per-service startup scopes in rivus/secrets_loader.py (PR #626):
# server (smtp, rivus), agent (rivus, google_application_credentials), and
# market-data (tiingo, alpaca, twelve_data, polygon), plus the conditional
# postgres_dsn. Broker/AI/telegram groups are excluded — no service process reads
# them. postgres_dsn and google_application_credentials are operator-created (not
# Terraform-managed), so they use single-secret name patterns covering only the
# random ARN suffix.
resource "aws_iam_policy" "rivus_secrets" {
  name        = "${local.cluster_name}-rivus-secrets"
  description = "Secrets Manager read access for the rivus-service account (server/agent/market-data startup scopes)"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = ["secretsmanager:GetSecretValue"]
      Resource = concat(
        [
          # The server/agent startup scope: the two admin/SMTP groups plus the
          # 5 market-data vendor secrets, derived from
          # local.market_data_secret_names (secretsmanager.tf) so a new vendor
          # cannot half-land here.
          for k, s in aws_secretsmanager_secret.rivus : s.arn
          if contains(concat([
            "rivus/prod/smtp",
            "rivus/prod/rivus",
          ], local.market_data_secret_names), k)
        ],
        [
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/prod/postgres_dsn-*",
          "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/prod/google_application_credentials-*",
        ],
      )
    }]
  })
}

# ── Bedrock model invocation ─────────────────────────────────────────────────
# Shared policy attached to: IRSA server role, rivus-service user, dev group.
resource "aws_iam_policy" "rivus_bedrock" {
  name        = "${local.cluster_name}-rivus-bedrock"
  description = "Bedrock model invocation access for Rivus"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid    = "RivusBedrockInvoke"
      Effect = "Allow"
      Action = [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream",
        "bedrock:ListInferenceProfiles",
        "bedrock:GetInferenceProfile",
      ]
      # Bedrock foundation-model ARNs use an empty account segment so Resource "*"
      # is required. Cross-region (us.) inference profiles route invocations to
      # sibling US regions, so the condition must allow the routing set — a
      # single-region lock 403s the routed foundation-model call (staging
      # verified 2026-07-05).
      Resource = "*"
      Condition = {
        StringEquals = {
          "aws:RequestedRegion" = var.bedrock_invoke_regions
        }
      }
    }]
  })
}

resource "aws_iam_group_policy_attachment" "rivus_service_bedrock" {
  group      = aws_iam_group.rivus_service.name
  policy_arn = aws_iam_policy.rivus_bedrock.arn
}

resource "aws_iam_group_policy_attachment" "dev_rivus_bedrock" {
  group      = "dev"
  policy_arn = aws_iam_policy.rivus_bedrock.arn
}
