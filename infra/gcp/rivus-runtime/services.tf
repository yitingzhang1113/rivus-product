# Rivus Agent Worker — Cloud Run service.
#
# Hosts the agent worker (python -m rivus.agent_worker) that the campaign
# orchestration loop calls via POST /research/campaign to run one bounded
# Claude turn.  Cloud Workflows and the rivus server both invoke it; both use
# OIDC (Google-signed ID tokens) which Cloud Run IAM enforces at ingress.
#
# This file lives in the same terraform root as main.tf (infra/gcp/rivus-runtime/)
# so it shares the same tfstate and can reference locals / resources defined
# there (service accounts, artifact registry URL, Cloud SQL connection, etc.).

# ---------------------------------------------------------------------------
# Service account — agent worker
# ---------------------------------------------------------------------------

# A dedicated SA isolates the agent worker's IAM surface.  The rivus server
# (workflows SA) and the Cloud Workflows SA need invoker on this SA, not on
# each other's SAs.
resource "google_service_account" "agent_worker" {
  account_id   = "rivus-agent-worker-sa"
  display_name = "Rivus Agent Worker service account"
}

resource "google_service_account" "compute_worker" {
  account_id   = "rivus-compute-worker-sa"
  display_name = "Rivus Compute Worker service account"
}

# The agent worker calls back to the rivus server
# (RIVUS_INTERNAL_API_URL/api/...) using RIVUS_INTERNAL_SERVICE_TOKEN.  It also
# runs Google ADK campaigns against Vertex AI, so the worker must have Vertex
# user permissions plus Secret Manager access for the secrets below.

resource "google_project_iam_member" "agent_worker_vertex_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.agent_worker.email}"
}

resource "google_project_iam_member" "agent_worker_cloudsql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.agent_worker.email}"
}

resource "google_secret_manager_secret_iam_member" "agent_worker_datadog_api_key" {
  count     = var.datadog_enabled && var.datadog_agentless_enabled ? 1 : 0
  secret_id = data.google_secret_manager_secret.datadog_api_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_worker.email}"
}

# ---------------------------------------------------------------------------
# Secret Manager — RIVUS_INTERNAL_SERVICE_TOKEN
# ---------------------------------------------------------------------------
# A shared secret for service-to-service authentication between the rivus
# server and the agent worker (see rivus/server.py:_internal_worker_headers).
# The lead supplies the secret value via:
#   gcloud secrets versions add rivus-internal-service-token --data-file=-
# or via the GCP Console.

resource "google_secret_manager_secret" "internal_service_token" {
  secret_id = "rivus-internal-service-token"

  replication {
    auto {}
  }
}

# Grant the agent worker SA access to read the internal service token.
resource "google_secret_manager_secret_iam_member" "agent_worker_service_token" {
  secret_id = google_secret_manager_secret.internal_service_token.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_worker.email}"
}

# Grant the rivus server SA (workflows SA) access to the same secret so the
# server can authenticate its own callbacks and build _internal_worker_headers.
resource "google_secret_manager_secret_iam_member" "server_service_token" {
  secret_id = google_secret_manager_secret.internal_service_token.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.workflows.email}"
}

# Grant agent worker SA access to POSTGRES_DSN (it uses the store for chat
# persistence via make_store_backend on GCP / postgres path).
resource "google_secret_manager_secret_iam_member" "agent_worker_postgres_dsn" {
  secret_id = google_secret_manager_secret.rivus["postgres-dsn"].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_worker.email}"
}

# Durable JWT signing secret for internal auth helpers used by agent campaigns.
# This existing secret is intentionally plain, not rivus-prod-rivus, because
# the latter is a JSON secret group and Cloud Run env injection cannot select a
# single JSON field.
data "google_secret_manager_secret" "server_secret" {
  secret_id = "rivus-server-secret"
}

resource "google_secret_manager_secret_iam_member" "agent_worker_server_secret" {
  secret_id = data.google_secret_manager_secret.server_secret.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_worker.email}"
}

resource "google_secret_manager_secret_iam_member" "agent_worker_aws_access_key_id" {
  secret_id = data.google_secret_manager_secret.aws_access_key_id.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_worker.email}"
}

resource "google_secret_manager_secret_iam_member" "agent_worker_aws_secret_access_key" {
  secret_id = data.google_secret_manager_secret.aws_secret_access_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_worker.email}"
}

