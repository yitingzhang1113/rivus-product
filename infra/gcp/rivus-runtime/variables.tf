variable "project_id" {
  description = "GCP project ID hosting the Preflight stack."
  type        = string
}

variable "region" {
  description = "GCP region for all regional resources (Cloud Run, Cloud SQL, Artifact Registry, GCS)."
  type        = string
  default     = "us-central1"
}

variable "rivus_image_uri" {
  description = "Cloud Run image URI from Artifact Registry (e.g. us-central1-docker.pkg.dev/<project>/rivus/rivus-server:latest)."
  type        = string
}

variable "rivus_ui_image_uri" {
  description = "Cloud Run image URI for the Rivus test UI (e.g. us-central1-docker.pkg.dev/<project>/rivus/rivus-ui:<release-id>). Built from Dockerfile.rivus-ui."
  type        = string
}

variable "release_id" {
  description = "Immutable release identifier shared by the backend, agent worker, and frontend test UI."
  type        = string
}

variable "git_sha" {
  description = "Git SHA used to build the release artifacts."
  type        = string
}

variable "google_client_id" {
  description = "Google OAuth web client ID used by Rivus Sign in with Google in prod and staging."
  type        = string

  validation {
    condition     = can(regex("^[0-9]+-[A-Za-z0-9_-]+\\.apps\\.googleusercontent\\.com$", trimspace(var.google_client_id)))
    error_message = "google_client_id must be a Google OAuth web client ID ending in .apps.googleusercontent.com."
  }
}

variable "github_actions_service_account_email" {
  description = "Optional deploy service account email used by GitHub Actions. When set, Terraform grants it token-creator on itself so staging smoke can mint audience-bound Cloud Run identity tokens."
  type        = string
  default     = ""

  validation {
    condition     = trimspace(var.github_actions_service_account_email) == "" || can(regex("^[A-Za-z0-9._-]+@${var.project_id}\\.iam\\.gserviceaccount\\.com$", trimspace(var.github_actions_service_account_email)))
    error_message = "github_actions_service_account_email must be empty or a service account email in project_id."
  }
}

variable "staging_rivus_image_uri" {
  description = "Optional Cloud Run image URI for the staging Rivus server. Empty falls back to rivus_image_uri."
  type        = string
  default     = ""
}

variable "staging_agent_worker_image_uri" {
  description = "Optional Cloud Run image URI for the staging agent worker. Empty falls back to agent_worker_image_uri."
  type        = string
  default     = ""
}

variable "compute_worker_image_uri" {
  description = "Cloud Run image URI for the production compute worker. Built from Dockerfile.batch."
  type        = string
}

variable "staging_compute_worker_image_uri" {
  description = "Optional Cloud Run image URI for the staging compute worker. Empty falls back to compute_worker_image_uri. Built from Dockerfile.batch."
  type        = string
  default     = ""
}

variable "staging_rivus_ui_image_uri" {
  description = "Optional Cloud Run image URI for the staging Rivus UI. Empty falls back to rivus_ui_image_uri."
  type        = string
  default     = ""
}

variable "staging_release_id" {
  description = "Optional release identifier for staging server/UI metadata. Empty falls back to release_id."
  type        = string
  default     = ""
}

variable "staging_git_sha" {
  description = "Optional Git SHA for staging server/UI metadata. Empty falls back to git_sha."
  type        = string
  default     = ""
}

variable "staging_agent_worker_release_id" {
  description = "Optional release identifier for staging agent-worker metadata. Empty falls back to staging_release_id, then release_id."
  type        = string
  default     = ""
}

variable "staging_agent_worker_git_sha" {
  description = "Optional Git SHA for staging agent-worker metadata. Empty falls back to staging_git_sha, then git_sha."
  type        = string
  default     = ""
}

variable "mcp_public_url" {
  description = "External mounted MCP URL used for hosted OAuth metadata. Empty uses the stable Cloud Run server URL plus /mcp."
  type        = string
  default     = ""

  validation {
    condition     = trimspace(var.mcp_public_url) == "" || can(regex("^https://[^[:space:]]+/mcp/?$", trimspace(var.mcp_public_url)))
    error_message = "mcp_public_url must be empty or an HTTPS URL ending in /mcp."
  }
}

variable "app_url" {
  description = "External Rivus UI URL used for browser-based MCP OAuth login. Empty uses the stable Cloud Run UI URL."
  type        = string
  default     = ""

  validation {
    condition     = trimspace(var.app_url) == "" || can(regex("^https://[^[:space:]]+/?$", trimspace(var.app_url)))
    error_message = "app_url must be empty or an HTTPS URL."
  }
}

