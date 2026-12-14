# Item 1 (CloudWatch monitoring build-out): synthetic health check for the JP
# egress proxy. The ASG's own health_check_type = "EC2" (egress_proxy/compute.tf)
# only confirms the hypervisor can reach the instance — it does not confirm
# squid is answering. This is what a human had to do by hand to diagnose the
# JP proxy incident: send a CONNECT with bad credentials and check for a fast
# 407. Runs from inside the primary VPC's private subnets so its egress source
# IP is the same NAT gateway EIP the proxy's security group actually admits
# (egress_proxy/network.tf's proxy_from_allowed rule) — a Lambda anywhere else
# would be denied at the security group before ever reaching squid.
#
# Gated on var.egress_jp_enabled, same as the proxy module itself: nothing here
# to monitor when the proxy isn't deployed.

data "archive_file" "egress_proxy_healthcheck" {
  count       = var.egress_jp_enabled ? 1 : 0
  type        = "zip"
  source_dir  = "${path.module}/lambda_src/egress_proxy_healthcheck"
  output_path = "${path.module}/.terraform-lambda-build/egress_proxy_healthcheck.zip"
}

resource "aws_security_group" "egress_proxy_healthcheck" {
  count       = var.egress_jp_enabled ? 1 : 0
  name        = "${local.cluster_name}-egress-proxy-healthcheck"
  description = "Egress-only SG for the JP egress proxy synthetic health-check Lambda"
  vpc_id      = module.vpc.vpc_id

  egress {
    description = "Reach the JP proxy port and AWS APIs (CloudWatch, STS) via the NAT gateway"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = var.tags
}

resource "aws_iam_role" "egress_proxy_healthcheck" {
  count = var.egress_jp_enabled ? 1 : 0
  name  = "${local.cluster_name}-egress-proxy-healthcheck"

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

# VPC ENI management (create/describe/delete network interfaces) so the
# function can run inside module.vpc's private subnets, plus basic log-group
# write access. Managed AWS policy, not hand-rolled: this exact permission set
# is what every VPC-attached Lambda needs and is deliberately not scoped
# tighter — the actions themselves (ec2:CreateNetworkInterface etc.) do not
# support resource-level scoping.
resource "aws_iam_role_policy_attachment" "egress_proxy_healthcheck_vpc" {
  count      = var.egress_jp_enabled ? 1 : 0
  role       = aws_iam_role.egress_proxy_healthcheck[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

# Deliberately NO secretsmanager:GetSecretValue on this role: the whole point
# of the probe is to send WRONG credentials, so it never needs the real ones.
resource "aws_iam_role_policy" "egress_proxy_healthcheck_metrics" {
  count = var.egress_jp_enabled ? 1 : 0
  name  = "${local.cluster_name}-egress-proxy-healthcheck-metrics"
  role  = aws_iam_role.egress_proxy_healthcheck[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["cloudwatch:PutMetricData"]
      Resource = "*"
      Condition = {
        StringEquals = { "cloudwatch:namespace" = "Rivus/EgressProxy" }
      }
    }]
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
  from = aws_lambda_function.egress_proxy_healthcheck
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_lambda_permission.egress_proxy_healthcheck_events
  lifecycle {
    destroy = false
  }
}

resource "aws_cloudwatch_event_rule" "egress_proxy_healthcheck_schedule" {
  count               = var.egress_jp_enabled ? 1 : 0
  name                = "${local.cluster_name}-egress-proxy-healthcheck"
  description         = "Invoke the JP egress proxy synthetic auth-challenge check"
  schedule_expression = var.egress_proxy_healthcheck_schedule
}

resource "aws_cloudwatch_event_target" "egress_proxy_healthcheck" {
  count = var.egress_jp_enabled ? 1 : 0
  rule  = aws_cloudwatch_event_rule.egress_proxy_healthcheck_schedule[0].name
  # RV-lambda-refresh-403-9e21: was aws_lambda_function.egress_proxy_healthcheck[0].arn;
  # hardcoded because that resource is no longer readable (see removed block above).
  arn = "arn:${local.partition}:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${local.cluster_name}-egress-proxy-healthcheck"
}

# The single most important alarm in this build: any failed auth-challenge
# check pages immediately. treat_missing_data = "breaching" so a Lambda that
# stops running altogether (throttled, VPC ENI exhaustion, function deleted)
# alarms exactly like a proxy that stopped answering — silence is a failure
# mode here, not an absence of signal, which is the same lesson the original
# EC2-only health check missed.
resource "aws_cloudwatch_metric_alarm" "egress_proxy_auth_challenge_failed" {
  count               = var.egress_jp_enabled ? 1 : 0
  alarm_name          = "${local.cluster_name}-egress-proxy-auth-challenge-failed"
  alarm_description   = "JP egress proxy did not answer a bad-credential CONNECT with a fast HTTP 407 + Proxy-Authenticate. Squid may be hung or down behind an otherwise-healthy EC2 instance."
  namespace           = "Rivus/EgressProxy"
  metric_name         = "AuthChallengeSuccess"
  dimensions          = { ProxyHost = split(":", module.egress_proxy_jp[0].proxy_endpoint)[0] }
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts_critical.arn]
  ok_actions          = [aws_sns_topic.alerts_critical.arn]
}

# Secondary signal: the proxy answered correctly but slowly. "Sub-second" per
# the incident writeup; alarm well above that (2s) so normal jitter does not
# page, but a proxy trending toward hung still gets flagged before it fails
# the primary check outright. Non-paging (warning topic) — the correctness
# alarm above is what pages.
resource "aws_cloudwatch_metric_alarm" "egress_proxy_auth_challenge_slow" {
  count               = var.egress_jp_enabled ? 1 : 0
  alarm_name          = "${local.cluster_name}-egress-proxy-auth-challenge-slow"
  alarm_description   = "JP egress proxy auth-challenge latency is trending toward hung, though still answering. Investigate before it starts failing the auth-challenge-failed alarm."
  namespace           = "Rivus/EgressProxy"
  metric_name         = "AuthChallengeLatencyMs"
  dimensions          = { ProxyHost = split(":", module.egress_proxy_jp[0].proxy_endpoint)[0] }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 2000
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_warning.arn]
}

# Backstop: if the function itself errors (not a network/proxy failure — an
# actual unhandled exception, e.g. a bad deploy) the two metric alarms above
# never even see a data point beyond what treat_missing_data covers. This
# alarms on the Lambda service's own Errors metric so a broken healthcheck
# function is distinguishable from "everything is fine" at a glance.
resource "aws_cloudwatch_metric_alarm" "egress_proxy_healthcheck_lambda_errors" {
  count             = var.egress_jp_enabled ? 1 : 0
  alarm_name        = "${local.cluster_name}-egress-proxy-healthcheck-lambda-errors"
  alarm_description = "The egress proxy healthcheck Lambda itself is erroring (not a proxy failure — a bug or permissions break in the check)."
  namespace         = "AWS/Lambda"
  metric_name       = "Errors"
  # RV-lambda-refresh-403-9e21: was aws_lambda_function.egress_proxy_healthcheck[0].function_name; hardcoded, see removed block above.
  dimensions          = { FunctionName = "${local.cluster_name}-egress-proxy-healthcheck" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts_warning.arn]
}
