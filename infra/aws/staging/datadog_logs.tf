resource "aws_cloudwatch_log_account_policy" "datadog_forward_all_logs" {
  # ponytail: paused 2026-08-14 to stop Datadog log-forwarding cost after the
  # /aws/batch/job STRATEGY_EVALUATED volume spike (see 2c007fd6e5, ADR-174).
  # Set back to 1 to resume forwarding.
  count = 0

  policy_name = var.datadog_log_account_policy_name
  policy_type = "SUBSCRIPTION_FILTER_POLICY"
  scope       = "ALL"

  policy_document = jsonencode({
    DestinationArn = var.datadog_log_forwarder_lambda_arn
    FilterPattern  = ""
    Distribution   = "Random"
  })

  selection_criteria = "LogGroupName NOT IN [\"${var.datadog_forwarder_log_group_name}\"]"
}
