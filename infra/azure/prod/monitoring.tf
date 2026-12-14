# Azure Monitor — Log Analytics workspace + Container App/Batch diagnostic
# settings, the Azure analog of infra/aws/prod/monitoring_batch_spot.tf's
# CloudWatch log group + metric-filter setup.

resource "azurerm_log_analytics_workspace" "rivus" {
  name                = "${var.cluster_name}-logs"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = var.tags
}

resource "azurerm_monitor_diagnostic_setting" "container_apps_env" {
  name                       = "${var.cluster_name}-container-apps-diag"
  target_resource_id         = azurerm_container_app_environment.rivus.id
  log_analytics_workspace_id = azurerm_log_analytics_workspace.rivus.id

  enabled_log {
    category = "ContainerAppConsoleLogs"
  }

  enabled_log {
    category = "ContainerAppSystemLogs"
  }
}

resource "azurerm_monitor_diagnostic_setting" "batch_account" {
  name                       = "${var.cluster_name}-batch-diag"
  target_resource_id         = azurerm_batch_account.rivus.id
  log_analytics_workspace_id = azurerm_log_analytics_workspace.rivus.id

  enabled_log {
    category = "ServiceLog"
  }

  enabled_metric {
    category = "AllMetrics"
  }
}
