terraform {
  required_version = ">= 1.10"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = ">= 4.0, < 5.0"
    }
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 4.40"
    }
  }

  # State backend: azurerm remote state (blob container), the Azure-native
  # analog of the AWS root's S3 backend. Not yet a real storage account —
  # this build stands up the resources this backend WOULD point at
  # (storage.tf) but does not wire a live backend block, since that would
  # require the account to already exist before `terraform init` can even
  # run against this root (chicken-and-egg on a brand-new subscription).
  # `terraform init -backend=false` is therefore how this root is validated
  # until a real backend is provisioned out-of-band and this block is
  # updated to point at it — see README.md "State backend" section.
}
