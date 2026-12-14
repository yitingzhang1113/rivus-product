# Items 2, 3, 4 (CloudWatch monitoring build-out): engine lease-loss/fencing,
# sustained lease-renewal errors, and the restart-counter that hid 57 hours of
# Spot-reclaim restarts behind a durable "running" status.

# ---------------------------------------------------------------------------
# Item 2: batch_engine_lease_lost_terminating / engine_fenced.
#
# Both event strings are logged verbatim as the log message (see
# rivus/worker/db_dispatch.py's _kill_on_lease_loss and
# flow_framework/v3/live/fencing.py) into the /aws/batch/job log group that
# every Batch job type shares. Neither log call carries the engine's mode
# (paper vs live) as a structured field, so this alarm cannot be scoped to
# mode=live as specified without an application-code change to add that field
# to the logged `extra=`. Both events are exclusive to the leased-engine code
# path already (never emitted by backtest/tune/autoresearch jobs), so alarming
# on every occurrence pages on paper-engine occurrences too rather than only
# live ones — a deliberate over-scope, not a mistake: paging one extra time on
# a paper engine's lease loss is a false alarm; staying silent on a live one
# because mode wasn't threaded through is the incident this alarm exists to
# prevent. Narrowing to mode=live is a follow-up for whoever adds `mode` to
# that log call, not something this alarm can do standalone.

resource "aws_cloudwatch_log_metric_filter" "engine_lease_lost_terminating" {
  name           = "${local.cluster_name}-engine-lease-lost-terminating"
  log_group_name = aws_cloudwatch_log_group.batch_jobs.name
  pattern        = "\"batch_engine_lease_lost_terminating\""

  metric_transformation {
    name          = "EngineLeaseLostTerminating"
    namespace     = "Rivus/Engine"
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "engine_lease_lost_terminating" {
  alarm_name          = "${local.cluster_name}-engine-lease-lost-terminating"
  alarm_description   = "An engine process self-terminated after losing its lease (batch_engine_lease_lost_terminating). Any occurrence is anomalous — investigate immediately, including whether the engine's mode was live."
  namespace           = "Rivus/Engine"
  metric_name         = "EngineLeaseLostTerminating"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_critical.arn]
}

resource "aws_cloudwatch_log_metric_filter" "engine_fenced" {
  name           = "${local.cluster_name}-engine-fenced"
  log_group_name = aws_cloudwatch_log_group.batch_jobs.name
  pattern        = "\"engine_fenced\""

  metric_transformation {
    name          = "EngineFenced"
    namespace     = "Rivus/Engine"
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "engine_fenced" {
  alarm_name          = "${local.cluster_name}-engine-fenced"
  alarm_description   = "check_fencing_epoch rejected an engine process (engine_fenced) — meta not found, lease_epoch cleared, or superseded. Any occurrence is anomalous — investigate immediately, including whether the engine's mode was live."
  namespace           = "Rivus/Engine"
  metric_name         = "EngineFenced"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_critical.arn]
}

# ---------------------------------------------------------------------------
# Item 4: sustained lease-renewal errors (PR #1217) at their CRITICAL
# threshold. supervisor.py logs "engine_lease_renewal_contention" /
# "engine_lease_renewal_error" at CRITICAL once _consecutive_renewal_errors
# reaches _RENEWAL_ERROR_ALERT_THRESHOLD (2); below that it logs at WARNING.
# The metric filter matches only the CRITICAL-level line — same event names
# also appear at WARNING for a single transient error, which is expected
# noise and must not page.

resource "aws_cloudwatch_log_metric_filter" "engine_lease_renewal_critical" {
  name           = "${local.cluster_name}-engine-lease-renewal-critical"
  log_group_name = aws_cloudwatch_log_group.batch_jobs.name
  pattern        = "\"[CRITICAL]\" ?\"engine_lease_renewal_contention\" ?\"engine_lease_renewal_error\""

  metric_transformation {
    name          = "EngineLeaseRenewalCritical"
    namespace     = "Rivus/Engine"
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "engine_lease_renewal_critical" {
  alarm_name          = "${local.cluster_name}-engine-lease-renewal-critical"
  alarm_description   = "An engine has hit _RENEWAL_ERROR_ALERT_THRESHOLD (2) consecutive lease-renewal failures (engine_lease_renewal_contention or engine_lease_renewal_error at CRITICAL). Previously only logged; this pages."
  namespace           = "Rivus/Engine"
  metric_name         = "EngineLeaseRenewalCritical"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_critical.arn]
}

# ---------------------------------------------------------------------------
# Item 3: engine restart counter. Durable engine state (created_at) does not
# change on a Spot-reclaim restart, only batch_job_id does — which is exactly
# what let 57 hours of restarts read as one continuously "running" engine.
# Neither of those fields is emitted to CloudWatch anywhere (confirmed by
# reading rivus/worker/batch_registry.py: create()/_record() write straight
# to DynamoDB, list_attempts() is an on-demand read-through against the Batch
# API, never a push). Rather than add CloudWatch emission inside the trading
# app's write path, this Lambda independently audits the same public AWS
# Batch ListJobs/DescribeJobs API list_attempts() already reads from: a Batch
# job's NAME is deterministic per rivus job_id (_job_name in
# batch_registry.py), so a restart shows up as a second, distinct jobId under
# that same stable jobName — observable without touching DynamoDB or the app.

data "archive_file" "engine_restart_monitor" {
  type        = "zip"
  source_dir  = "${path.module}/lambda_src/engine_restart_monitor"
  output_path = "${path.module}/.terraform-lambda-build/engine_restart_monitor.zip"
}

resource "aws_iam_role" "engine_restart_monitor" {
  name = "${local.cluster_name}-engine-restart-monitor"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy_attachment" "engine_restart_monitor_logs" {
  role       = aws_iam_role.engine_restart_monitor.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "engine_restart_monitor_batch_read" {
  name = "${local.cluster_name}-engine-restart-monitor-batch-read"
  role = aws_iam_role.engine_restart_monitor.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # Read-only: this auditor only lists/describes, never submits, cancels,
        # or terminates a Batch job.
        Effect   = "Allow"
        Action   = ["batch:ListJobs", "batch:DescribeJobs"]
        Resource = "*"
      },
      {
        Effect   = "Allow"
        Action   = ["cloudwatch:PutMetricData"]
        Resource = "*"
        Condition = {
          StringEquals = { "cloudwatch:namespace" = "Rivus/Engine" }
        }
      },
    ]
  })
}

