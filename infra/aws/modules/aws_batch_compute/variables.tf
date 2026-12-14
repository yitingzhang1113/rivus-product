# Shared AWS Batch compute module.
#
# Owns only the Batch-specific compute plumbing that used to be duplicated
# between the staging runtime module (infra/aws/modules/aws_batch_runtime) and
# the prod root (infra/aws/prod): the EC2 Spot compute environment, the job
# queue, the per-spec job definitions, the EC2 batch-instance IAM role/profile,
# and the batch-jobs security group. It does NOT own a VPC, the job execution/
# job/scoped-DynamoDB roles, the log group, or the EFS ingress rule — those stay
# in each caller because they depend on caller-local resources (S3, DynamoDB,
# EFS, worker task roles, secrets). Those are threaded in as inputs instead.

variable "resource_name_prefix" {
  description = "Prefix for every resource name and Name tag in this module (staging passes its resource_prefix, prod passes its cluster_name)."
  type        = string
}

variable "vpc_id" {
  description = "VPC that the batch-jobs security group is created in."
  type        = string
}

variable "subnet_ids" {
  description = "Private subnets the EC2 Spot compute environment launches instances into."
  type        = list(string)
}

variable "aws_region" {
  description = "AWS region injected into the job definitions' awslogs log configuration."
  type        = string
}

variable "batch_max_vcpus" {
  description = "Maximum vCPUs for the Batch EC2 Spot compute environment."
  type        = number
}

variable "batch_instance_types" {
  description = "EC2 instance types the Batch Spot compute environment may launch."
  type        = list(string)
}

variable "job_queue_name" {
  description = "Exact name for the Batch job queue. Passed in (rather than derived from resource_name_prefix) because callers also embed this queue name in the job definitions' RIVUS_BATCH_JOB_QUEUE environment variable, which is composed in the caller and fed back into this module as runtime_environment; deriving it here instead would create a module self-reference cycle."
  type        = string
}

variable "job_execution_role_arn" {
  description = "ARN of the caller's Batch job-execution (ECS agent) role, set as executionRoleArn on every job definition."
  type        = string
}

variable "job_role_arn" {
  description = "ARN of the caller's Batch job (application) role, set as jobRoleArn on every job definition."
  type        = string
}

variable "efs_file_system_id" {
  description = "EFS file system id mounted at /data by the job definitions."
  type        = string
}

variable "efs_access_point_id" {
  description = "EFS access point id used for the IAM-authorized /data mount."
  type        = string
}

variable "log_group_name" {
  description = "CloudWatch log group name the job definitions write to (awslogs-group)."
  type        = string
}

variable "job_log_stream_prefix" {
  description = "Leader prepended to each job definition's awslogs-stream-prefix (which is otherwise the job-spec key). Staging uses \"\" (bare key); prod uses \"rivus-\"."
  type        = string
  default     = ""
}

variable "rivus_image" {
  description = "Rivus container image for the Batch job definitions."
  type        = string

  validation {
    condition     = trimspace(var.rivus_image) != ""
    error_message = "rivus_image must be non-empty."
  }
}

variable "batch_job_specs" {
  description = "Job definitions to create, keyed by name suffix, each carrying its authoritative vCPU/memory. Batch submissions may override command/environment only, never resources."
  type = map(object({
    vcpu   = string
    memory = string
  }))
}

variable "runtime_environment" {
  description = "Non-secret container environment (name/value pairs) injected into every job definition, in caller-defined order."
  type = list(object({
    name  = string
    value = string
  }))
}

variable "secrets_environment" {
  description = "Secrets Manager container secrets (name/value_from pairs) injected into every job definition. Empty omits the secrets block entirely."
  type = list(object({
    name       = string
    value_from = string
  }))
  default = []
}

variable "per_job_secrets_environment" {
  description = "Additional Secrets Manager container secrets injected only into selected job definitions, keyed by batch_job_specs key."
  type = map(list(object({
    name       = string
    value_from = string
  })))
  default = {}
}

variable "batch_security_group_description" {
  description = "Description for the batch-jobs security group. Kept exactly as each caller had it because changing an aws_security_group description forces replacement."
  type        = string
}

