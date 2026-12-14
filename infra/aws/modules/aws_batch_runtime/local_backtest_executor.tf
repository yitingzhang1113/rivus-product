# Opt-in developer role for local compute against real staging data. It exists
# only when Terraform receives an exact allow-list of trusted developer IAM
# roles or users;
# an empty list leaves no assumable local runtime path.
locals {
  local_backtest_executor_user_principal_user_ids = {
    for principal_arn, user_id in var.local_backtest_executor_principal_user_ids :
    principal_arn => user_id
    if can(regex(":user/", principal_arn))
  }
  local_backtest_executor_role_principal_user_ids = {
    for principal_arn, user_id in var.local_backtest_executor_principal_user_ids :
    principal_arn => user_id
    if can(regex(":role/", principal_arn))
  }
}

resource "aws_iam_role" "local_backtest_executor" {
  count = length(var.local_backtest_executor_principal_user_ids) > 0 ? 1 : 0

  name                 = "${local.resource_prefix}-local-backtest-executor"
  max_session_duration = 14400

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [for principal_arn, user_id in var.local_backtest_executor_principal_user_ids : {
      Effect    = "Allow"
      Principal = { AWS = principal_arn }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
      Condition = {
        StringEquals                = { "aws:RequestTag/rivus_user" = user_id }
        "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
      }
    }]
  })

  lifecycle {
    # A syntactically valid foreign-account or foreign-partition ARN must never
    # become a staging trust principal. The variable validation deliberately
    # checks only generic IAM ARN shape; this runtime check binds the allow-list
    # to the account and partition Terraform is currently applying into.
    precondition {
      condition = alltrue([
        for principal_arn in keys(var.local_backtest_executor_principal_user_ids) :
        can(regex("^arn:${local.partition}:iam::${local.account_id}:(?:role|user)/[A-Za-z0-9+=,.@_/-]+$", principal_arn))
      ])
      error_message = "local_backtest_executor_principal_user_ids principals must be exact IAM role or user ARNs in the current AWS account and partition."
    }
  }

  tags = { Name = "${local.resource_prefix}-local-backtest-executor" }
}

# Trust policy approval alone does not grant the mapped developer principal
# permission to assume this role. Attach an inline policy only to each exact
# allow-listed IAM identity; session tags are required and are bound to that
# identity's configured Rivus user ID.
resource "aws_iam_user_policy" "local_backtest_executor_assume" {
  for_each = local.local_backtest_executor_user_principal_user_ids

  name = "${local.resource_prefix}-local-backtest-executor-assume"
  user = basename(each.key)

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["sts:AssumeRole", "sts:TagSession"]
      Resource = [aws_iam_role.local_backtest_executor[0].arn]
      Condition = {
        StringEquals                = { "aws:RequestTag/rivus_user" = each.value }
        "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
      }
    }]
  })
}

resource "aws_iam_role_policy" "local_backtest_executor_assume" {
  for_each = local.local_backtest_executor_role_principal_user_ids

  name = "${local.resource_prefix}-local-backtest-executor-assume"
  role = basename(each.key)

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["sts:AssumeRole", "sts:TagSession"]
      Resource = [aws_iam_role.local_backtest_executor[0].arn]
      Condition = {
        StringEquals                = { "aws:RequestTag/rivus_user" = each.value }
        "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
      }
    }]
  })
}

# The local executor is intentionally narrower than the Batch task role. It
# has only the staging S3 and DynamoDB access required by the trusted Rivus
# parent/control-plane process, plus the explicit second hop into the existing
# per-user DynamoDB role. It has no Batch, ECS, IAM, Secrets Manager, EFS, or
# CloudWatch Logs access.
resource "aws_iam_role_policy" "local_backtest_executor" {
  count = length(var.local_backtest_executor_principal_user_ids) > 0 ? 1 : 0

  name = "${local.resource_prefix}-local-backtest-executor-permissions"
  role = aws_iam_role.local_backtest_executor[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # Immutable shared bar inputs required for the approved local backtest.
        Effect = "Allow"
        Action = ["s3:GetObject"]
        Resource = [
          "${aws_s3_bucket.rivus.arn}/bar/*",
        ]
      },
      {
        # The executor session is tagged at assume-role time with the selected
        # encoded user partition. ReportWriter uses ambient S3 credentials, so
        # its result prefix is constrained here rather than bucket-wide.
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject"]
        Resource = [
          "${aws_s3_bucket.rivus.arn}/backtest_results/$${aws:PrincipalTag/rivus_user}/*",
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${aws_s3_bucket.rivus.arn}/models/$${aws:PrincipalTag/rivus_user}/*"]
      },
      {
        # Ambient credentials may mutate ONLY the shared control partition.
        # Every user partition is routed through batch_job_scoped_dynamodb.
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:BatchGetItem",
        ]
        Resource  = [aws_dynamodb_table.rivus_store.arn]
        Condition = { "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["rivus-jobstore-control"] } }
      },
      {
        # Catalog keys are shared inputs. They are read-only and their fixed
        # partition keys keep this permission separate from user data.
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:BatchGetItem",
          "dynamodb:Query",
        ]
        Resource  = [aws_dynamodb_table.rivus_store.arn]
        Condition = { "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["instruments", "fields"] } }
      },
      {
        # A local worker restores and updates its own registry in this fixed
        # control partition. It is not a user-data or GSI permission.
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:BatchGetItem",
          "dynamodb:Query",
        ]
        Resource  = [aws_dynamodb_table.rivus_store.arn]
        Condition = { "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["worker"] } }
      },
      {
        # DescribeTable exposes schema only and is required by the control
        # store's startup GSI validation; it grants no item access.
        Effect   = "Allow"
        Action   = ["dynamodb:DescribeTable"]
        Resource = [aws_dynamodb_table.rivus_store.arn]
      },
      {
        # Strategy/worldview signal metadata is shared but local backtests only
        # resolve it. No local executor signal writes are required.
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:Query",
          "dynamodb:DescribeTable",
          "dynamodb:BatchGetItem",
        ]
        Resource = [
          aws_dynamodb_table.rivus_signals.arn,
          "${aws_dynamodb_table.rivus_signals.arn}/index/*",
        ]
      },
      {
        # Application code assumes this role with a per-user session tag; the
        # target role's LeadingKeys policy remains the user-data boundary.
        Effect   = "Allow"
        Action   = ["sts:AssumeRole", "sts:TagSession"]
        Resource = [aws_iam_role.batch_job_scoped_dynamodb.arn]
      },
    ]
  })
}