resource "google_project_iam_member" "compute_worker_cloudsql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.compute_worker.email}"
}

resource "google_storage_bucket_iam_member" "compute_worker_market_data_viewer" {
  bucket = google_storage_bucket.market_data.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.compute_worker.email}"
}

resource "google_secret_manager_secret_iam_member" "compute_worker_postgres_dsn" {
  secret_id = google_secret_manager_secret.rivus["postgres-dsn"].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.compute_worker.email}"
}

resource "google_secret_manager_secret_iam_member" "compute_worker_internal_service_token" {
  secret_id = google_secret_manager_secret.internal_service_token.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.compute_worker.email}"
}

resource "google_secret_manager_secret_iam_member" "compute_worker_aws_access_key_id" {
  secret_id = data.google_secret_manager_secret.aws_access_key_id.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.compute_worker.email}"
}

resource "google_secret_manager_secret_iam_member" "compute_worker_aws_secret_access_key" {
  secret_id = data.google_secret_manager_secret.aws_secret_access_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.compute_worker.email}"
}

# ---------------------------------------------------------------------------
# Cloud Run — Rivus Compute Worker
# ---------------------------------------------------------------------------
# Runs the HTTP compute worker used by backtests, ML, and alpha compute dispatch.
# The Batch image defaults to rivus.worker.runner because Cloud Batch overrides
# commands per job; Cloud Run must override it to the HTTP worker entrypoint.
#
# CPU is always allocated because the local worker backend launches jobs in
# background threads after dispatch requests return.

