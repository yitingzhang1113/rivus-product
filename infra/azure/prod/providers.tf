provider "azurerm" {
  subscription_id = var.azure_subscription_id

  features {
    key_vault {
      purge_soft_delete_on_destroy    = false
      recover_soft_deleted_key_vaults = true
    }
    resource_group {
      prevent_deletion_if_contains_resources = true
    }
  }
}

# Same disabled-token convention as infra/aws/prod/providers.tf: the
# Cloudflare provider must be configurable without live credentials so a
# validate/plan of this root never requires production Cloudflare access.
locals {
  cloudflare_disabled_api_token = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}

provider "cloudflare" {
  api_token = var.cloudflare_api_token != "" ? var.cloudflare_api_token : local.cloudflare_disabled_api_token
}

data "azurerm_client_config" "current" {}
