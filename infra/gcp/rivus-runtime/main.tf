# Preflight GCP infrastructure.
#
# Provisions the full runtime for Preflight on GCP: Cloud SQL (Postgres), Cloud Run
# for the Rivus server, Artifact Registry, a GCS bucket for market data, and the
# two service accounts (Workflows + Batch) with their IAM bindings.
#
# Cloud Run environment variables are wired as placeholder values; populate them
# (DSN, callback URL, workflow id, etc.) once the dependent resources exist or
# via a later apply with real values.

# Project metadata — used to derive the stable, project-number-based Cloud Run
# hostname for the Preflight callback URL without a circular self-reference.
data "google_project" "this" {
  project_id = var.project_id
}

locals {
  workflows_sa_email = "rivus-workflows-sa@${var.project_id}.iam.gserviceaccount.com"
  batch_sa_email     = "rivus-batch-sa@${var.project_id}.iam.gserviceaccount.com"

  artifact_registry_hostname = "${var.region}-docker.pkg.dev"
  artifact_registry_url      = "${var.region}-docker.pkg.dev/${var.project_id}/rivus"

  preflight_workflow_id = var.preflight_workflow_id

  # Logical Rivus Secret Manager contract mirrors AWS:
  #   AWS: rivus/prod/smtp
  #   GCP: rivus-prod-smtp (Secret Manager IDs cannot contain slashes)
  rivus_secret_groups = toset([
    "anthropic",
    "robinhood",
    "coinbase",
    "okx",
    "polymarket",
    "kalshi",
    "telegram",
    "smtp",
    "rivus",
    "postgres-dsn",
  ])

  # Stable Cloud Run URL: https://{service}-{project_number}.{region}.run.app.
  # Deterministic (does not change across redeploys), so we can reference it in
  # the service's own PREFLIGHT_CALLBACK_URL env var without a circular dependency
  # on google_cloud_run_v2_service.rivus_server.uri.
  cloud_run_url          = "https://rivus-server-${data.google_project.this.number}.${var.region}.run.app"
  cloud_run_ui_url       = "https://rivus-ui-test-${data.google_project.this.number}.${var.region}.run.app"
  cloud_run_callback_url = "${local.cloud_run_url}/api/preflight/cloud-workflows/callback"
  mcp_public_url         = trimspace(var.mcp_public_url) != "" ? trimsuffix(trimspace(var.mcp_public_url), "/") : "${local.cloud_run_url}/mcp"
  app_url                = trimspace(var.app_url) != "" ? trimsuffix(trimspace(var.app_url), "/") : local.cloud_run_ui_url

  staging_rivus_image_uri        = trimspace(var.staging_rivus_image_uri) != "" ? var.staging_rivus_image_uri : var.rivus_image_uri
  staging_agent_worker_image_uri = trimspace(var.staging_agent_worker_image_uri) != "" ? var.staging_agent_worker_image_uri : var.agent_worker_image_uri
  staging_rivus_ui_image_uri     = trimspace(var.staging_rivus_ui_image_uri) != "" ? var.staging_rivus_ui_image_uri : var.rivus_ui_image_uri
  staging_release_id             = trimspace(var.staging_release_id) != "" ? var.staging_release_id : var.release_id
  staging_git_sha                = trimspace(var.staging_git_sha) != "" ? var.staging_git_sha : var.git_sha
  staging_agent_worker_release_id = (
    trimspace(var.staging_agent_worker_release_id) != "" ? var.staging_agent_worker_release_id : local.staging_release_id
  )
  staging_agent_worker_git_sha = (
    trimspace(var.staging_agent_worker_git_sha) != "" ? var.staging_agent_worker_git_sha : local.staging_git_sha
  )
  staging_mcp_public_url = trimsuffix(trimspace(var.staging_mcp_public_url), "/")
  staging_app_url        = trimsuffix(trimspace(var.staging_app_url), "/")

  datadog_environment = [
    { name = "RIVUS_DATADOG_ENABLED", value = var.datadog_enabled ? "1" : "0" },
    { name = "DD_TRACE_ENABLED", value = var.datadog_enabled ? "true" : "false" },
    { name = "DD_SITE", value = var.datadog_site },
    { name = "DD_ENV", value = var.datadog_env },
    { name = "DD_VERSION", value = var.release_id },
    { name = "DD_TAGS", value = "team:rivus,app:rivus" },
    { name = "DD_RUNTIME_METRICS_ENABLED", value = var.datadog_runtime_metrics_enabled ? "true" : "false" },
    { name = "DD_LOGS_INJECTION", value = "true" },
    { name = "DD_LLMOBS_ENABLED", value = var.datadog_enabled ? "1" : "0" },
    { name = "DD_LLMOBS_ML_APP", value = var.datadog_llmobs_ml_app },
    { name = "DD_LLMOBS_AGENTLESS_ENABLED", value = var.datadog_agentless_enabled ? "true" : "false" },
  ]

  # When the Agent sidecar runs, the app's ddtrace client must target the
  # on-instance Agent over localhost (Cloud Run sidecars share the network
  # namespace). Gated per environment so each keeps its agentless behaviour
  # until its own sidecar is enabled.
  datadog_agent_client_env_values = [
    { name = "DD_AGENT_HOST", value = "localhost" },
    { name = "DD_TRACE_AGENT_URL", value = "http://localhost:8126" },
    { name = "DD_DOGSTATSD_PORT", value = "8125" },
  ]
  datadog_agent_client_env_staging = var.datadog_agent_sidecar_staging_enabled ? local.datadog_agent_client_env_values : []
  datadog_agent_client_env_prod    = var.datadog_agent_sidecar_prod_enabled ? local.datadog_agent_client_env_values : []

  staging_server_datadog_environment = concat([
    for env in local.datadog_environment :
    env.name == "DD_ENV" ? { name       = env.name, value = "staging" } : (
      env.name == "DD_VERSION" ? { name = env.name, value = local.staging_release_id } : (
        # Runtime metrics need the DogStatsD sidecar; couple them so they can
        # never be on without a reachable Agent (the 'Connection refused' bug).
        env.name == "DD_RUNTIME_METRICS_ENABLED" ? { name = env.name, value = var.datadog_agent_sidecar_staging_enabled ? "true" : "false" } : env
      )
    )
  ], local.datadog_agent_client_env_staging)

  # Prod server env keeps DD_ENV/DD_VERSION from the base (prod) values and
  # couples runtime metrics to the prod sidecar flag — same invariant as staging.
  prod_server_datadog_environment = concat([
    for env in local.datadog_environment :
    env.name == "DD_RUNTIME_METRICS_ENABLED" ? { name = env.name, value = var.datadog_agent_sidecar_prod_enabled ? "true" : "false" } : env
  ], local.datadog_agent_client_env_prod)

  staging_agent_worker_datadog_environment = [
    for env in local.datadog_environment :
    env.name == "DD_ENV" ? { name       = env.name, value = "staging" } : (
      env.name == "DD_VERSION" ? { name = env.name, value = local.staging_agent_worker_release_id } : (
        # The staging agent worker is agentless today. Keep runtime metrics off
        # until it has its own reachable DogStatsD/Agent receiver.
        env.name == "DD_RUNTIME_METRICS_ENABLED" ? { name = env.name, value = "false" } : env
      )
    )
  ]
}

