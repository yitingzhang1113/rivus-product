locals {
  resource_group_name = var.resource_group_name != "" ? var.resource_group_name : "${var.cluster_name}-prod"

  # Storage account / Key Vault names must be globally unique and constrained
  # (storage: lowercase alphanumeric, <=24 chars; Key Vault: alphanumeric +
  # hyphen, <=24 chars) — derive from the subscription ID the same way the
  # AWS root derives its S3 bucket name from the account ID (s3.tf).
  subscription_suffix = substr(data.azurerm_client_config.current.subscription_id, 0, 8)
  storage_account_name = replace(
    lower("${var.cluster_name}${local.subscription_suffix}art"),
    "-",
    ""
  )
  key_vault_name = "${var.cluster_name}-${local.subscription_suffix}-kv"

  # Four core services (ADR-018 / CLAUDE.md Architecture Governance): server
  # (:8000), agent worker (:8002), compute worker (:8001), trading worker
  # (:8003). server/agent_worker get external ingress; compute_worker/
  # trading_worker are internal-only, mirroring the AWS root's ECS Express
  # ecs_public_ingress_cidrs split (ecs_express_server.tf vs compute_worker.tf
  # /trading_worker.tf).
  core_services = {
    server = {
      port     = 8000
      external = true
    }
    agent_worker = {
      port     = 8002
      external = true
    }
    compute_worker = {
      port     = 8001
      external = false
    }
    trading_worker = {
      port     = 8003
      external = false
    }
  }
}