variable "staging_mcp_public_url" {
  description = "External mounted staging MCP URL used for hosted OAuth metadata."
  type        = string
  default     = "https://rivus-server-staging-oriv235fwq-uc.a.run.app/mcp"

  validation {
    condition     = can(regex("^https://[^[:space:]]+/mcp/?$", trimspace(var.staging_mcp_public_url)))
    error_message = "staging_mcp_public_url must be an HTTPS URL ending in /mcp."
  }
}

variable "staging_app_url" {
  description = "External staging Rivus UI URL used for browser-based MCP OAuth login."
  type        = string
  default     = "https://rivus-ui-staging-oriv235fwq-uc.a.run.app"

  validation {
    condition     = can(regex("^https://[^[:space:]]+/?$", trimspace(var.staging_app_url)))
    error_message = "staging_app_url must be an HTTPS URL."
  }
}

variable "db_tier" {
  description = "Cloud SQL machine tier for the Preflight Postgres instance."
  type        = string
  default     = "db-g1-small"
}

variable "gcs_bucket_name" {
  description = "GCS bucket name for market data (must be globally unique)"
  type        = string
  default     = "rivus-market-data"
}

variable "preflight_workflow_id" {
  description = "Name of the Cloud Workflows workflow for Preflight"
  type        = string
  default     = "preflight-run"
}

variable "workspaces_bucket_name" {
  description = "GCS bucket name for per-user workspace prefixes (ADR-029). Must be globally unique."
  type        = string
  default     = "rivus-workspaces"
}

variable "staging_worktree_root" {
  description = "Mounted worktree root for the staging agent worker."
  type        = string
  default     = "/mnt/rivus-worktrees"

  # This value is interpolated into the worktree-bootstrap job's shell command
  # (worktree_storage.tf). Restrict it to a clean absolute path so it cannot
  # carry shell metacharacters (quotes, ;, $, spaces) into that command.
  validation {
    condition     = can(regex("^/[A-Za-z0-9/_.-]+$", var.staging_worktree_root))
    error_message = "staging_worktree_root must be a simple absolute path (alphanumerics, /, _, ., -)."
  }
}

variable "staging_worktree_nfs_server" {
  description = "Private NFS server IP that backs the staging agent worker worktree mount."
  type        = string
  default     = "10.77.8.226"
}

variable "staging_worktree_nfs_path" {
  description = "NFS export path that backs the staging agent worker worktree mount."
  type        = string
  default     = "/worktrees"
}

variable "agent_worker_image_uri" {
  description = "Cloud Run image URI for the agent worker (e.g. us-central1-docker.pkg.dev/<project>/rivus/rivus-agent-worker:latest).  Built from Dockerfile.agent-worker."
  type        = string
}

variable "worktree_filestore_enabled" {
  description = "Create and mount a Filestore NFS share for agent-worker user worktrees. Disabled by default to avoid creating billable always-on storage during ordinary staging applies."
  type        = bool
  default     = false
}

variable "worktree_filestore_tier" {
  description = "Filestore service tier used for the shared agent-worker worktree mount."
  type        = string
  default     = "BASIC_HDD"
}

variable "worktree_filestore_capacity_gb" {
  description = "Filestore capacity in GiB. BASIC_HDD requires at least 1024 GiB."
  type        = number
  default     = 1024
}

variable "worktree_filestore_location" {
  description = "Zone for the Filestore instance that backs shared agent-worker worktrees."
  type        = string
  default     = "us-central1-a"
}

variable "worktree_filestore_network" {
  description = "VPC network name used by the Filestore instance and Cloud Run Direct VPC egress."
  type        = string
  default     = "default"
}

variable "worktree_mount_path" {
  description = "Container mount path for durable agent-worker worktrees when Filestore is enabled."
  type        = string
  default     = "/mnt/rivus-worktrees"

  # This value is interpolated into the worktree-bootstrap job's shell command
  # (worktree_storage.tf). Restrict it to a clean absolute path so it cannot
  # carry shell metacharacters (quotes, ;, $, spaces) into that command.
  validation {
    condition     = can(regex("^/[A-Za-z0-9/_.-]+$", var.worktree_mount_path))
    error_message = "worktree_mount_path must be a simple absolute path (alphanumerics, /, _, ., -)."
  }
}

