# Azure Key Vault — mirrors infra/aws/prod/secretsmanager.tf's for-each and
# secret-name set exactly. Values are populated out-of-band (operator upload
# via `az keyvault secret set`), never in Terraform state — this root only
# declares the empty secret containers, the same "stub secret" contract as
# the AWS root's aws_secretsmanager_secret resources.
locals {
  rivus_secrets = {
    "rivus/prod/anthropic"    = "Anthropic API key"
    "rivus/prod/robinhood"    = "Robinhood broker credentials"
    "rivus/prod/coinbase"     = "Coinbase broker credentials"
    "rivus/prod/okx"          = "OKX broker credentials"
    "rivus/prod/polymarket"   = "Polymarket prediction market credentials"
    "rivus/prod/kalshi"       = "Kalshi prediction market credentials"
    "rivus/prod/smtp"         = "SMTP password"
    "rivus/prod/rivus"        = "Rivus admin token"
    "rivus/prod/tiingo"       = "Tiingo market-data API key (TIINGO_KEY)"
    "rivus/prod/alpaca"       = "Alpaca market-data credentials (ALPACA_KEY/ALPACA_SECRET)"
    "rivus/prod/twelve_data"  = "Twelve Data market-data API key (TWELVE_DATA_KEY)"
    "rivus/prod/polygon"      = "Polygon market-data API key (POLYGON_KEY)"
    "rivus/prod/sec_xbrl"     = "SEC EDGAR fair-access contact User-Agent (SEC_XBRL_USER_AGENT) — a required request header, not a credential"
    "rivus/prod/databento"    = "Databento historical tick/depth API key (DATABENTO_KEY)"
    "rivus/prod/postgres_dsn" = "Postgres Flexible Server connection string"
  }

  # THE single source every market-data GetSecret allowlist in this root
  # would derive from (batch.tf, container_apps.tf, identity.tf) — same role
  # this local plays in infra/aws/prod/secretsmanager.tf. Must stay equal to
  # rivus/secrets_loader.py::_MARKET_DATA_SECRET_TEMPLATES; that equality is
  # enforced by
  # tests/infra/test_market_data_secret_allowlist_parity.py::test_azure_prod_root_market_data_names_match_python.
  market_data_secret_names = [
    "rivus/prod/tiingo",
    "rivus/prod/alpaca",
    "rivus/prod/twelve_data",
    "rivus/prod/polygon",
    "rivus/prod/sec_xbrl",
    "rivus/prod/databento",
  ]

  # Key Vault secret names may only contain alphanumerics and hyphens (no
  # "/"), so the logical rivus/{env}/{group} name is mapped the same way
  # rivus/secrets_loader.py::_gcp_secret_id maps it for GCP Secret Manager —
  # slashes and underscores become hyphens, e.g. "rivus/prod/smtp" ->
  # "rivus-prod-smtp". Azure's Key Vault client
  # (_get_azure_secret_string in secrets_loader.py) applies the identical
  # transform at read time, so the two must stay in lockstep by construction,
  # not by a separate parity test.
  rivus_secrets_key_vault_ids = {
    for logical_name, description in local.rivus_secrets :
    logical_name => replace(replace(logical_name, "/", "-"), "_", "-")
  }
}

resource "azurerm_key_vault" "rivus" {
  name                = local.key_vault_name
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  tenant_id           = data.azurerm_client_config.current.tenant_id
  sku_name            = "standard"

  purge_protection_enabled   = true
  soft_delete_retention_days = 30

  tags = var.tags
}

resource "azurerm_key_vault_access_policy" "terraform" {
  key_vault_id = azurerm_key_vault.rivus.id
  tenant_id    = data.azurerm_client_config.current.tenant_id
  object_id    = data.azurerm_client_config.current.object_id

  secret_permissions = ["Get", "List", "Set", "Delete", "Purge"]
}

# Stub secrets only — every value here is a placeholder. The real values are
# uploaded out-of-band by an operator, exactly as the AWS root's secret
# bodies are never populated by Terraform either (secretsmanager.tf declares
# aws_secretsmanager_secret, never aws_secretsmanager_secret_version).
resource "azurerm_key_vault_secret" "rivus" {
  for_each     = local.rivus_secrets_key_vault_ids
  name         = each.value
  value        = "REPLACE_ME"
  key_vault_id = azurerm_key_vault.rivus.id

  tags = merge(var.tags, { Name = each.key })

  lifecycle {
    ignore_changes = [value]
  }

  depends_on = [azurerm_key_vault_access_policy.terraform]
}
