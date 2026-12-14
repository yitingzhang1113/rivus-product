# Shared alarm destinations. Two topics so paging and non-paging alarms can
# carry different subscriptions later (e.g. critical -> PagerDuty, warning ->
# Slack) without touching every alarm resource that references them.
#
# Nothing in infra/ published an aws_sns_topic before this file — confirmed by
# repo-wide grep. Every aws_cloudwatch_metric_alarm added alongside this file
# alarms into one of these two topics; there is no third severity.

resource "aws_sns_topic" "alerts_critical" {
  name = "${local.cluster_name}-alerts-critical"

  tags = var.tags
}

resource "aws_sns_topic" "alerts_warning" {
  name = "${local.cluster_name}-alerts-warning"

  tags = var.tags
}

# Email is the lowest-common-denominator subscriber every operator already has;
# swap/add a PagerDuty or Slack subscription by adding another
# aws_sns_topic_subscription targeting the same topic ARN. Count-gated so a
# plan with alarm_notification_email unset stands up the alarm-and-topic
# plumbing (visible in every plan/apply) without also creating a subscription
# that would silently deliver to nobody.
resource "aws_sns_topic_subscription" "alerts_critical_email" {
  count     = var.alarm_notification_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.alerts_critical.arn
  protocol  = "email"
  endpoint  = var.alarm_notification_email
}

resource "aws_sns_topic_subscription" "alerts_warning_email" {
  count     = var.alarm_notification_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.alerts_warning.arn
  protocol  = "email"
  endpoint  = var.alarm_notification_email
}
