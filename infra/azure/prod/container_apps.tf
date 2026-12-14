# Azure Container Apps — the four core Rivus services (ADR-018 / CLAUDE.md
# Architecture Governance), one image from ACR differentiated by
# command/port, mirroring infra/aws/prod/ecs_express_server.tf +
# compute_worker.tf's cross-service env-var wiring: each worker's own URL is
# derived and injected into the server's environment so the server can reach
# every worker over its Container Apps FQDN.

resource "azurerm_container_app_environment" "rivus" {
  name                     = "${var.cluster_name}-env"
  location                 = azurerm_resource_group.rivus.location
  resource_group_name      = azurerm_resource_group.rivus.name
  infrastructure_subnet_id = azurerm_subnet.app.id
  tags                     = var.tags
}

# The four workers' internal FQDNs, derived the same way
# ecs_express_server.tf derives each worker's ingress_paths[0].endpoint for
# injection into the server's env — computed here so container_apps.tf can
# build every service's env block without a dependency cycle (a Container
# App's own FQDN is only known after `azurerm_container_app` creates it, but
# Azure Container Apps FQDNs are deterministic from
# <app-name>.<environment default domain>, so they can be computed ahead of
# creation instead of waiting on a real output).
locals {
  service_fqdn = {
    for name, svc in local.core_services :
    name => "${var.cluster_name}-${replace(name, "_", "-")}.${azurerm_container_app_environment.rivus.default_domain}"
  }

  service_url = {
    for name, url in local.service_fqdn : name => "https://${url}"
  }

  # Cross-service wiring: the server needs every worker's URL; each worker
  # needs the server's internal API URL — the same pattern
  # ecs_express_server.tf's env-var for-comprehension implements.
  common_env = {
    RIVUS_DATA_ROOT          = "/data"
    RIVUS_CLOUD_BACKEND      = "azure"
    RIVUS_STORE_BACKEND      = "postgres"
    AZURE_KEY_VAULT_URL      = azurerm_key_vault.rivus.vault_uri
    RIVUS_MCP_PUBLIC_URL     = var.rivus_mcp_public_url
    RIVUS_APP_URL            = var.rivus_app_url
    RIVUS_CORS_ORIGINS       = var.rivus_cors_origins
    RIVUS_INTERNAL_API_URL   = local.service_url["server"]
    RIVUS_AGENT_WORKER_URL   = local.service_url["agent_worker"]
    RIVUS_COMPUTE_WORKER_URL = local.service_url["compute_worker"]
    RIVUS_TRADING_WORKER_URL = local.service_url["trading_worker"]
    WORKER_BACKEND           = "azure_batch"
  }

  container_commands = {
    server         = ["python", "-m", "rivus.server"]
    agent_worker   = ["python", "-m", "rivus.agent_worker.app"]
    compute_worker = ["python", "-m", "rivus.compute_worker.app"]
    trading_worker = ["python", "-m", "rivus.trading_worker.app"]
  }
}

resource "azurerm_container_app" "core" {
  for_each = local.core_services

  name                         = "${var.cluster_name}-${replace(each.key, "_", "-")}"
  container_app_environment_id = azurerm_container_app_environment.rivus.id
  resource_group_name          = azurerm_resource_group.rivus.name
  revision_mode                = "Single"
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.container_apps.id]
  }

  registry {
    server   = var.acr_login_server
    identity = azurerm_user_assigned_identity.container_apps.id
  }

  template {
    min_replicas = var.container_apps_min_replicas[each.key]
    max_replicas = var.container_apps_max_replicas[each.key]

    container {
      name    = "${var.cluster_name}-${replace(each.key, "_", "-")}"
      image   = var.rivus_image
      cpu     = var.container_apps_cpu[each.key]
      memory  = "${var.container_apps_memory_gi[each.key]}Gi"
      command = local.container_commands[each.key]

      dynamic "env" {
        for_each = local.common_env
        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name  = "PORT"
        value = tostring(each.value.port)
      }
    }
  }

  ingress {
    external_enabled = each.value.external
    target_port      = each.value.port
    transport        = "http"

    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }
}
