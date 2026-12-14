# Azure Files (NFS 4.1) share — the direct analog of infra/aws/prod/efs.tf's
# aws_efs_file_system.rivus. This is the shared /data volume
# (RIVUS_DATA_ROOT / flow_framework/v3/paths.py::get_rivus_database_dir())
# mounted by every Container App and Batch pool node.
#
# flow_framework/v3/paths.py needs ZERO code changes for this — it already
# resolves purely from the RIVUS_DATA_ROOT env var / filesystem mount point,
# with no AWS-specific logic (spec design table: "already pure-filesystem").

resource "azurerm_storage_account" "rivus_files" {
  # A separate storage account from the Blob artifacts account
  # (azurerm_storage_account.rivus in storage.tf): NFS 4.1 file shares
  # require account kind FileStorage / premium tier, which is not compatible
  # with the general-purpose v2 account used for Blob overflow storage.
  name                     = "${local.storage_account_name}f"
  location                 = azurerm_resource_group.rivus.location
  resource_group_name      = azurerm_resource_group.rivus.name
  account_tier             = "Premium"
  account_kind             = "FileStorage"
  account_replication_type = "LRS"

  tags = merge(var.tags, { Name = "${var.cluster_name}-files" })
}

resource "azurerm_storage_share" "rivus_data" {
  name               = "rivus-data"
  storage_account_id = azurerm_storage_account.rivus_files.id
  quota              = var.files_quota_gb
  enabled_protocol   = "NFS"
}

resource "azurerm_private_endpoint" "files" {
  name                = "${var.cluster_name}-files-pe"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  subnet_id           = azurerm_subnet.data.id
  tags                = var.tags

  private_service_connection {
    name                           = "${var.cluster_name}-files-psc"
    private_connection_resource_id = azurerm_storage_account.rivus_files.id
    subresource_names              = ["file"]
    is_manual_connection           = false
  }
}
