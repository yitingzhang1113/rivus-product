# Azure Database for PostgreSQL Flexible Server — reuses the existing
# rivus.store_postgres.PostgresBackend against a new physical target instead
# of building a Cosmos DB backend (see docs/architecture/v3/
# architecture_decisions.md ADR-175's design-decision table).
#
# ADR-175 §3 update: Postgres Row-Level Security now exists
# (rivus/migrations/006_row_level_security.sql — FORCE ROW LEVEL SECURITY on
# rivus_store, the rivus_store_isolation policy keyed on the existing pk
# column, and a rivus_server (BYPASSRLS) / rivus_worker_scoped (NOBYPASSRLS)
# role split), with the corresponding Python enforcement in
# rivus.store_postgres.PostgresBackend's enforce_row_level_security flag and
# rivus.store_factory.make_store_backend's postgres_enforce_rls param. This
# closes the specific "no per-user isolation mechanism exists" blocker this
# comment used to document.
#
# This Terraform root still does NOT provision the two Postgres roles or run
# the migration itself — that remains an out-of-band psql/deploy step, same as
# 001_initial.sql today (see rivus/migrations/README.md). `terraform apply`
# for this root also remains blocked by the other, unrelated ADR-175 items:
# AzureBatchRegistry / _dispatch_azure are not implemented yet (§4), and no
# real Azure subscription has been used to validate these resource shapes
# (see README.md's Blockers section, items 2 and 3).
resource "azurerm_postgresql_flexible_server" "rivus" {
  name                = "${var.cluster_name}-postgres"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  version             = "16"

  delegated_subnet_id = azurerm_subnet.data.id
  private_dns_zone_id = azurerm_private_dns_zone.postgres.id

  administrator_login = var.postgres_admin_username
  # The admin password is provisioned out-of-band (Key Vault, see
  # keyvault.tf's stub secret set) and passed via a separate, gitignored
  # tfvars file at apply time — never committed to state as a literal here.
  administrator_password = var.postgres_admin_password

  sku_name   = var.postgres_sku_name
  storage_mb = var.postgres_storage_mb

  backup_retention_days        = 7
  geo_redundant_backup_enabled = false

  tags = var.tags

  depends_on = [azurerm_private_dns_zone_virtual_network_link.postgres]

  lifecycle {
    ignore_changes = [administrator_password, zone]
  }
}

resource "azurerm_postgresql_flexible_server_database" "rivus_store" {
  name      = "rivus_store"
  server_id = azurerm_postgresql_flexible_server.rivus.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}