variable "tags" {
  description = "Extra tags merged onto every resource in this module (on top of provider default_tags)."
  type        = map(string)
  default     = {}
}

variable "name_tag_enabled" {
  description = "When true, add a per-resource Name tag of resource_name_prefix plus the resource suffix. Staging tags its Batch resources with Name; prod relies on provider default_tags and never set per-resource Name tags, so it passes false to keep those resources a no-op move."
  type        = bool
  default     = true
}

# --- Live-tier (on-demand, never-Spot) compute environment + queue ---------
#
# Optional second queue for live-mode trading engines only (RIVUS_BATCH_LIVE_JOB_QUEUE
# on the app side — see rivus/worker/job_api.py / rivus/worker/batch_registry.py). A
# live engine must never queue behind research/backtest submissions on the shared
# Spot queue above, and must never be reclaimed by a Spot interruption. Disabled by
# default so staging's existing module call is unaffected; prod turns it on.
#
# Job DEFINITIONS are not duplicated here — a live engine still dispatches through
# the same "engine" job definition this module already creates (aws_batch_job_definition.rivus["engine"]);
# only the job QUEUE (and therefore which compute environment picks it up) differs.
variable "live_queue_enabled" {
  description = "When true, create a dedicated on-demand (EC2, not SPOT) compute environment and job queue for live-tier trading engines, alongside the shared Spot queue above."
  type        = bool
  default     = false
}

variable "live_job_queue_name" {
  description = "Exact name for the live-tier Batch job queue. Required (and used) only when live_queue_enabled is true. Passed in for the same reason as job_queue_name: callers embed it in RIVUS_BATCH_LIVE_JOB_QUEUE, composed in the caller."
  type        = string
  default     = ""
}

variable "live_min_vcpus" {
  description = "Minimum vCPUs the live-tier on-demand compute environment keeps warm at all times. Non-zero keeps at least one instance running so a live engine launch never waits on EC2 provisioning — the cost of that warm capacity is a deliberate tradeoff for live-capital jobs, unlike the shared Spot CE's min_vcpus=0."
  type        = number
  default     = 2
}

variable "live_max_vcpus" {
  description = "Maximum vCPUs for the live-tier on-demand compute environment. Sized well above expected concurrent live-engine count (each engine job is 2 vCPU per var.batch_job_specs[\"engine\"]) so the queue practically never backs up, without provisioning research-scale capacity."
  type        = number
  default     = 16
}

variable "live_instance_types" {
  description = "EC2 instance types the live-tier on-demand compute environment may launch. Kept to one small, predictable family — live engines are lightweight (2 vCPU / 4 GiB per var.batch_job_specs[\"engine\"]) and do not need the research CE's larger sizes."
  type        = list(string)
  default     = ["m5.large"]
}

# --- Paper-tier (dedicated Spot) compute environment + queue ---------------
#
# Optional third queue for paper-mode trading engines only (RIVUS_BATCH_PAPER_JOB_QUEUE
# on the app side — see rivus/worker/job_api.py / rivus/worker/batch_registry.py /
# rivus/worker/job_queue_tier.py). A paper engine must never queue behind
# research/backtest submissions on the shared Spot queue above — observed directly
# 2026-08-05 (a running paper engine sharing rivus-compute-queue with concurrent
# backtest jobs). Unlike the live tier, paper does NOT get its own on-demand
# compute environment: no real capital is at risk in the reclaim window, and
# routing paper onto the live CE's warm on-demand buffer (live_min_vcpus) would
# let a paper engine occupy the exact standing capacity that buffer exists to
# guarantee a live engine never waits on. A dedicated Spot CE gives paper full
# isolation from research/backtest load (the actual observed problem) at zero
# standing cost (min_vcpus = 0), while accepting the same Spot-reclaim exposure
# the shared queue always had — survivable via the existing ADR-115 mode-agnostic
# auto-restart backoff, just not as clean as live's never-reclaimed guarantee.
# Disabled by default so staging's existing module call is unaffected; prod turns
# it on.
variable "paper_queue_enabled" {
  description = "When true, create a dedicated on-demand compute environment and job queue for paper-tier trading engines, alongside the shared Spot queue and (if enabled) the live on-demand queue."
  type        = bool
  default     = false
}