resource "google_cloud_run_v2_service" "rivus_compute_worker" {
  name     = "rivus-compute-worker"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.compute_worker.email

    scaling {
      min_instance_count = 1
      max_instance_count = 10
    }

    timeout = "3600s"

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.preflight.connection_name]
      }
    }

    volumes {
      name = "market-data"
      gcs {
        bucket    = google_storage_bucket.market_data.name
        read_only = false
      }
    }

    containers {
      image   = local.compute_worker_image_uri
      command = ["python"]
      args    = ["-m", "rivus.compute_worker", "--backend", "local", "--port", "8080"]

      resources {
        limits = {
          cpu    = "2"
          memory = "4Gi"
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
        name  = "RIVUS_RELEASE_ID"
        value = var.release_id
      }
      env {
        name  = "RIVUS_GIT_SHA"
        value = var.git_sha
      }
      env {
        name  = "RIVUS_BACKEND_IMAGE"
        value = var.rivus_image_uri
      }
      env {
        name  = "RIVUS_AGENT_WORKER_IMAGE"
        value = var.agent_worker_image_uri
      }
      env {
        name  = "RIVUS_COMPUTE_WORKER_IMAGE"
        value = local.compute_worker_image_uri
      }
      env {
        name  = "RIVUS_UI_IMAGE"
        value = var.rivus_ui_image_uri
      }
      env {
        name  = "RIVUS_DYNAMO_TABLE"
        value = var.rivus_dynamo_table
      }
      env {
        name  = "GCP_PREFLIGHT_DATA_BUCKET"
        value = google_storage_bucket.market_data.name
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
            secret  = google_secret_manager_secret.internal_service_token.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "AWS_ACCESS_KEY_ID"
        value_source {
          secret_key_ref {
            secret  = data.google_secret_manager_secret.aws_access_key_id.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "AWS_SECRET_ACCESS_KEY"
        value_source {
          secret_key_ref {
            secret  = data.google_secret_manager_secret.aws_secret_access_key.secret_id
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
    google_artifact_registry_repository.rivus,
    google_sql_database_instance.preflight,
    google_project_iam_member.compute_worker_cloudsql_client,
    google_secret_manager_secret_iam_member.compute_worker_postgres_dsn,
    google_secret_manager_secret_iam_member.compute_worker_internal_service_token,
    google_secret_manager_secret_iam_member.compute_worker_aws_access_key_id,
    google_secret_manager_secret_iam_member.compute_worker_aws_secret_access_key,
    google_storage_bucket_iam_member.compute_worker_market_data_viewer,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "workflows_and_server_invoke_compute_worker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_compute_worker.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.workflows.email}"
}

resource "google_cloud_run_v2_service_iam_member" "agent_worker_invoke_compute_worker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_compute_worker.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.agent_worker.email}"
}

# ---------------------------------------------------------------------------
# Cloud Run — Rivus Agent Worker
# ---------------------------------------------------------------------------
# Min instances: 0 (scale-to-zero).  Campaign cadence tolerates cold starts
# (~30–60 s for this image due to claude-code npm install; the campaign loop
# wait budget absorbs it).  Set min_instance_count = 1 here or via var if
# campaign cold-start latency proves unacceptable in the pilot.
#
# Request timeout: 3600 s (60 min, the Cloud Run maximum).  Bounded campaign
# turns take 5–20 min per loop; 60 min matches the Cloud Workflows step
# deadline and gives headroom for long-tail Claude sessions.
#
# CPU allocation: request-scoped (default) — the bounded-turn contract means
# the worker is active only during an HTTP request.  No background goroutines
# between turns, so always-allocated CPU is not needed (saves cost).
#
# Port: Cloud Run injects PORT=8080; the CMD reads ${PORT:-8080} so the uvicorn
# process binds to the right port regardless of local vs. Cloud Run.

resource "google_cloud_run_v2_service" "rivus_agent_worker" {
  name     = "rivus-agent-worker"
  location = var.region

  # Ingress is intentionally INGRESS_TRAFFIC_ALL (publicly routable), NOT
  # internal-only.  Ingress controls *network reachability*; Cloud Run IAM
  # controls *who may invoke*.  The agent worker enforces no application-layer
  # auth on its endpoints (see rivus/agent_worker/app.py), so Cloud Run IAM is
  # the ONLY authentication boundary: only the workflows SA holds run.invoker
  # (see the IAM binding below) and there is no allUsers binding.
  #
  # Why not INGRESS_TRAFFIC_INTERNAL_ONLY for defense-in-depth?  The blocker is
  # network egress, not IAM.  Two distinct callers reach this service:
  #   1. Cloud Workflows campaign/preflight executions — these CAN reach an
  #      internal-only Cloud Run service (in-project, over Google's internal
  #      network) and attach a Google-signed OIDC token, satisfying IAM.
  #   2. The rivus-server Cloud Run service — the server calls the agent worker
  #      directly on the request path, not only via Workflows: chat proxy
  #      (GET /sessions/{id}/alive + POST /sessions/{id}/messages in ws_chat),
  #      campaign dispatch (POST /research/campaign, /ml-research/campaign), and
  #      the terminate endpoints — see rivus/server.py (_proxy_agent_messages,
  #      _dispatch_campaign_to_agent, _dispatch_ml_campaign_to_agent,
  #      _terminate_*_campaign_on_agent).  AGENT_WORKER_URL is the public
  #      *.run.app hostname (resolves to a public IP).
  #
  # The rivus-server service has NO Direct VPC egress / VPC connector (see
  # google_cloud_run_v2_service.rivus_server in main.tf — no vpc_access /
  # network_interfaces block), and this terraform root provisions no VPC,
  # subnet, Cloud Router or Cloud NAT at all.  So server→agent-worker traffic
  # egresses over the public internet, which INGRESS_TRAFFIC_INTERNAL_ONLY
  # would BLOCK at the network layer — breaking live chat and campaign dispatch.
  #
  # The server mints a Google-signed OIDC ID token for AGENT_WORKER_URL before
  # calling this service, so server->agent-worker calls satisfy Cloud Run IAM.
  # Do not add an allUsers invoker binding as a workaround for 403s; fix the
  # server service account binding or RIVUS_CLOUD_BACKEND/GCP auth config.
  #
  # Hardening to internal-only would require giving the server Direct VPC
  # egress with vpc_egress = "all-traffic" (run.app is a public IP, so
  # private-ranges-only would not route it through the VPC) PLUS a Cloud NAT so
  # the server's other outbound calls (Anthropic API, AWS DynamoDB) keep
  # working — a large, high-blast-radius change to a freshly-green deployment.
  # Decision: keep ALL ingress; Cloud Run IAM remains the enforcement boundary.
  # Revisit if/when the server gains both OIDC-token auth and Direct VPC egress.
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.agent_worker.email

    # Budget-friendly horizontal scale for concurrent chat sessions.  Session
    # affinity is enabled and the server preserves the affinity cookie per
    # agent session, so in-memory worker sessions keep routing to the same
    # Cloud Run instance while unrelated sessions can spread out.
    session_affinity = true

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    # 60-minute request timeout (Cloud Run maximum).  Each campaign turn is a
    # bounded synchronous call; the workflow step waits for the HTTP 200 before
    # advancing.
    timeout = "3600s"

    # Cloud SQL socket: the agent worker uses make_store_backend (postgres path)
    # for chat persistence.  Without the socket mount the Postgres DSN
    # (/cloudsql/<instance-connection-name>) cannot connect.
    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.preflight.connection_name]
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
      image = var.agent_worker_image_uri

      dynamic "env" {
        for_each = local.datadog_environment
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

      # ----------------------------------------------------------------
      # Backend flags (GCP / Postgres)
      # ----------------------------------------------------------------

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
        value = var.release_id
      }
      env {
        name  = "RIVUS_GIT_SHA"
        value = var.git_sha
      }
      env {
        name  = "RIVUS_BACKEND_IMAGE"
        value = var.rivus_image_uri
      }
      env {
        name  = "RIVUS_AGENT_WORKER_IMAGE"
        value = var.agent_worker_image_uri
      }
      env {
        name  = "RIVUS_UI_IMAGE"
        value = var.rivus_ui_image_uri
      }

      # ----------------------------------------------------------------
      # Secrets from Secret Manager
      # ----------------------------------------------------------------

      # Postgres/Cloud SQL connection string for chat store.
      env {
        name = "POSTGRES_DSN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.rivus["postgres-dsn"].secret_id
            version = "latest"
          }
        }
      }

      # Shared service-to-service token: the agent worker sends this in
      # X-Rivus-Token: internal:<token> when calling back to the server.
      env {
        name = "RIVUS_INTERNAL_SERVICE_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.internal_service_token.secret_id
            version = "latest"
          }
        }
      }

      # Durable token-signing secret for auth helpers in the worker process.
      # Populate the Secret Manager secret before rolling the service:
      #   gcloud secrets versions add rivus-server-secret --data-file=-
      env {
        name = "RIVUS_SERVER_SECRET"
        value_source {
          secret_key_ref {
            secret  = data.google_secret_manager_secret.server_secret.secret_id
            version = "latest"
          }
        }
      }

      # ----------------------------------------------------------------
      # Service wiring
      # ----------------------------------------------------------------

      # The agent worker calls the rivus server for auth, compute dispatch,
      # campaign event persistence, and worldview metadata.
      # Stable project-number URL is used here (same derivation as
      # cloud_run_callback_url in main.tf) so this env var is correct on
      # the first apply without a post-deploy patch step.
      env {
        name  = "RIVUS_INTERNAL_API_URL"
        value = "https://rivus-server-${data.google_project.this.number}.${var.region}.run.app"
      }
      env {
        name  = "COMPUTE_WORKER_URL"
        value = local.compute_worker_url
      }

      # ----------------------------------------------------------------
      # Agent runner backend
      # ----------------------------------------------------------------

      # 'local' runs ClaudeSDKBackend in-process.  'docker' requires a
      # Docker daemon which is not available in Cloud Run.
      env {
        name  = "RIVUS_AGENT_RUNNER_BACKEND"
        value = "local"
      }

      # ----------------------------------------------------------------
      # GCP context (for GCS workspace prefixes and project-level APIs)
      # ----------------------------------------------------------------

      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "GCP_LOCATION"
        value = var.region
      }
      # Google ADK reads these names to select Vertex AI.  The local env files
      # already set them; Cloud Run must do the same or ADK falls back to
      # API-key mode and fails with "No API key was provided".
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
      # Workspace bucket for the kernel phase (ADR-029).  Set now so the
      # agent worker can discover it without a re-deploy when workspace
      # mounts are wired.
      env {
        name  = "GCP_WORKSPACES_BUCKET"
        value = google_storage_bucket.workspaces.name
      }
      # Artifact storage helpers are still S3-only. Keep this separate from
      # GCP_WORKSPACES_BUCKET, which is the GCS workspace bucket.
      env {
        name  = "S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      env {
        name  = "RIVUS_S3_BUCKET"
        value = var.rivus_s3_bucket
      }

      # ----------------------------------------------------------------
      # AWS compatibility for S3-backed legacy storage helpers.
      # ----------------------------------------------------------------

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
            secret  = data.google_secret_manager_secret.aws_access_key_id.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "AWS_SECRET_ACCESS_KEY"
        value_source {
          secret_key_ref {
            secret  = data.google_secret_manager_secret.aws_secret_access_key.secret_id
            version = "latest"
          }
        }
      }

      # ----------------------------------------------------------------
      # Health check
      # ----------------------------------------------------------------

      # Cloud Run startup probe: poll GET /health until 200 (max 120 s
      # startup budget covers the cold npm path).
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

      # Liveness probe: keep the failure budget wide so first-turn ADK/model
      # orchestration cannot starve /health long enough for Cloud Run to kill
      # an otherwise healthy long-running campaign worker.
      liveness_probe {
        http_get {
          path = "/health"
          port = 8080
        }
        period_seconds    = 30
        failure_threshold = 20
        timeout_seconds   = 10
      }

      # Cloud Run routes to PORT (default 8080); the CMD reads it.
      ports {
        container_port = 8080
      }
    }
  }

  depends_on = [
    google_artifact_registry_repository.rivus,
    google_sql_database_instance.preflight,
    google_project_iam_member.workflows_cloudsql_client,
    google_secret_manager_secret_iam_member.agent_worker_postgres_dsn,
    google_secret_manager_secret_iam_member.agent_worker_aws_access_key_id,
    google_secret_manager_secret_iam_member.agent_worker_aws_secret_access_key,
    google_secret_manager_secret_iam_member.agent_worker_server_secret,
    google_secret_manager_secret_iam_member.agent_worker_service_token,
    google_secret_manager_secret_iam_member.server_service_token,
    google_project_iam_member.agent_worker_cloudsql_client,
    google_project_iam_member.agent_worker_vertex_user,
    google_service_account.agent_worker,
  ]
}

