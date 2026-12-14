# Output parity with infra/aws/prod/outputs.tf: server/worker URLs, storage
# account, file share, batch pool names.

output "rivus_server_url" {
  value       = local.service_url["server"]
  description = "Public HTTPS endpoint for the Rivus server Container App."
}

output "rivus_agent_worker_url" {
  value       = local.service_url["agent_worker"]
  description = "Public HTTPS endpoint for the Rivus agent worker Container App."
}

output "rivus_compute_worker_url" {
  value       = local.service_url["compute_worker"]
  description = "Internal HTTPS endpoint for the Rivus compute worker Container App."
}

output "rivus_trading_worker_url" {
  value       = local.service_url["trading_worker"]
  description = "Internal HTTPS endpoint for the Rivus trading worker Container App."
}

output "storage_account_name" {
  value       = azurerm_storage_account.rivus.name
  description = "Blob Storage account backing the S3 equivalent (storage.tf)."
}

output "files_share_name" {
  value       = azurerm_storage_share.rivus_data.name
  description = "Azure Files (NFS 4.1) share backing the shared /data volume (files.tf)."
}

output "files_storage_account_name" {
  value       = azurerm_storage_account.rivus_files.name
  description = "Storage account hosting the Azure Files share."
}

output "batch_account_name" {
  value       = azurerm_batch_account.rivus.name
  description = "Azure Batch account name."
}

output "batch_pool_names" {
  value       = { for tier, pool in azurerm_batch_pool.tier : tier => pool.name }
  description = "Batch pool names keyed by tier (compute/live/paper/ingest)."
}

output "key_vault_name" {
  value       = azurerm_key_vault.rivus.name
  description = "Azure Key Vault name backing the Secrets Manager equivalent (keyvault.tf)."
}

output "key_vault_uri" {
  value       = azurerm_key_vault.rivus.vault_uri
  description = "Azure Key Vault URI for AZURE_KEY_VAULT_URL."
}

output "postgres_server_fqdn" {
  value       = azurerm_postgresql_flexible_server.rivus.fqdn
  description = "Postgres Flexible Server FQDN backing the PostgresBackend store (postgres.tf)."
}

output "egress_jp_ip" {
  description = "Public IP that JP-geo broker order traffic originates from. Empty when egress_jp_enabled=false."
  value       = var.egress_jp_enabled ? azurerm_public_ip.egress_jp[0].ip_address : ""
}

output "resource_group_name" {
  value = azurerm_resource_group.rivus.name
}
