# Shared Rivus worker/server base-environment module.
#
# Owns only the ~24-entry common environment-variable base list and the
# rivus_internal_api_url derivation that used to be independently duplicated
# between staging's aws_batch_runtime module and prod's flat root — the exact
# hand-porting that silently dropped RIVUS_INTERNAL_API_URL from prod's agent
# worker and RIVUS_PYTHON_BIN from prod's compute/trading workers (ADR-072). It
# does NOT own per-service URL locals (AGENT_WORKER_URL/COMPUTE_WORKER_URL/
# TRADING_WORKER_URL), Datadog environment (real Fargate-sidecar vs. ECS-Express
# transport difference), server-only conditional vars (RIVUS_APP_URL/
# RIVUS_CORS_ORIGINS/RIVUS_MCP_PUBLIC_URL), or agent-only inline flags
# (RIVUS_AGENT_RUNNER_BACKEND/RIVUS_AGENT_WORKER_REQUIRE_INTERNAL_AUTH/
# RIVUS_WORKTREE_ROOT) — those stay in each caller because they depend on
# caller-local resources or differ by transport. It creates no AWS resources.

variable "aws_region" {
  description = "AWS region for the worker/server base environment."
  type        = string
}

variable "environment" {
  description = "Environment name injected as RIVUS_ENV/AWS_SECRETS_ENV (e.g. \"staging\", \"prod\")."
  type        = string
}

variable "rivus_image" {
  description = "Non-empty Rivus container image used for the RIVUS_BACKEND_IMAGE/RIVUS_AGENT_WORKER_IMAGE status fields."
  type        = string

  validation {
    condition     = trimspace(var.rivus_image) != ""
    error_message = "rivus_image must be non-empty."
  }
}

variable "git_sha" {
  description = "Git SHA injected into the base environment for smoke/version checks."
  type        = string
  default     = ""
}

variable "release_id" {
  description = "Non-sensitive release identifier injected into the base environment for smoke/version checks."
  type        = string
  default     = ""
}

variable "rivus_mcp_public_url" {
  description = "External mounted MCP URL (e.g. https://server.example/mcp), used to derive rivus_internal_api_url when agent_worker_internal_api_url is empty. Validation lives on each caller's own variable; this module only consumes the already-validated value."
  type        = string
  default     = ""
}

variable "agent_worker_internal_api_url" {
  description = "Explicit override for the derived rivus_internal_api_url output. Empty derives from rivus_mcp_public_url."
  type        = string
  default     = ""
}

variable "batch_job_definition_name" {
  description = "Batch job definition name for RIVUS_BATCH_JOB_DEFINITION (caller-computed identity string, not a resource reference)."
  type        = string
}

variable "batch_job_queue_name" {
  description = "Batch job queue name for RIVUS_BATCH_JOB_QUEUE (caller-computed identity string, not a resource reference)."
  type        = string
}

variable "batch_live_job_queue_name" {
  description = "Dedicated on-demand Batch job queue name for RIVUS_BATCH_LIVE_JOB_QUEUE, routing live-mode engine jobs off the shared queue (rivus/worker/batch_registry.py BatchRegistry._resolve_job_queue). Empty omits the env var entirely (rivus/worker/job_api.py then keeps every job, including live engines, on batch_job_queue_name — unchanged pre-live-queue behavior) rather than injecting an empty string."
  type        = string
  default     = ""
}

variable "batch_paper_job_queue_name" {
  description = "Dedicated Spot Batch job queue name for RIVUS_BATCH_PAPER_JOB_QUEUE, routing paper-mode engine jobs off the shared queue (rivus/worker/batch_registry.py BatchRegistry._resolve_job_queue via rivus/worker/job_queue_tier.py). Empty omits the env var entirely (every paper job then stays on batch_job_queue_name — unchanged pre-paper-queue behavior) rather than injecting an empty string."
  type        = string
  default     = ""
}

variable "batch_ingest_job_queue_name" {
  description = "Dedicated Spot Batch job queue name for RIVUS_BATCH_INGEST_JOB_QUEUE, routing field_ingestion jobs off the shared queue (rivus/worker/job_api.py -> rivus/worker/batch_registry.py BatchRegistry._resolve_job_queue via rivus/worker/job_queue_tier.py). Empty omits the env var entirely (every field_ingestion job then stays on batch_job_queue_name — unchanged pre-ingest-queue behavior) rather than injecting an empty string."
  type        = string
  default     = ""
}

variable "dynamo_scoped_role_arn" {
  description = "ARN of the scoped DynamoDB role for RIVUS_DYNAMO_SCOPED_ROLE_ARN."
  type        = string
}

variable "dynamo_table_name" {
  description = "Name of the Rivus store DynamoDB table for RIVUS_DYNAMO_TABLE."
  type        = string
}

variable "signals_table_name" {
  description = "Name of the Rivus signals DynamoDB table for RIVUS_SIGNALS_TABLE."
  type        = string
}

variable "s3_bucket_name" {
  description = "Name of the Rivus S3 bucket, feeding both RIVUS_S3_BUCKET and S3_BUCKET."
  type        = string
}
