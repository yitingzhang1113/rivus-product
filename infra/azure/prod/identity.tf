# Managed Identities + RBAC — the Azure analog of infra/aws/prod/iam.tf's
# execution-vs-application identity split (aws_iam_role.batch_job_execution
# vs aws_iam_role.batch_job): Azure Container Apps and Batch pools use
# user-assigned Managed Identities instead of IAM roles/instance profiles,
# with Azure AD role assignments in place of IAM policies.
#
# No per-user AssumeRole/session-tag analog is created here — Azure has no
# primitive equivalent to sts:AssumeRole + sts:TagSession
# (rivus/store_dynamodb.py's RIVUS_DYNAMO_SCOPED_ROLE_ARN /
# ADR-038 decision 5). Inventing one here would be exactly the RLS/isolation
# gap ADR-175 records as an open blocker — see postgres.tf's comment and the
# ADR itself. This file only wires each service's OWN least-privilege
# identity to the resources it must reach, the same shape as the AWS root's
# execution/application role pair.

resource "azurerm_user_assigned_identity" "container_apps" {
  name                = "${var.cluster_name}-container-apps-identity"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  tags                = var.tags
}

resource "azurerm_user_assigned_identity" "batch_pool" {
  name                = "${var.cluster_name}-batch-pool-identity"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  tags                = var.tags
}

# ACR pull — the Container Apps and Batch pool identities both need to pull
# the shared rivus_image, the Azure analog of the AWS root's
# AmazonECSTaskExecutionRolePolicy attachment (ECR pull permission).
resource "azurerm_role_assignment" "container_apps_acr_pull" {
  scope                = azurerm_resource_group.rivus.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.container_apps.principal_id
}

resource "azurerm_role_assignment" "batch_pool_acr_pull" {
  scope                = azurerm_resource_group.rivus.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.batch_pool.principal_id
}

# Blob Storage read/write — the analog of the AWS root's S3 GetObject/
# PutObject/ListBucket application-role grant (batch.tf's
# aws_iam_role_policy.batch_job_permissions).
resource "azurerm_role_assignment" "container_apps_blob_contributor" {
  scope                = azurerm_storage_account.rivus.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.container_apps.principal_id
}

resource "azurerm_role_assignment" "batch_pool_blob_contributor" {
  scope                = azurerm_storage_account.rivus.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.batch_pool.principal_id
}

# Key Vault secret read — both identities need to fetch the market-data /
# platform secret groups their least-privilege scope allows
# (rivus/secrets_loader.py's server/agent/market-data scopes). A single
# access policy per identity, not per-secret, mirrors the AWS root's
# per-role (not per-secret) Secrets Manager GetSecretValue statement.
resource "azurerm_key_vault_access_policy" "container_apps" {
  key_vault_id = azurerm_key_vault.rivus.id
  tenant_id    = data.azurerm_client_config.current.tenant_id
  object_id    = azurerm_user_assigned_identity.container_apps.principal_id

  secret_permissions = ["Get", "List"]
}

resource "azurerm_key_vault_access_policy" "batch_pool" {
  key_vault_id = azurerm_key_vault.rivus.id
  tenant_id    = data.azurerm_client_config.current.tenant_id
  object_id    = azurerm_user_assigned_identity.batch_pool.principal_id

  secret_permissions = ["Get", "List"]
}
