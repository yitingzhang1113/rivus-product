# Adopt pre-existing GCP runtime resources into this Terraform root.
#
# These resources were originally created outside this root.  Declarative import
# blocks let CI/staging applies converge the state before Terraform tries to
# create resources that already exist in the project.

import {
  to = google_secret_manager_secret.rivus["anthropic"]
  id = "projects/${var.project_id}/secrets/rivus-prod-anthropic"
}

import {
  to = google_secret_manager_secret.rivus["robinhood"]
  id = "projects/${var.project_id}/secrets/rivus-prod-robinhood"
}

import {
  to = google_secret_manager_secret.rivus["coinbase"]
  id = "projects/${var.project_id}/secrets/rivus-prod-coinbase"
}

import {
  to = google_secret_manager_secret.rivus["okx"]
  id = "projects/${var.project_id}/secrets/rivus-prod-okx"
}

import {
  to = google_secret_manager_secret.rivus["polymarket"]
  id = "projects/${var.project_id}/secrets/rivus-prod-polymarket"
}

import {
  to = google_secret_manager_secret.rivus["kalshi"]
  id = "projects/${var.project_id}/secrets/rivus-prod-kalshi"
}

import {
  to = google_secret_manager_secret.rivus["telegram"]
  id = "projects/${var.project_id}/secrets/rivus-prod-telegram"
}

import {
  to = google_secret_manager_secret.rivus["smtp"]
  id = "projects/${var.project_id}/secrets/rivus-prod-smtp"
}

import {
  to = google_secret_manager_secret.rivus["rivus"]
  id = "projects/${var.project_id}/secrets/rivus-prod-rivus"
}

import {
  to = google_secret_manager_secret.rivus["postgres-dsn"]
  id = "projects/${var.project_id}/secrets/rivus-prod-postgres-dsn"
}

import {
  to = google_secret_manager_secret.internal_service_token
  id = "projects/${var.project_id}/secrets/rivus-internal-service-token"
}

import {
  to = google_storage_bucket.market_data
  id = var.gcs_bucket_name
}

import {
  to = google_service_account.workflows
  id = "projects/${var.project_id}/serviceAccounts/rivus-workflows-sa@${var.project_id}.iam.gserviceaccount.com"
}

import {
  to = google_service_account.agent_worker
  id = "projects/${var.project_id}/serviceAccounts/rivus-agent-worker-sa@${var.project_id}.iam.gserviceaccount.com"
}

import {
  to = google_service_account.rivus_ui_staging
  id = "projects/${var.project_id}/serviceAccounts/rivus-ui-staging-sa@${var.project_id}.iam.gserviceaccount.com"
}

import {
  to = google_filestore_instance.worktrees[0]
  id = "projects/${var.project_id}/locations/${var.worktree_filestore_location}/instances/rivus-worktrees"
}

import {
  to = google_cloud_run_v2_service.rivus_server_staging
  id = "projects/${var.project_id}/locations/${var.region}/services/rivus-server-staging"
}

import {
  to = google_cloud_run_v2_service.rivus_agent_worker_staging
  id = "projects/${var.project_id}/locations/${var.region}/services/rivus-agent-worker-staging"
}

import {
  to = google_cloud_run_v2_service.rivus_compute_worker_staging
  id = "projects/${var.project_id}/locations/${var.region}/services/rivus-compute-worker-staging"
}

import {
  to = google_cloud_run_v2_service.rivus_ui_staging
  id = "projects/${var.project_id}/locations/${var.region}/services/rivus-ui-staging"
}
