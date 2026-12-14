data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

data "aws_secretsmanager_secret" "polymarket" {
  name = "rivus/${var.environment}/polymarket"
}

resource "terraform_data" "datadog_secret_contract" {
  count = var.datadog_enabled ? 1 : 0

  input = var.datadog_env

  lifecycle {
    precondition {
      condition     = contains(keys(var.service_secrets), "DD_API_KEY")
      error_message = "service_secrets must include DD_API_KEY when datadog_enabled=true so Datadog Agent and agentless LLM Observability can authenticate."
    }
  }
}
