# Blob Storage account — the Azure equivalent of infra/aws/prod/s3.tf's
# aws_s3_bucket.rivus. Container-per-prefix layout mirrors the S3 bucket's
# key-prefix layout (sessions/, temp/, etc.) since Blob has no native
# sub-bucket prefix ACL/lifecycle scoping the way S3 does — each logical
# prefix becomes its own container so per-container lifecycle rules
# (storage.tf's azurerm_storage_management_policy below) can target them
# individually, the same outcome s3.tf's rule.filter.prefix achieves inline.
resource "azurerm_storage_account" "rivus" {
  name                     = local.storage_account_name
  location                 = azurerm_resource_group.rivus.location
  resource_group_name      = azurerm_resource_group.rivus.name
  account_tier             = "Standard"
  account_replication_type = var.storage_account_replication_type
  min_tls_version          = "TLS1_2"

  # A private endpoint (network.tf's azurerm_private_endpoint.blob) is
  # additive, not exclusive — the storage account's public endpoint stays
  # reachable unless disabled explicitly. This is the Azure analog of AWS's
  # aws_s3_bucket_public_access_block (infra/aws/prod/s3.tf); the Batch tier
  # that reaches this account runs untrusted user strategy code (ADR-031
  # §9, see postgres.tf), so public reachability is a real gap, not
  # defense-in-depth.
  public_network_access_enabled = false

  blob_properties {
    versioning_enabled = true

    cors_rule {
      allowed_headers    = ["*"]
      allowed_methods    = ["GET", "PUT", "POST"]
      allowed_origins    = ["https://*"]
      exposed_headers    = ["*"]
      max_age_in_seconds = 3000
    }
  }

  tags = merge(var.tags, { Name = "${var.cluster_name}-artifacts" })
}

resource "azurerm_storage_container" "sessions" {
  name                  = "sessions"
  storage_account_name  = azurerm_storage_account.rivus.name
  container_access_type = "private"
}

resource "azurerm_storage_container" "temp" {
  name                  = "temp"
  storage_account_name  = azurerm_storage_account.rivus.name
  container_access_type = "private"
}

resource "azurerm_storage_container" "artifacts" {
  name                  = "artifacts"
  storage_account_name  = azurerm_storage_account.rivus.name
  container_access_type = "private"
}

# Lifecycle rules mirroring infra/aws/prod/s3.tf's
# aws_s3_bucket_lifecycle_configuration exactly: archive sessions/ after 90d
# (S3 STANDARD_IA -> Azure Cool tier, the equivalent infrequent-access
# class), expire temp/ after 7d.
resource "azurerm_storage_management_policy" "rivus" {
  storage_account_id = azurerm_storage_account.rivus.id

  rule {
    name    = "archive-old-sessions"
    enabled = true

    filters {
      prefix_match = ["sessions/"]
      blob_types   = ["blockBlob"]
    }

    actions {
      base_blob {
        tier_to_cool_after_days_since_modification_greater_than = 90
        delete_after_days_since_modification_greater_than       = 365
      }
    }
  }

  rule {
    name    = "expire-temp"
    enabled = true

    filters {
      prefix_match = ["temp/"]
      blob_types   = ["blockBlob"]
    }

    actions {
      base_blob {
        delete_after_days_since_modification_greater_than = 7
      }
    }
  }
}
