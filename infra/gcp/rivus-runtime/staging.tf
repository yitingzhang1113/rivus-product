# Staging Cloud Run services.
#
# These services let the release workflow prove a backend + agent + UI image set
# without changing the shared rivus-server / rivus-agent-worker services used by
# other GCP entry points.

locals {
  staging_server_url              = "https://rivus-server-staging-${data.google_project.this.number}.${var.region}.run.app"
  staging_agent_worker_url        = "https://rivus-agent-worker-staging-${data.google_project.this.number}.${var.region}.run.app"
  staging_agent_worker_sa_email   = "rivus-agent-worker-sa@${var.project_id}.iam.gserviceaccount.com"
  staging_ui_sa_email             = "rivus-ui-staging-sa@${var.project_id}.iam.gserviceaccount.com"
  staging_cloud_sql_instance_name = "${var.project_id}:${var.region}:rivus-evalos-db"
  staging_cloud_run_callback_url  = "${local.staging_server_url}/api/preflight/cloud-workflows/callback"
}

resource "google_cloud_run_v2_service" "rivus_server_staging" {
  name     = "rivus-server-staging"
  location = var.region

  template {
    service_account = local.workflows_sa_email

    scaling {
      min_instance_count = 1
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [local.staging_cloud_sql_instance_name]
      }
    }

    dynamic "volumes" {
      for_each = var.worktree_filestore_enabled ? [1] : []
      content {
        name = "worktrees"
        nfs {
          server = google_filestore_instance.worktrees[0].networks[0].ip_addresses[0]
          path   = "/worktrees"
        }
      }
    }

    dynamic "vpc_access" {
      for_each = var.worktree_filestore_enabled ? [1] : []
      content {
        egress = "PRIVATE_RANGES_ONLY"
        network_interfaces {
          network = var.worktree_filestore_network
        }
      }
    }

    containers {
      # Named so Cloud Run can run the Datadog Agent sidecar alongside it.
      name  = "rivus-server"
      image = local.staging_rivus_image_uri

      # Start only after the Agent's APM/DogStatsD ports are listening, so
      # early traces/metrics are not dropped during cold start.
      depends_on = var.datadog_agent_sidecar_staging_enabled ? ["datadog-agent"] : []

      dynamic "env" {
        for_each = local.staging_server_datadog_environment
        content {
          name  = env.value.name
          value = env.value.value
        }
      }

      dynamic "env" {
        for_each = var.datadog_enabled && var.datadog_agentless_enabled ? [1] : []
        content {
          name = "DD_API_KEY"
          value_source {
            secret_key_ref {
              secret  = data.google_secret_manager_secret.datadog_api_key[0].secret_id
              version = "latest"
            }
          }
        }
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "4Gi"
        }
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      dynamic "volume_mounts" {
        for_each = var.worktree_filestore_enabled ? [1] : []
        content {
          name       = "worktrees"
          mount_path = "/mnt/rivus-worktrees"
        }
      }

      env {
        name  = "RIVUS_CLOUD_BACKEND"
        value = "gcp"
      }
      env {
        name  = "RIVUS_STORE_BACKEND"
        value = "postgres"
      }
      # Main app storage is Postgres on GCP, but result reconciliation still
      # reads backtest stats from the shared DynamoDB result store.
      env {
        name  = "RIVUS_DYNAMO_TABLE"
        value = var.rivus_dynamo_table
      }
      # Cloud Run server instances do not mount the compute-worker /data volume.
      # Keep server-local scratch state on the writable ephemeral filesystem so
      # background paper-trading ticks do not try to create /data.
      env {
        name  = "RIVUS_DATA_ROOT"
        value = "/tmp/rivus-data"
      }
      env {
        name  = "RIVUS_WORKTREE_ROOT"
        value = local.worktree_root_path
      }
      env {
        name  = "RIVUS_RELEASE_ID"
        value = local.staging_release_id
      }
      env {
        name  = "RIVUS_DATADOG_SECRET_REFRESH_NONCE"
        value = var.datadog_staging_secret_refresh_nonce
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
        name  = "RIVUS_COMPUTE_WORKER_IMAGE"
        value = local.staging_compute_worker_image_uri
      }
      env {
        name  = "RIVUS_UI_IMAGE"
        value = local.staging_rivus_ui_image_uri
      }
      env {
        name  = "RIVUS_MCP_PUBLIC_URL"
        value = local.staging_mcp_public_url
      }
      env {
        name  = "RIVUS_INTERNAL_API_URL"
        value = "http://127.0.0.1:8000"
      }
      env {
        name  = "RIVUS_APP_URL"
        value = local.staging_app_url
      }
      env {
        name  = "RIVUS_GOOGLE_CLIENT_ID"
        value = var.google_client_id
      }
      env {
        name  = "WORKER_BACKEND"
        value = "gcp_batch"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "GCP_LOCATION"
        value = var.region
      }
      env {
        name  = "GCP_PREFLIGHT_WORKFLOW_ID"
        value = local.preflight_workflow_id
      }
      env {
        name  = "PREFLIGHT_CALLBACK_URL"
        value = local.staging_cloud_run_callback_url
      }
      env {
        name = "POSTGRES_DSN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.rivus["postgres-dsn"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name  = "GCP_PREFLIGHT_DATA_BUCKET"
        value = var.gcs_bucket_name
      }
      # Server does not mount /data; keep the scanner's local SQLite cache on
      # writable ephemeral storage. Durable job/engine state remains in Postgres
      # and the worker/result stores.
      env {
        name  = "PAPER_BET_DB"
        value = "/tmp/rivus-paper-trading/paper_bets.db"
      }
      env {
        name  = "S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      env {
        name  = "RIVUS_S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      env {
        name  = "GCP_WORKSPACES_BUCKET"
        value = var.workspaces_bucket_name
      }
      env {
        name  = "GCP_PREFLIGHT_JOB_IMAGE"
        value = "${local.artifact_registry_url}/rivus-batch:latest"
      }
      env {
        name  = "GCP_WORKFLOWS_SA_EMAIL"
        value = local.workflows_sa_email
      }
      env {
        name  = "GCP_EVALUATOR_SA"
        value = local.batch_sa_email
      }
      env {
        name  = "AWS_REGION"
        value = "us-east-1"
      }
      env {
        name  = "AWS_DEFAULT_REGION"
        value = "us-east-1"
      }
      env {
        name = "AWS_ACCESS_KEY_ID"
        value_source {
          secret_key_ref {
            secret  = "rivus-aws-access-key-id"
            version = "latest"
          }
        }
      }
      env {
        name = "AWS_SECRET_ACCESS_KEY"
        value_source {
          secret_key_ref {
            secret  = "rivus-aws-secret-access-key"
            version = "latest"
          }
        }
      }
      env {
        name = "RIVUS_INTERNAL_SERVICE_TOKEN"
        value_source {
          secret_key_ref {
            secret  = "rivus-internal-service-token"
            version = "latest"
          }
        }
      }
      env {
        name = "RIVUS_SERVER_SECRET"
        value_source {
          secret_key_ref {
            secret  = "rivus-server-secret"
            version = "latest"
          }
        }
      }
      env {
        name  = "AGENT_WORKER_URL"
        value = local.staging_agent_worker_url
      }
      env {
        name  = "COMPUTE_WORKER_URL"
        value = local.staging_compute_worker_url
      }

      ports {
        container_port = 8000
      }
    }

    # Datadog Agent sidecar: the on-instance APM trace agent (:8126) and
    # DogStatsD (:8125) that Cloud Run otherwise lacks. The app container
    # reaches it over localhost. Only present when explicitly enabled.
    dynamic "containers" {
      for_each = var.datadog_agent_sidecar_staging_enabled ? [1] : []
      content {
        name  = "datadog-agent"
        image = var.datadog_agent_image

        env {
          name = "DD_API_KEY"
          value_source {
            secret_key_ref {
              secret  = data.google_secret_manager_secret.datadog_api_key[0].secret_id
              version = "latest"
            }
          }
        }
        env {
          name  = "DD_SITE"
          value = var.datadog_site
        }
        env {
          name  = "DD_ENV"
          value = "staging"
        }
        env {
          name  = "DD_HOSTNAME"
          value = "rivus-server-staging"
        }
        env {
          name  = "RIVUS_DATADOG_SECRET_REFRESH_NONCE"
          value = var.datadog_staging_secret_refresh_nonce
        }
        env {
          name  = "DD_APM_ENABLED"
          value = "true"
        }
        # Bind the receivers to 0.0.0.0 so the app container reaches them
        # across the shared Cloud Run network namespace.
        env {
          name  = "DD_APM_NON_LOCAL_TRAFFIC"
          value = "true"
        }
        env {
          name  = "DD_DOGSTATSD_NON_LOCAL_TRAFFIC"
          value = "true"
        }

        resources {
          limits = {
            cpu    = "1"
            memory = "512Mi"
          }
        }

        # "Started" = APM receiver listening; gates the app's depends_on.
        startup_probe {
          tcp_socket {
            port = 8126
          }
          initial_delay_seconds = 5
          period_seconds        = 5
          failure_threshold     = 12
        }
      }
    }
  }

  depends_on = [
    google_secret_manager_secret_iam_member.cloudrun_rivus_secrets["postgres-dsn"],
  ]
}