resource "google_secret_manager_secret" "rivus" {
  for_each  = local.rivus_secret_groups
  secret_id = "rivus-prod-${each.key}"

  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_iam_member" "cloudrun_rivus_secrets" {
  for_each  = google_secret_manager_secret.rivus
  secret_id = each.value.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.workflows.email}"
}

# Plain AWS credentials for Cloud Run services that still read AWS-owned
# DynamoDB/S3 data on GCP.  Do not put values in Terraform state; populate via:
#
#   gcloud secrets create rivus-aws-access-key-id --replication-policy=automatic
#   gcloud secrets versions add rivus-aws-access-key-id --data-file=-
#   gcloud secrets create rivus-aws-secret-access-key --replication-policy=automatic
#   gcloud secrets versions add rivus-aws-secret-access-key --data-file=-
data "google_secret_manager_secret" "aws_access_key_id" {
  secret_id = "rivus-aws-access-key-id"
}

data "google_secret_manager_secret" "aws_secret_access_key" {
  secret_id = "rivus-aws-secret-access-key"
}

data "google_secret_manager_secret" "datadog_api_key" {
  # Needed for agentless LLMObs (app container DD_API_KEY) OR for either Agent
  # sidecar (staging/prod), which authenticate to Datadog with the same key.
  count     = (var.datadog_enabled && var.datadog_agentless_enabled) || var.datadog_agent_sidecar_staging_enabled || var.datadog_agent_sidecar_prod_enabled ? 1 : 0
  secret_id = var.datadog_api_key_secret_id
}