variable "paper_job_queue_name" {
  description = "Exact name for the paper-tier Batch job queue. Required (and used) only when paper_queue_enabled is true. Passed in for the same reason as job_queue_name/live_job_queue_name: callers embed it in RIVUS_BATCH_PAPER_JOB_QUEUE, composed in the caller."
  type        = string
  default     = ""
}

variable "paper_min_vcpus" {
  description = "Minimum vCPUs the paper-tier compute environment keeps warm. Zero (unlike the live tier's non-zero default) — paper engines tolerate a few minutes of cold-start on launch (no real capital at risk), so there is no standing-cost justification for keeping this CE warm the way live's is. This is what keeps the on-demand paper CE free while idle."
  type        = number
  default     = 0
}

variable "paper_max_vcpus" {
  description = "Maximum vCPUs for the paper-tier compute environment. Sized identically to the live tier (headroom for ~8 concurrent 2-vCPU engine jobs, var.batch_job_specs[\"engine\"]) — deliberately conservative given how few paper engines run concurrently today, not sized to current load. Since paper moved to on-demand this shares the 32-vCPU On-Demand Standard quota (L-1216C47A) with live_max_vcpus; 16 + 16 consumes it exactly, so raise that quota before raising either."
  type        = number
  default     = 16
}

variable "paper_instance_types" {
  description = "EC2 instance types the paper-tier compute environment may launch. Same small, predictable family as the live tier, which paper now also matches on purchasing model — paper engines are the same 2 vCPU / 4 GiB job spec."
  type        = list(string)
  default     = ["m5.large"]
}

# --- Ingest-tier (dedicated Spot) compute environment + queue --------------
#
# Optional fourth queue for field-ingestion jobs only (RIVUS_BATCH_INGEST_JOB_QUEUE
# on the app side — see rivus/worker/job_api.py / rivus/worker/batch_registry.py /
# rivus/worker/job_queue_tier.py). This tier is selected by WORKLOAD CLASS, not by
# capital mode: a field_ingestion job is network-bound and vendor-rate-limited, so
# sitting behind a multi-hour autoresearch/backtest job at the shared queue's head
# of line can starve ingestion indefinitely (ADR-151).
#
# The reason for a separate compute environment is NOT "we needed Spot" — the shared
# research CE above is already SPOT with min_vcpus = 0. It is (a) head-of-line
# isolation from long-running research jobs and (b) an instance family sized for the
# actual 1 vCPU / 2048 MB job spec instead of the research family's larger sizes.
# Disabled by default so staging's existing module call is unaffected; prod turns it on.
variable "ingest_queue_enabled" {
  description = "When true, create a dedicated Spot compute environment and job queue for field-ingestion jobs, alongside the shared Spot queue and (if enabled) the live/paper queues."
  type        = bool
  default     = false
}

variable "ingest_job_queue_name" {
  description = "Exact name for the ingest-tier Batch job queue. Required (and used) only when ingest_queue_enabled is true. Passed in for the same reason as job_queue_name/paper_job_queue_name: callers embed it in RIVUS_BATCH_INGEST_JOB_QUEUE, composed in the caller."
  type        = string
  default     = ""
}

variable "ingest_min_vcpus" {
  description = "Minimum vCPUs the ingest-tier compute environment keeps warm. Zero — ingestion is a scheduled/background workload that tolerates cold-start, so this CE scales to zero exactly like the shared and paper Spot CEs."
  type        = number
  default     = 0
}

variable "ingest_max_vcpus" {
  description = "Maximum vCPUs for the ingest-tier compute environment. Each field_ingestion job is 1 vCPU per var.batch_job_specs[\"field_ingestion\"], so 8 allows roughly eight concurrent ingestion jobs — deliberately small, since the binding constraint on ingestion throughput is upstream vendor rate limits, not compute."
  type        = number
  default     = 8
}

variable "ingest_instance_types" {
  description = "EC2 instance types the ingest-tier compute environment may launch. One small family only: the job spec is 1 vCPU / 2048 MB (var.batch_job_specs[\"field_ingestion\"]), so this CE deliberately does NOT inherit var.batch_instance_types' larger research family."
  type        = list(string)
  default     = ["m5.large"]
}
