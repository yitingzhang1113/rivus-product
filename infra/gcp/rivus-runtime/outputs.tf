output "cloud_run_url" {
  description = "Public URL of the Rivus Cloud Run service."
  value       = google_cloud_run_v2_service.rivus_server.uri
}

output "rivus_staging_ui_url" {
  description = "Public URL of the Rivus staging UI Cloud Run service."
  value       = google_cloud_run_v2_service.rivus_ui_staging.uri
}

output "release_id" {
  description = "Release identifier deployed across staging backend, staging agent worker, and test UI."
  value       = var.release_id
}

output "git_sha" {
  description = "Git SHA used to build the deployed release artifacts."
  value       = var.git_sha
}

output "release_images" {
  description = "Immutable image URIs deployed for this release."
  value = {
    backend        = var.rivus_image_uri
    agent_worker   = var.agent_worker_image_uri
    compute_worker = local.compute_worker_image_uri
    ui             = var.rivus_ui_image_uri
  }
}

output "cloud_sql_connection_name" {
  description = "Cloud SQL instance connection name (project:region:instance) for the Cloud SQL proxy / connector."
  value       = google_sql_database_instance.preflight.connection_name
}

output "artifact_registry_url" {
  description = "Full Artifact Registry repository URL for pushing the rivus-server image."
  value       = local.artifact_registry_url
}

output "gcs_bucket_name" {
  description = "Name of the market-data GCS bucket."
  value       = google_storage_bucket.market_data.name
}

output "workflows_sa_email" {
  description = "Email of the Workflows service account."
  value       = google_service_account.workflows.email
}

output "batch_sa_email" {
  description = "Email of the Batch service account."
  value       = google_service_account.batch.email
}

output "workspaces_bucket_name" {
  description = "Name of the per-user workspace GCS bucket (ADR-029 workspace kernel)."
  value       = google_storage_bucket.workspaces.name
}

output "worktree_root_path" {
  description = "RIVUS_WORKTREE_ROOT used by the agent worker. Points at the Filestore mount when worktree_filestore_enabled=true; otherwise the Cloud Run writable temp directory."
  value       = local.worktree_root_path
}

output "worktree_filestore_ip" {
  description = "Private Filestore IP address for the shared agent-worker worktree NFS mount when enabled."
  value       = var.worktree_filestore_enabled ? google_filestore_instance.worktrees[0].networks[0].ip_addresses[0] : null
}