resource "google_secret_manager_secret_iam_member" "server_datadog_api_key" {
  count     = (var.datadog_enabled && var.datadog_agentless_enabled) || var.datadog_agent_sidecar_staging_enabled || var.datadog_agent_sidecar_prod_enabled ? 1 : 0
  secret_id = data.google_secret_manager_secret.datadog_api_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.workflows.email}"
}

resource "google_secret_manager_secret_iam_member" "server_aws_access_key_id" {
  secret_id = data.google_secret_manager_secret.aws_access_key_id.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.workflows.email}"
}

resource "google_secret_manager_secret_iam_member" "server_aws_secret_access_key" {
  secret_id = data.google_secret_manager_secret.aws_secret_access_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.workflows.email}"
}

# ---------------------------------------------------------------------------
# Cloud SQL — Postgres 15
# ---------------------------------------------------------------------------

resource "google_sql_database_instance" "preflight" {
  name             = "rivus-evalos-db"
  database_version = "POSTGRES_15"
  region           = var.region

  deletion_protection = true

  lifecycle {
    prevent_destroy = true
  }

  settings {
    tier = var.db_tier

    backup_configuration {
      enabled = true
    }

    ip_configuration {
      ipv4_enabled = true
    }
  }
}

# ---------------------------------------------------------------------------
# Artifact Registry — Docker repo for the rivus-server image
# ---------------------------------------------------------------------------

resource "google_artifact_registry_repository" "rivus" {
  location      = var.region
  repository_id = "rivus"
  format        = "DOCKER"
  description   = "Rivus / EvalOS container images."
}

# Batch VMs pull the rivus-batch image AS the job's service account — without
# reader the pull dies with "Permission 'artifactregistry.repositories.
# downloadArtifacts' denied" at task STARTUP (hit live 2026-06-11).
resource "google_artifact_registry_repository_iam_member" "batch_image_reader" {
  location   = google_artifact_registry_repository.rivus.location
  repository = google_artifact_registry_repository.rivus.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.batch.email}"
}

# ---------------------------------------------------------------------------
# GCS bucket — market data
# ---------------------------------------------------------------------------

resource "google_storage_bucket" "market_data" {
  name     = var.gcs_bucket_name
  location = var.region

  uniform_bucket_level_access = true

  versioning {
    enabled = true
  }
}

# ---------------------------------------------------------------------------
# Service accounts
# ---------------------------------------------------------------------------

resource "google_service_account" "workflows" {
  account_id   = "rivus-workflows-sa"
  display_name = "Rivus Preflight Workflows service account"
}

resource "google_service_account" "batch" {
  account_id   = "rivus-batch-sa"
  display_name = "Rivus Preflight Batch service account"
}

resource "google_service_account_iam_member" "github_actions_self_token_creator" {
  count = trimspace(var.github_actions_service_account_email) != "" ? 1 : 0

  service_account_id = "projects/${var.project_id}/serviceAccounts/${trimspace(var.github_actions_service_account_email)}"
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${trimspace(var.github_actions_service_account_email)}"
}

# Workflows SA — project-level roles.
resource "google_project_iam_member" "workflows_batch_admin" {
  project = var.project_id
  role    = "roles/batch.jobsAdmin"
  member  = "serviceAccount:${google_service_account.workflows.email}"
}

