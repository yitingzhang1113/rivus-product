# Rivus staging UI — Cloud Run service.
#
# Cloudflare Pages remains the production frontend at app.rivus.global. This
# service gives each staging release a GCP-hosted UI endpoint tied to the same
# release_id and backend image set as the staging server and staging agent
# worker.

resource "google_service_account" "rivus_ui_staging" {
  account_id   = "rivus-ui-staging-sa"
  display_name = "Rivus staging UI service account"
}

resource "google_cloud_run_v2_service" "rivus_ui_staging" {
  name     = "rivus-ui-staging"
  location = var.region

  template {
    service_account = google_service_account.rivus_ui_staging.email

    containers {
      image = local.staging_rivus_ui_image_uri

      env {
        name  = "BACKEND_ORIGIN"
        value = google_cloud_run_v2_service.rivus_server_staging.uri
      }
      env {
        name  = "RIVUS_RELEASE_ID"
        value = local.staging_release_id
      }
      env {
        name  = "RIVUS_GIT_SHA"
        value = local.staging_git_sha
      }
      env {
        name  = "RIVUS_BACKEND_IMAGE"
        value = local.staging_rivus_image_uri
      }
      env {
        name  = "RIVUS_AGENT_WORKER_IMAGE"
        value = local.staging_agent_worker_image_uri
      }
      env {
        name  = "RIVUS_UI_IMAGE"
        value = local.staging_rivus_ui_image_uri
      }

      startup_probe {
        http_get {
          path = "/"
          port = 8080
        }
        initial_delay_seconds = 5
        period_seconds        = 5
        failure_threshold     = 12
        timeout_seconds       = 3
      }

      ports {
        container_port = 8080
      }
    }
  }

  depends_on = [
    google_cloud_run_v2_service.rivus_server_staging,
    google_service_account.rivus_ui_staging,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "ui_staging_invokes_rivus_server_staging" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_server_staging.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.rivus_ui_staging.email}"
}

resource "google_cloud_run_v2_service_iam_member" "public_invoke_rivus_ui_staging" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_ui_staging.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}
