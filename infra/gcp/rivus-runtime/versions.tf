terraform {
  required_version = ">= 1.5"

  backend "gcs" {
    bucket = "rivus-terraform-state"
    prefix = "gcp/rivus-runtime"
  }

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
    # google-beta is used only for the worktree-bootstrap Cloud Run job
    # (worktree_storage.tf): the GA google provider at this version does not yet
    # support NFS volumes or run_execution_token on google_cloud_run_v2_job,
    # both of which the beta provider exposes in the same 5.x family.
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 5.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}