resource "google_project_iam_member" "workflows_token_creator" {
  project = var.project_id
  role    = "roles/iam.serviceAccountTokenCreator"
  member  = "serviceAccount:${google_service_account.workflows.email}"
}

resource "google_project_iam_member" "workflows_cloudsql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.workflows.email}"
}

# The Rivus server (running as this SA) creates Cloud Workflows executions
# when dispatching Preflight runs (workflows.executions.create).
resource "google_project_iam_member" "workflows_invoker" {
  project = var.project_id
  role    = "roles/workflows.invoker"
  member  = "serviceAccount:${google_service_account.workflows.email}"
}

# The workflow creates Batch jobs that RUN AS the batch SA — the Workflows SA
# must be allowed to act as it (batch.jobs.create with a service account
# requires iam.serviceAccountUser on that SA; learned live 2026-06-11:
# "caller does not have permission to act as service account").
resource "google_service_account_iam_member" "workflows_actas_batch" {
  service_account_id = google_service_account.batch.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.workflows.email}"
}

# ---------------------------------------------------------------------------
# GCS bucket — per-user workspace prefixes (ADR-029 workspace kernel)
# ---------------------------------------------------------------------------

resource "google_storage_bucket" "workspaces" {
  name     = var.workspaces_bucket_name
  location = var.region

  uniform_bucket_level_access = true

  # Retention: workspace prefixes are reclaimed on lease expiry via the kernel's
  # reclaim_expired_workspaces() sweep.  Lifecycle deletes orphaned objects after
  # 30 days as a safety net against kernel-reclaim failures.
  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = 30
    }
  }
}

# Batch SA — objectAdmin on the workspaces bucket scoped to per-workspace prefixes.
#
# Scoping mechanism: IAM condition using resource.name prefix.  Each Batch job gets
# a service account whose IAM binding is conditioned on the job's own workspace
# prefix (gs://<workspaces-bucket>/<tenant>/<workspace_id>/).  The job cannot read
# or write any other tenant's prefix.
#
# Note: the binding below grants bucket-level objectAdmin to the shared batch SA
# (all jobs share one SA in the current single-tenant setup).  For strict per-job
# isolation, replace with per-job ephemeral SAs with prefix-scoped conditions.
# This is documented in ADR-029 as the next isolation upgrade step.
resource "google_storage_bucket_iam_member" "batch_workspace_admin" {
  bucket = google_storage_bucket.workspaces.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.batch.email}"
}

# The Cloud Run server runs as the WORKFLOWS service account (see
# google_cloud_run_v2_service.rivus_server.template.service_account below — it is
# google_service_account.workflows.email, not a distinct "server" SA). That SA
# also needs objectAdmin so the kernel can verify / initialise workspace prefixes
# during lease acquire (stat the prefix).
resource "google_storage_bucket_iam_member" "server_workspace_admin" {
  bucket = google_storage_bucket.workspaces.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.workflows.email}"
}

# Batch SA — bucket-scoped object viewer + project-level Cloud SQL client.
resource "google_storage_bucket_iam_member" "batch_object_viewer" {
  bucket = google_storage_bucket.market_data.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.batch.email}"
}

resource "google_project_iam_member" "batch_cloudsql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.batch.email}"
}

# The Batch VM agent reports job/task state AS the job's service account —
# without agentReporter the VM boots but never reports and the job fails with
# "no VM has agent reporting correctly within the time window" (hit live
# 2026-06-11). logWriter lets the agent + container ship logs to Cloud Logging.
resource "google_project_iam_member" "batch_agent_reporter" {
  project = var.project_id
  role    = "roles/batch.agentReporter"
  member  = "serviceAccount:${google_service_account.batch.email}"
}

resource "google_project_iam_member" "batch_log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.batch.email}"
}

# ---------------------------------------------------------------------------
# Cloud Run — Rivus server
# ---------------------------------------------------------------------------