variable "worktree_bootstrap_nonce" {
  description = "Bump this value to force the rivus-worktree-bootstrap Cloud Run job to re-run on the next apply (chowns the Filestore share root to uid 1000). A Filestore recreate re-runs it automatically via the share-identity-keyed execution token; this nonce is only for on-demand re-runs."
  type        = string
  default     = "1"
}

variable "rivus_s3_bucket" {
  description = "AWS S3 artifact bucket used by S3-only shared Rivus storage helpers while the GCP stack still reads DynamoDB/S3-backed stores."
  type        = string
}

variable "rivus_dynamo_table" {
  description = "AWS DynamoDB table used by legacy Rivus stores that are still read from GCP compute-worker paths."
  type        = string
  default     = "rivus-store"
}

variable "datadog_enabled" {
  description = "Enable Datadog tracing and LLM Observability env vars on Cloud Run services."
  type        = bool
  default     = false
}

variable "datadog_site" {
  description = "Datadog site for trace and LLM Observability intake."
  type        = string
  default     = "us5.datadoghq.com"
}

variable "datadog_env" {
  description = "Datadog environment tag for Cloud Run services."
  type        = string
  default     = "prod"
}

variable "datadog_llmobs_ml_app" {
  description = "Datadog LLM Observability application name for Rivus agent flows."
  type        = string
  default     = "rivus-agent-system"
}

variable "datadog_runtime_metrics_enabled" {
  description = "Enable ddtrace runtime metrics (DogStatsD UDP to a Datadog Agent). Keep false on Cloud Run, which has no reachable Agent/DogStatsD endpoint — otherwise ddtrace logs continuous 'Connection refused'. Turn on only when an Agent sidecar/collector path exists. On the staging and prod rivus-server this is forced on/off by datadog_agent_sidecar_staging_enabled / datadog_agent_sidecar_prod_enabled respectively."
  type        = bool
  default     = false
}

variable "datadog_agent_sidecar_staging_enabled" {
  description = "Run the Datadog Agent as a sidecar container on rivus-server-staging. Provides the on-instance APM trace agent (:8126) and DogStatsD (:8125) that Cloud Run otherwise lacks, so both APM traces AND runtime metrics actually reach Datadog. When true: the app container is pointed at the localhost Agent and runtime metrics are forced on. Requires datadog_enabled=true and a readable DD_API_KEY secret."
  type        = bool
  default     = false
}

variable "datadog_agent_sidecar_prod_enabled" {
  description = "Run the Datadog Agent as a sidecar container on the prod rivus-server. Same mechanism as the staging flag (on-instance APM + DogStatsD over localhost, runtime metrics forced on), scoped to prod so it can be enabled independently after staging validation. Note: GCP infrastructure metrics (CPU/memory/request latency) come from the GCP↔Datadog cloud integration and do not need this; this flag adds app-level APM traces and runtime metrics. Requires datadog_enabled=true and a readable DD_API_KEY secret."
  type        = bool
  default     = false
}

variable "datadog_agent_image" {
  description = "Container image for the Datadog Agent sidecar. Pinned major version; the public gcr.io mirror avoids Docker Hub rate limits from Cloud Run."
  type        = string
  default     = "gcr.io/datadoghq/agent:7"
}

variable "datadog_agentless_enabled" {
  description = "Send Datadog LLM Observability directly from app containers using DD_API_KEY instead of a local Agent."
  type        = bool
  default     = true
}

variable "datadog_api_key_secret_id" {
  description = "Google Secret Manager secret id containing DD_API_KEY. Required when datadog_enabled=true and datadog_agentless_enabled=true."
  type        = string
  default     = "datadog-api-key"
}

variable "datadog_staging_secret_refresh_nonce" {
  description = "Operator-bumped value that forces rivus-server-staging to create a new Cloud Run revision after rotating the Datadog API key secret."
  type        = string
  default     = ""
}

variable "aws_staging_account_id" {
  description = "AWS account ID allowed to federate into the GCP staging agent-worker service account."
  type        = string
  default     = "297195401577"
}

variable "aws_staging_wif_pool_id" {
  description = "Workload Identity Pool ID for AWS staging workloads that need Google ADC."
  type        = string
  default     = "rivus-aws-staging"
}

variable "aws_staging_wif_provider_id" {
  description = "Workload Identity Pool provider ID for AWS staging workloads."
  type        = string
  default     = "aws-staging"
}

variable "aws_staging_wif_role_names" {
  description = "AWS IAM role names allowed to impersonate the GCP agent-worker service account through Workload Identity Federation."
  type        = set(string)
  default     = ["rivus-staging-mounted-agent-task"]
}
