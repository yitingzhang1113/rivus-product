# Item 5 (CloudWatch monitoring build-out): Spot reclaim rate on the AWS
# Batch EC2 Spot compute environment that runs engine (and every other) job.
#
# aws_batch_compute/batch.tf's retry_strategy already retries a job whose
# onStatusReason matches "Host EC2*" (the one production-verified EC2 Spot
# reclaim status reason) up to 3 attempts, so isolated reclaims are expected
# and self-healing — this alarm is for an abnormal RATE of reclaims (capacity
# pressure, an AZ having a bad day), not any single reclaim.
#
# No Lambda needed: AWS Batch emits a native EventBridge "Batch Job State
# Change" event on every status transition, including the reclaim's FAILED
# transition with a statusReason prefixed "Host EC2" — the same string the
# job definition's retry_strategy already matches on. That is routed straight
# into a CloudWatch Logs group (a passive sink, no compute), counted with a
# metric filter, and alarmed on the resulting rate.

resource "aws_cloudwatch_log_group" "batch_spot_reclaims" {
  name              = "/aws/events/${local.cluster_name}-batch-spot-reclaims"
  retention_in_days = 30

  tags = var.tags
}

resource "aws_cloudwatch_event_rule" "batch_spot_reclaim" {
  name        = "${local.cluster_name}-batch-spot-reclaim"
  description = "AWS Batch job FAILED with a Host EC2* status reason — an EC2 Spot reclaim, matching the same prefix the job definitions' retry_strategy already retries on"

  event_pattern = jsonencode({
    source      = ["aws.batch"]
    detail-type = ["Batch Job State Change"]
    detail = {
      status       = ["FAILED"]
      jobQueue     = [module.batch_compute.job_queue_arn]
      statusReason = [{ prefix = "Host EC2" }]
    }
  })
}

resource "aws_cloudwatch_event_target" "batch_spot_reclaim_logs" {
  rule = aws_cloudwatch_event_rule.batch_spot_reclaim.name
  arn  = aws_cloudwatch_log_group.batch_spot_reclaims.arn
}

# EventBridge needs an explicit resource policy to write into a CloudWatch
# Logs group (unlike Lambda, there is no IAM role on the target side).
# Scoped by aws:SourceArn to this one rule so no other account's or region's
# EventBridge rule could target this log group.
resource "aws_cloudwatch_log_resource_policy" "batch_spot_reclaim_events" {
  policy_name = "${local.cluster_name}-batch-spot-reclaim-events"

  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource  = "${aws_cloudwatch_log_group.batch_spot_reclaims.arn}:*"
      Condition = {
        ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.batch_spot_reclaim.arn }
      }
    }]
  })
}

resource "aws_cloudwatch_log_metric_filter" "batch_spot_reclaims" {
  name           = "${local.cluster_name}-batch-spot-reclaims"
  log_group_name = aws_cloudwatch_log_group.batch_spot_reclaims.name
  # Every entry in this log group already passed the event rule's FAILED +
  # "Host EC2*" filter, so no further pattern is needed — count every entry.
  pattern = ""

  metric_transformation {
    name          = "BatchSpotReclaims"
    namespace     = "Rivus/Batch"
    value         = "1"
    default_value = "0"
  }
}

# Conservative, not hair-trigger: isolated reclaims already self-heal via
# retry_strategy. More than 5 in a rolling hour across the whole compute
# environment is the abnormal-rate signal (capacity pressure, a bad AZ) that
# is worth a human looking at spot-price/capacity trends, not each retry.
# Non-paging: nothing is failing outright while the retry budget holds.
resource "aws_cloudwatch_metric_alarm" "batch_spot_reclaim_rate_high" {
  alarm_name          = "${local.cluster_name}-batch-spot-reclaim-rate-high"
  alarm_description   = "More than 5 AWS Batch EC2 Spot reclaims (Host EC2* FAILED transitions) in the last hour on ${module.batch_compute.job_queue_name}. Each is individually retried, but a sustained high rate risks exhausting a job's retry_strategy budget (3 attempts) and points at capacity/pricing pressure worth investigating."
  namespace           = "Rivus/Batch"
  metric_name         = "BatchSpotReclaims"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_warning.arn]
}