resource "google_cloud_run_v2_service" "rivus_server" {
  name     = "rivus-server"
  location = var.region

  template {
    service_account = google_service_account.workflows.email

    scaling {
      min_instance_count = 1
    }

    # Cloud SQL socket mount so POSTGRES_DSN can use /cloudsql/<instance> path.
    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.preflight.connection_name]
      }
    }

    containers {
      # Named so Cloud Run can run the Datadog Agent sidecar alongside it.
      name  = "rivus-server"
      image = var.rivus_image_uri

      # Start only after the Agent's APM/DogStatsD ports are listening, so
      # early traces/metrics are not dropped during cold start.
      depends_on = var.datadog_agent_sidecar_prod_enabled ? ["datadog-agent"] : []

      dynamic "env" {
        for_each = local.prod_server_datadog_environment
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

      # Cloud SQL socket volume mount.
      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      # Single flag to switch AWS-coupled startup probes to GCP mode.
      # secrets_loader uses GCP Secret Manager; job_store skips DynamoDB GSI probe.
      env {
        name  = "RIVUS_CLOUD_BACKEND"
        value = "gcp"
      }
      # Route all flag-controlled stores (main store, billing, campaigns, user
      # registry) to Postgres. Mandatory on GCP — store_factory fails startup
      # loudly if RIVUS_CLOUD_BACKEND=gcp is paired with a non-postgres backend.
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
        name  = "RIVUS_MCP_PUBLIC_URL"
        value = local.mcp_public_url
      }
      env {
        name  = "RIVUS_APP_URL"
        value = local.app_url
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
      # PREFLIGHT_CALLBACK_URL = this service's own Cloud Workflows callback endpoint.
      # Derived from the stable project-number Cloud Run hostname (see locals),
      # so it is set correctly on the first apply — no manual post-deploy step.
      env {
        name  = "PREFLIGHT_CALLBACK_URL"
        value = local.cloud_run_callback_url
      }
      # POSTGRES_DSN injected from Secret Manager (Cloud SQL connection string).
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
        value = google_storage_bucket.market_data.name
      }
      # Server does not mount /data; keep the scanner's local SQLite cache on
      # writable ephemeral storage. Durable job/engine state remains in Postgres
      # and the worker/result stores.
      env {
        name  = "PAPER_BET_DB"
        value = "/tmp/rivus-paper-trading/paper_bets.db"
      }
      # Artifact storage helpers are still S3-only. Keep this separate from
      # GCP_PREFLIGHT_DATA_BUCKET; cached bars use the GCS market-data mount at
      # RIVUS_DATA_ROOT/bar when RIVUS_CLOUD_BACKEND=gcp.
      env {
        name  = "S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      env {
        name  = "RIVUS_S3_BUCKET"
        value = var.rivus_s3_bucket
      }
      # Workspace kernel bucket (ADR-029): enables per-user workspace GCS volumes.
      # When set, dispatch_eval acquires an exclusive-writer CAS lease and the
      # Batch job gains a /workspace FUSE volume scoped to the lease's prefix.
      env {
        name  = "GCP_WORKSPACES_BUCKET"
        value = google_storage_bucket.workspaces.name
      }
      env {
        name  = "GCP_PREFLIGHT_JOB_IMAGE"
        value = "${local.artifact_registry_url}/rivus-batch:latest"
      }
      env {
        name  = "GCP_WORKFLOWS_SA_EMAIL"
        value = google_service_account.workflows.email
      }
      # Batch jobs created by the preflight-run workflow run as this SA.
      env {
        name  = "GCP_EVALUATOR_SA"
        value = google_service_account.batch.email
      }
      # AWS Step Functions callbacks present X-Rivus-Connection-Key (injected by
      # the EventBridge Connection); the aws_connection verifier compares it to
      # this value. Same key is stored in AWS Secrets Manager
      # (rivus/preflight-callback-connection-key) — keep them in sync.
      env {
        name = "AWS_CONNECTION_CALLBACK_KEY"
        value_source {
          secret_key_ref {
            secret  = "aws-connection-callback-key"
            version = "latest"
          }
        }
      }
      env {
        name  = "AWS_REGION"
        value = "us-east-1"
      }
      # AWS_DEFAULT_REGION is the boto3 fallback for clients that don't pass region_name.
      env {
        name  = "AWS_DEFAULT_REGION"
        value = "us-east-1"
      }
      # rivus-signals remains DynamoDB-backed while the GCP app store runs on
      # Postgres. Alpha-pool endpoints need these at request time to read signals.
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

      # Agent worker URL: the stable project-number hostname for the agent
      # worker Cloud Run service (defined in services.tf).  Wired here so the
      # server's _get_agent_worker_url() returns the correct GCP endpoint.
      # local.agent_worker_url is declared in services.tf; Terraform merges
      # locals across files within the same module root.
      env {
        name  = "AGENT_WORKER_URL"
        value = local.agent_worker_url
      }
      # Compute worker URL: stable project-number hostname for the Cloud Run
      # compute-worker service. Alpha mining dispatches IC evals through this
      # endpoint.
      env {
        name  = "COMPUTE_WORKER_URL"
        value = local.compute_worker_url
      }

      # Rivus server listens on 8000; tell Cloud Run the real container port.
      ports {
        container_port = 8000
      }
    }

    # Datadog Agent sidecar: the on-instance APM trace agent (:8126) and
    # DogStatsD (:8125) that Cloud Run otherwise lacks. The app container
    # reaches it over localhost. Only present when explicitly enabled.
    dynamic "containers" {
      for_each = var.datadog_agent_sidecar_prod_enabled ? [1] : []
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
          value = var.datadog_env
        }
        env {
          name  = "DD_HOSTNAME"
          value = "rivus-server"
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
    google_artifact_registry_repository.rivus,
    google_sql_database_instance.preflight,
    google_project_iam_member.workflows_cloudsql_client,
    google_secret_manager_secret_iam_member.cloudrun_rivus_secrets,
    google_secret_manager_secret_iam_member.server_aws_access_key_id,
    google_secret_manager_secret_iam_member.server_aws_secret_access_key,
    # The agent_worker_url local is declared in services.tf; ensure the agent
    # worker SA exists before the server tries to reference it.
    google_service_account.agent_worker,
  ]
}

