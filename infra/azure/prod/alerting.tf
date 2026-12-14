# Alert rules + Action Group — the Azure analog of infra/aws/prod/
# alerting.tf's SNS topics (rivus-alerts-critical / rivus-alerts-warning)
# and CloudWatch alarms. Same empty-string-disables-the-subscriber
# convention as var.alarm_notification_email everywhere else in this root.

resource "azurerm_monitor_action_group" "rivus" {
  name                = "${var.cluster_name}-alerts"
  resource_group_name = azurerm_resource_group.rivus.name
  short_name          = "rivusalerts"
  tags                = var.tags

  dynamic "email_receiver" {
    for_each = var.alarm_notification_email != "" ? [var.alarm_notification_email] : []
    content {
      name          = "operator"
      email_address = email_receiver.value
    }
  }
}

# Batch pool node-failure rate — the Azure analog of
# monitoring_batch_spot.tf's Spot-interruption/task-failure alarm.
resource "azurerm_monitor_metric_alert" "batch_pool_node_errors" {
  name                = "${var.cluster_name}-batch-pool-node-errors"
  resource_group_name = azurerm_resource_group.rivus.name
  scopes              = [azurerm_batch_account.rivus.id]
  description         = "Alert when Batch pool nodes enter an unusable state."
  severity            = 2
  frequency           = "PT15M"
  window_size         = "PT30M"
  tags                = var.tags

  criteria {
    metric_namespace = "Microsoft.Batch/batchAccounts"
    metric_name      = "PoolCreateNodeErrorCount"
    aggregation      = "Total"
    operator         = "GreaterThan"
    threshold        = 0
  }

  action {
    action_group_id = azurerm_monitor_action_group.rivus.id
  }
}

# Container Apps restart/failure rate — the Azure analog of
# monitoring_engine.tf's ECS task-failure alarm.
resource "azurerm_monitor_metric_alert" "container_apps_replica_restarts" {
  for_each            = local.core_services
  name                = "${var.cluster_name}-${replace(each.key, "_", "-")}-restarts"
  resource_group_name = azurerm_resource_group.rivus.name
  scopes              = [azurerm_container_app.core[each.key].id]
  description         = "Alert on repeated replica restarts for the ${each.key} Container App."
  severity            = 2
  frequency           = "PT15M"
  window_size         = "PT30M"
  tags                = var.tags

  criteria {
    metric_namespace = "Microsoft.App/containerApps"
    metric_name      = "RestartCount"
    aggregation      = "Total"
    operator         = "GreaterThan"
    threshold        = 3
  }

  action {
    action_group_id = azurerm_monitor_action_group.rivus.id
  }
}