# RV-lambda-refresh-403-9e21: lambda:GetFunction and lambda:GetPolicy against
# this function started returning 403 AccessDeniedException (empty message,
# no CloudTrail record) for every identity we've tested on 2026-08-12, with
# no corresponding change on our side -- blocking every prod deploy since,
# because Terraform refuses to plan while any managed resource fails refresh.
# AWS Support case open. Dropped from state (not destroyed -- the live
# function and its EventBridge schedule/permission are untouched and keep
# running) so the rest of the stack can deploy; downstream references below
# switched from computed attributes to the function's deterministic name/ARN
# since Terraform can no longer read it. Re-add a normal `resource` block
# once AWS Support resolves the underlying block.
removed {
  from = aws_lambda_function.engine_restart_monitor
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_lambda_permission.engine_restart_monitor_events
  lifecycle {
    destroy = false
  }
}

resource "aws_cloudwatch_event_rule" "engine_restart_monitor_schedule" {
  name                = "${local.cluster_name}-engine-restart-monitor"
  description         = "Audit AWS Batch for engine job names with multiple recent job submissions (Spot-reclaim restarts hidden behind a stable durable status)"
  schedule_expression = var.engine_restart_monitor_schedule
}

resource "aws_cloudwatch_event_target" "engine_restart_monitor" {
  rule = aws_cloudwatch_event_rule.engine_restart_monitor_schedule.name
  # RV-lambda-refresh-403-9e21: was aws_lambda_function.engine_restart_monitor.arn;
  # hardcoded because that resource is no longer readable (see removed block above).
  arn = "arn:${local.partition}:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${local.cluster_name}-engine-restart-monitor"
}