resource "google_cloud_run_v2_service" "rivus_agent_worker_staging" {
  name     = "rivus-agent-worker-staging"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account                  = local.staging_agent_worker_sa_email
    session_affinity                 = true
    max_instance_request_concurrency = 4

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    timeout = "3600s"

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [local.staging_cloud_sql_instance_name]
      }
    }

    dynamic "volumes" {
      for_each = var.worktree_filestore_enabled ? [1] : []
      content {
        name = "worktrees"
        nfs {
          server = google_filestore_instance.worktrees[0].networks[0].ip_addresses[0]
          path   = "/worktrees"
        }
      }
    }

    dynamic "vpc_access" {
      for_each = var.worktree_filestore_enabled ? [1] : []
      content {
        egress = "PRIVATE_RANGES_ONLY"
        network_interfaces {
          network = var.worktree_filestore_network
        }
      }
    }

    containers {
      image = local.staging_agent_worker_image_uri

      dynamic "env" {
        for_each = local.staging_agent_worker_datadog_environment
        content {
          name  = env.value.name
          value = env.value.value
        }
      }

      dynamic "env" {
        for_each = var.datadog_enabled && var.datadog_agentless_enabled ? [1] : []
        content {
          name = "DD_API_KEY"
          value_source {
            secret_key_ref {
              secret  = data.google_secret_manager_secret.datadog_api_key[0].secret_id
              version = "latest"
            }
          }
        }
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "2Gi"
        }
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      dynamic "volume_mounts" {
        for_each = var.worktree_filestore_enabled ? [1] : []
        content {
          name       = "worktrees"
          mount_path = var.worktree_mount_path
        }
      }

      env {
        name  = "RIVUS_CLOUD_BACKEND"
        value = "gcp"
      }
      env {
        name  = "RIVUS_STORE_BACKEND"
        value = "postgres"
      }
      env {
        name  = "RIVUS_AGENT_RUNTIME_BACKEND"
        value = "google_adk"
      }
      # Explicit worktree root is required by rivus.user_worktree. The app
      # creates the directory on startup, so a fresh writable mount does not
      # need manual seeding.
      env {
        name  = "RIVUS_WORKTREE_ROOT"
        value = local.worktree_root_path
      }
      env {
        name  = "RIVUS_RELEASE_ID"
        value = local.staging_agent_worker_release_id
      }
      env {
        name  = "RIVUS_GIT_SHA"
        value = local.staging_agent_worker_git_sha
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
      env {
        name = "POSTGRES_DSN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.rivus["postgres-dsn"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "RIVUS_INTERNAL_SERVICE_TOKEN"
        value_source {
          secret_key_ref {
            secret  = "rivus-internal-service-token"
            version = "latest"
          }
        }
      }
      env {
        name = "RIVUS_SERVER_SECRET"
        value_source {
          secret_key_ref {
            secret  = "rivus-server-secret"
            version = "latest"
          }
        }
      }
      env {
        name  = "RIVUS_INTERNAL_API_URL"
        value = local.staging_server_url
      }
      env {
        name  = "COMPUTE_WORKER_URL"
        value = local.staging_compute_worker_url
      }
      env {
        name  = "RIVUS_AGENT_RUNNER_BACKEND"
        value = "local"
      }
      env {
        name  = "RIVUS_CAMPAIGN_DAG"
        value = "1"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "GCP_LOCATION"
        value = var.region
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "True"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.region
      }
      env {
        name  = "RIVUS_GOOGLE_ADK_MODEL"
        value = "gemini-2.5-pro"
      }
      env {
        name  = "GCP_WORKSPACES_BUCKET"
        value = var.workspaces_bucket_name
      }
      env {
        name  = "S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      env {
        name  = "RIVUS_S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      env {
        name  = "AWS_REGION"
        value = "us-east-1"
      }
      env {
        name  = "AWS_DEFAULT_REGION"
        value = "us-east-1"
      }
      env {
        name = "AWS_ACCESS_KEY_ID"
        value_source {
          secret_key_ref {
            secret  = "rivus-aws-access-key-id"
            version = "latest"
          }
        }
      }
      env {
        name = "AWS_SECRET_ACCESS_KEY"
        value_source {
          secret_key_ref {
            secret  = "rivus-aws-secret-access-key"
            version = "latest"
          }
        }
      }

      startup_probe {
        http_get {
          path = "/health"
          port = 8080
        }
        initial_delay_seconds = 10
        period_seconds        = 5
        failure_threshold     = 60
        timeout_seconds       = 3
      }

      liveness_probe {
        http_get {
          path = "/health"
          port = 8080
        }
        period_seconds    = 30
        failure_threshold = 20
        timeout_seconds   = 10
      }

      ports {
        container_port = 8080
      }
    }
  }

  depends_on = [
    google_secret_manager_secret_iam_member.agent_worker_postgres_dsn,
  ]
}