# ---------------------------------------------------------------------------
# IAM — who can invoke the agent worker
# ---------------------------------------------------------------------------

# The workflows SA is the invoker for two callers:
#   1. Cloud Workflows — POSTs to /research/campaign for each campaign turn.
#   2. Rivus server — the server runs AS the workflows SA (see
#      rivus_server.template.service_account in main.tf), so one binding
#      covers both the workflow and the server's proxy calls
#      (_proxy_create_session, _proxy_agent_messages, ws_chat).
# If the server is ever moved to a dedicated SA, add a separate binding here.
resource "google_cloud_run_v2_service_iam_member" "workflows_and_server_invoke_agent_worker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_agent_worker.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.workflows.email}"
}

# ---------------------------------------------------------------------------
# Rivus server — AGENT_WORKER_URL env patch
# ---------------------------------------------------------------------------
# Inject the stable agent worker URL into the rivus server so it knows where
# to proxy sessions and campaign starts.
# Pattern: same stable project-number hostname derivation used for
# PREFLIGHT_CALLBACK_URL in main.tf, avoiding a circular dependency on the
# agent worker service's own .uri output.

locals {
  agent_worker_url                 = "https://rivus-agent-worker-${data.google_project.this.number}.${var.region}.run.app"
  compute_worker_url               = "https://rivus-compute-worker-${data.google_project.this.number}.${var.region}.run.app"
  staging_compute_worker_url       = "https://rivus-compute-worker-staging-${data.google_project.this.number}.${var.region}.run.app"
  compute_worker_image_uri         = var.compute_worker_image_uri
  staging_compute_worker_image_uri = trimspace(var.staging_compute_worker_image_uri) != "" ? var.staging_compute_worker_image_uri : local.compute_worker_image_uri
}

# AGENT_WORKER_URL is injected into the rivus server's container env in
# main.tf (see the env block referencing local.agent_worker_url).  Both
# files live in the same terraform module root so locals are shared.

output "agent_worker_url" {
  description = "Stable Cloud Run URL for the Rivus agent worker.  Set as AGENT_WORKER_URL on the rivus-server service (and as agent_worker_url in campaign Cloud Workflows executions)."
  value       = local.agent_worker_url
}

output "compute_worker_url" {
  description = "Stable Cloud Run URL for the Terraform-owned Rivus compute worker.  Set as COMPUTE_WORKER_URL on the rivus-server and rivus-agent-worker services."
  value       = local.compute_worker_url
}

output "staging_compute_worker_url" {
  description = "Stable Cloud Run URL for the Terraform-owned staging Rivus compute worker."
  value       = local.staging_compute_worker_url
}

output "agent_worker_sa_email" {
  description = "Service account email for the agent worker Cloud Run service."
  value       = google_service_account.agent_worker.email
}