# ---------------------------------------------------------------------------
# Cloud Workflows — preflight-run workflow definition
# ---------------------------------------------------------------------------

resource "google_workflows_workflow" "preflight_run" {
  name            = local.preflight_workflow_id
  region          = var.region
  description     = "Preflight run orchestration: creates Cloud Batch jobs per step, polls real job state, posts OIDC callbacks to Rivus server."
  service_account = google_service_account.workflows.id

  # The workflow source YAML is generated from the IR spec in
  # rivus/preflight/workflow_spec.py via scripts/gcp_deploy_workflows.sh.
  # Commit the generated gcp_workflow_def.yaml and reference it here.
  source_contents = file("${path.module}/../../../rivus/preflight/gcp_workflow_def.yaml")

  depends_on = [
    google_project_iam_member.workflows_batch_admin,
    google_project_iam_member.workflows_invoker,
    google_project_iam_member.workflows_token_creator,
  ]
}

# ---------------------------------------------------------------------------
# Prod UI — Cloud Run service (mirrors ui.tf pattern for staging)
# ---------------------------------------------------------------------------

resource "google_service_account" "rivus_ui_prod" {
  account_id   = "rivus-ui-prod-sa"
  display_name = "Rivus prod UI service account"
}

resource "google_cloud_run_v2_service" "rivus_ui_prod" {
  name     = "rivus-ui-test"
  location = var.region

  template {
    service_account = "rivus-ui-test-sa@${var.project_id}.iam.gserviceaccount.com"

    containers {
      image = var.rivus_ui_image_uri

      env {
        name  = "BACKEND_ORIGIN"
        value = "https://rivus-server-${data.google_project.this.number}.${var.region}.run.app"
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
    google_cloud_run_v2_service.rivus_server,
    google_service_account.rivus_ui_prod,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "public_invoke_rivus_ui_prod" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.rivus_ui_prod.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

output "rivus_ui_prod_url" {
  description = "Public URL of the prod Rivus UI Cloud Run service."
  value       = google_cloud_run_v2_service.rivus_ui_prod.uri
}