resource "google_cloud_run_v2_service" "rivus_compute_worker_staging" {
  name     = "rivus-compute-worker-staging"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.compute_worker.email

    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    timeout = "3600s"

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [local.staging_cloud_sql_instance_name]
      }
    }

    volumes {
      name = "market-data"
      gcs {
        bucket    = var.gcs_bucket_name
        read_only = false
      }
    }

    containers {
      image   = local.staging_compute_worker_image_uri
      command = ["python"]
      args    = ["-m", "rivus.compute_worker", "--backend", "local", "--port", "8080"]

      dynamic "env" {
        for_each = local.staging_agent_worker_datadog_environment
        content {
          name  = env.value.name
          value = env.value.value
        }
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "2Gi"
        }
        cpu_idle          = false
        startup_cpu_boost = true
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      volume_mounts {
        name       = "market-data"
        mount_path = "/data"
      }

      env {
        name  = "RIVUS_CLOUD_BACKEND"
        value = "gcp"
      }
      env {
        name  = "RIVUS_STORE_BACKEND"
        value = "postgres"
      }
      env {
        name  = "RIVUS_DYNAMO_TABLE"
        value = var.rivus_dynamo_table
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
        name  = "RIVUS_COMPUTE_WORKER_IMAGE"
        value = local.staging_compute_worker_image_uri
      }
      env {
        name  = "RIVUS_UI_IMAGE"
        value = local.staging_rivus_ui_image_uri
      }
      env {
        name = "POSTGRES_DSN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.rivus["postgres-dsn"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "RIVUS_INTERNAL_SERVICE_TOKEN"
        value_source {
          secret_key_ref {
            secret  = "rivus-internal-service-token"
            version = "latest"
          }
        }
      }
      env {
        name  = "GCP_PREFLIGHT_DATA_BUCKET"
        value = var.gcs_bucket_name
      }
      env {
        name  = "RIVUS_DATA_ROOT"
        value = "/data"
      }
      env {
        name  = "S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      env {
        name  = "RIVUS_S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      env {
        name  = "AWS_REGION"
        value = "us-east-1"
      }
      env {
        name  = "AWS_DEFAULT_REGION"
        value = "us-east-1"
      }
      env {
        name = "AWS_ACCESS_KEY_ID"
        value_source {
          secret_key_ref {
            secret  = "rivus-aws-access-key-id"
            version = "latest"
          }
        }
      }
      env {
        name = "AWS_SECRET_ACCESS_KEY"
        value_source {
          secret_key_ref {
            secret  = "rivus-aws-secret-access-key"
            version = "latest"
          }
        }
      }

      startup_probe {
        http_get {
          path = "/health"
          port = 8080
        }
        initial_delay_seconds = 10
        period_seconds        = 5
        failure_threshold     = 24
        timeout_seconds       = 3
      }

      liveness_probe {
        http_get {
          path = "/health"
          port = 8080
        }
        period_seconds    = 30
        failure_threshold = 20
        timeout_seconds   = 10
      }

      ports {
        container_port = 8080
      }
    }
  }

  depends_on = [
    google_project_iam_member.compute_worker_cloudsql_client,
    google_secret_manager_secret_iam_member.compute_worker_postgres_dsn,
    google_secret_manager_secret_iam_member.compute_worker_internal_service_token,
    google_secret_manager_secret_iam_member.compute_worker_aws_access_key_id,
    google_secret_manager_secret_iam_member.compute_worker_aws_secret_access_key,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "workflows_and_server_invoke_agent_worker_staging" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_agent_worker_staging.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${local.workflows_sa_email}"
}

resource "google_cloud_run_v2_service_iam_member" "workflows_and_server_invoke_compute_worker_staging" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_compute_worker_staging.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${local.workflows_sa_email}"
}

resource "google_cloud_run_v2_service_iam_member" "agent_worker_staging_invoke_compute_worker_staging" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_compute_worker_staging.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${local.staging_agent_worker_sa_email}"
}

resource "google_cloud_run_v2_service_iam_member" "agent_worker_staging_invokes_rivus_server_staging" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_server_staging.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${local.staging_agent_worker_sa_email}"
}

output "rivus_staging_server_url" {
  description = "Public URL of the staging Rivus Cloud Run server."
  value       = google_cloud_run_v2_service.rivus_server_staging.uri
}

output "rivus_staging_agent_worker_url" {
  description = "Public URL of the staging Rivus agent worker Cloud Run service."
  value       = google_cloud_run_v2_service.rivus_agent_worker_staging.uri
}

output "rivus_staging_compute_worker_url" {
  description = "Public URL of the staging Rivus compute worker Cloud Run service."
  value       = google_cloud_run_v2_service.rivus_compute_worker_staging.uri
}