# Threshold 3: a healthy engine has exactly 1 submission in the lookback
# window. 2 is a single restart, which a single Spot reclaim can produce
# without necessarily indicating a problem (the retry_strategy in
# aws_batch_compute/batch.tf already retries "Host EC2*" reclaims
# automatically). 3+ distinct submissions for the SAME engine inside 24h is
# the repeated-restart pattern the incident showed, not an isolated blip.
resource "aws_cloudwatch_metric_alarm" "engine_restart_rate_high" {
  alarm_name          = "${local.cluster_name}-engine-restart-rate-high"
  alarm_description   = "At least one engine has 3+ distinct Batch job submissions under the same job name within the lookback window — repeated restarts that durable engine state (created_at unchanged) would not otherwise surface. Check the Lambda's last output (CloudWatch Logs) for which engine."
  namespace           = "Rivus/Engine"
  metric_name         = "EngineJobSubmissionsMax"
  statistic           = "Maximum"
  period              = 900
  evaluation_periods  = 1
  threshold           = 3
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_critical.arn]
}

# Backstop for the restart monitor itself, mirroring
# egress_proxy_healthcheck_lambda_errors: without this, the monitor built to
# catch "durable state kept reporting the engine as running while nothing was
# actually happening" could suffer the identical silent-failure class itself
# — engine_restart_rate_high's treat_missing_data = "notBreaching" means a
# Lambda that stops running (throttled, IAM drift, an EventBridge target
# misconfiguration) produces no alarm at all, only an absence of metric data.
resource "aws_cloudwatch_metric_alarm" "engine_restart_monitor_lambda_errors" {
  alarm_name        = "${local.cluster_name}-engine-restart-monitor-lambda-errors"
  alarm_description = "The engine-restart-monitor Lambda itself is erroring — restart detection may be silently blind."
  namespace         = "AWS/Lambda"
  metric_name       = "Errors"
  # RV-lambda-refresh-403-9e21: was aws_lambda_function.engine_restart_monitor.function_name; hardcoded, see removed block above.
  dimensions          = { FunctionName = "${local.cluster_name}-engine-restart-monitor" }
  statistic           = "Sum"
  period              = 900
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_warning.arn]
}

# Absence-of-invocation backstop: the Errors alarm above only fires if the
# Lambda runs and throws. If EventBridge stops invoking it at all (rule
# disabled, target detached, permission revoked), Errors stays at zero right
# alongside EngineJobSubmissionsMax going quiet — indistinguishable from "no
# restarts happening" without this. Three missed 15-minute schedules (45 min)
# before paging, so a single delayed invocation does not trip it.
resource "aws_cloudwatch_metric_alarm" "engine_restart_monitor_not_invoked" {
  alarm_name        = "${local.cluster_name}-engine-restart-monitor-not-invoked"
  alarm_description = "The engine-restart-monitor Lambda has not been invoked recently — EventBridge schedule/target may be broken, and restart detection is blind until this is fixed."
  namespace         = "AWS/Lambda"
  metric_name       = "Invocations"
  # RV-lambda-refresh-403-9e21: was aws_lambda_function.engine_restart_monitor.function_name; hardcoded, see removed block above.
  dimensions          = { FunctionName = "${local.cluster_name}-engine-restart-monitor" }
  statistic           = "Sum"
  period              = 2700
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts_warning.arn]
}

# The Batch API scan itself can be capped mid-run (see
# _MAX_LIST_JOBS_PAGES_PER_STATUS in the Lambda) if the shared job queue's
# history has grown too large to fully describe in one invocation — that is
# an under-count risk, not a crash, so it would not show up in Errors above.
resource "aws_cloudwatch_metric_alarm" "engine_restart_monitor_scan_incomplete" {
  alarm_name          = "${local.cluster_name}-engine-restart-monitor-scan-incomplete"
  alarm_description   = "engine-restart-monitor hit its per-status ListJobs page cap and could not fully scan the job queue — restart counts for this run may be under-reported. Consider narrowing the scan or raising the cap."
  namespace           = "Rivus/Engine"
  metric_name         = "EngineRestartMonitorScanIncomplete"
  statistic           = "Maximum"
  period              = 900
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_warning.arn]
}
