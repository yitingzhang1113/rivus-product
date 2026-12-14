variable "aws_region" {
  description = "AWS region for the runtime resources."
  type        = string
}

variable "environment" {
  description = "Environment name used in resource names and tags."
  type        = string
}

variable "name_prefix" {
  description = "Application prefix used with environment in resource names."
  type        = string
}

variable "vpc_cidr" {
  description = "CIDR block for the runtime VPC."
  type        = string
}

variable "azs" {
  description = "Availability zones for runtime subnets."
  type        = list(string)
}

variable "rivus_image" {
  description = "Non-empty Rivus container image for Batch job definitions."
  type        = string

  validation {
    condition     = trimspace(var.rivus_image) != ""
    error_message = "rivus_image must be non-empty."
  }
}

variable "release_id" {
  description = "Non-sensitive release identifier injected into Batch job definitions for smoke/version checks."
  type        = string
  default     = ""
}

variable "git_sha" {
  description = "Git SHA injected into Batch job definitions for smoke/version checks."
  type        = string
  default     = ""
}

variable "batch_max_vcpus" {
  description = "Maximum vCPUs for the Batch EC2 Spot compute environment."
  type        = number
}

variable "local_backtest_executor_principal_user_ids" {
  description = "Exact developer IAM role or user ARN to existing 16-hex Rivus user ID binding for the optional local staging backtest executor. Empty disables the role."
  type        = map(string)
  default     = {}

  validation {
    condition = alltrue([
      for principal_arn, user_id in var.local_backtest_executor_principal_user_ids :
      can(regex("^arn:aws[a-zA-Z-]*:iam::[0-9]{12}:(?:role|user)/[A-Za-z0-9+=,.@_/-]+$", principal_arn)) && can(regex("^[0-9a-f]{16}$", user_id))
    ])
    error_message = "local_backtest_executor_principal_user_ids must map exact IAM role or user ARNs to existing 16-hex Rivus user IDs."
  }
}

variable "scoped_dynamodb_dev_trusted_principal_arns" {
  description = "Exact developer IAM user/role ARNs additionally trusted to assume batch_job_scoped_dynamodb directly (sts:AssumeRole + sts:TagSession, TagKeys=rivus_user only). Non-prod convenience only: lets a local Rivus process running under an admin developer identity use the same scoped second-hop the Batch job role uses. Empty adds no extra trust. NEVER set for the prod stack."
  type        = list(string)
  default     = []

  validation {
    condition = alltrue([
      for principal_arn in var.scoped_dynamodb_dev_trusted_principal_arns :
      can(regex("^arn:aws[a-zA-Z-]*:iam::[0-9]{12}:(?:role|user)/[A-Za-z0-9+=,.@_/-]+$", principal_arn))
    ])
    error_message = "scoped_dynamodb_dev_trusted_principal_arns must be exact IAM role or user ARNs."
  }
}

variable "batch_instance_types" {
  description = "EC2 instance types the Batch Spot compute environment may launch. Spans four families on purpose: every job spec must fit at least one of them against ECS *registered* capacity (a nominal 8 GiB m5.large registers 7707 MiB, a nominal 32 GiB m5.2xlarge registers 31358 MiB), and the more families a spec fits, the more Spot pools it can draw on when one is reclaimed. The 32 GiB size exists because the 16 GiB high-memory tier fits nothing smaller."
  type        = list(string)
  default     = ["m5.large", "m5.xlarge", "m5.2xlarge", "c5.xlarge"]
}

variable "service_secrets" {
  description = "Secret environment values for Batch jobs: map environment variable name to Secrets Manager ARN or ARN:json-key selector."
  type        = map(string)
  default     = {}
}

variable "datadog_enabled" {
  description = "Enable Datadog tracing and LLM Observability env vars on Batch job definitions."
  type        = bool
  default     = false
}

variable "datadog_site" {
  description = "Datadog site for trace and LLM Observability intake."
  type        = string
  default     = "us5.datadoghq.com"
}

variable "datadog_env" {
  description = "Datadog environment tag for Rivus traces, runtime metrics, and LLM Observability."
  type        = string
  default     = "staging.aws.global"

  validation {
    condition     = trimspace(var.datadog_env) != ""
    error_message = "datadog_env must be non-empty when Datadog is enabled."
  }
}

variable "datadog_agent_image" {
  description = "Datadog Agent image reserved for future sidecar use; kept for staging/prod variable parity."
  type        = string
  default     = "public.ecr.aws/datadog/agent:7"
}

variable "datadog_llmobs_ml_app" {
  description = "Datadog LLM Observability application name for Rivus agent flows."
  type        = string
  default     = "rivus-agent-system"
}

variable "datadog_agentless_enabled" {
  description = "Send Datadog LLM Observability directly from app containers using DD_API_KEY instead of a local Agent."
  type        = bool
  default     = true
}

variable "bedrock_invoke_regions" {
  description = "Regions permitted for Bedrock model invocation. Cross-region (us.) inference profiles route invocations to sibling US regions, so restricting to the deployment region alone 403s the routed call (staging verified 2026-07-05: us-east-1 profile routed to us-east-2)."
  type        = list(string)
  default     = ["us-east-1", "us-east-2", "us-west-2"]

  validation {
    condition     = length(var.bedrock_invoke_regions) > 0
    error_message = "bedrock_invoke_regions must list at least one region."
  }
}

variable "rivus_mcp_public_url" {
  description = "External mounted MCP URL used for hosted OAuth metadata, for example https://server.example/mcp. Required when express_server_enabled=true."
  type        = string
  default     = ""

  validation {
    condition     = trimspace(var.rivus_mcp_public_url) == "" || can(regex("^https://[^[:space:]]+/mcp/?$", trimspace(var.rivus_mcp_public_url)))
    error_message = "rivus_mcp_public_url must be an HTTPS URL ending in /mcp when set."
  }
}

variable "rivus_app_url" {
  description = "External Rivus UI URL used for browser-based MCP OAuth login. Required when express_server_enabled=true."
  type        = string
  default     = ""

  validation {
    condition     = trimspace(var.rivus_app_url) == "" || can(regex("^https://[^[:space:]]+/?$", trimspace(var.rivus_app_url)))
    error_message = "rivus_app_url must be an HTTPS URL when set."
  }
}

variable "rivus_cors_origins" {
  description = <<-EOT
    Comma-separated list of exact browser origins allowed to call the Rivus API
    with credentials (maps to RIVUS_CORS_ORIGINS on the server). Must NOT contain
    '*' — the server runs CORS with allow_credentials=true and rejects the
    wildcard at startup. When empty, the server falls back to trusting exactly
    rivus_app_url; if that is also empty the allow-list is empty (no cross-origin
    browser access).
  EOT
  type        = string
  default     = ""

  validation {
    condition     = !can(regex("\\*", var.rivus_cors_origins))
    error_message = "rivus_cors_origins must not contain '*' (CORS runs with allow_credentials=true)."
  }
}

variable "express_server_enabled" {
  description = "Create the public AWS ECS Express Rivus server."
  type        = bool
  default     = false
}

variable "express_server_service_name" {
  description = "Optional ECS Express service name for the Rivus server. Empty derives from resource_prefix."
  type        = string
  default     = ""
}

variable "express_server_cpu" {
  description = "CPU units for the ECS Express Rivus server."
  type        = number
  default     = 1024
}

variable "express_server_memory" {
  description = "Memory in MiB for the ECS Express Rivus server."
  type        = number
  default     = 2048
}

variable "express_server_min_tasks" {
  description = "Minimum ECS Express Rivus server task count."
  type        = number
  default     = 1
}

variable "express_server_max_tasks" {
  description = "Maximum ECS Express Rivus server task count."
  type        = number
  default     = 1
}

variable "express_server_scaling_metric" {
  description = "ECS Express autoscaling metric for the Rivus server."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.express_server_scaling_metric)
    error_message = "express_server_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "express_server_scaling_target_value" {
  description = "Target value for ECS Express Rivus server autoscaling."
  type        = number
  default     = 60
}

variable "tags" {
  description = "Extra tags applied to runtime resources."
  type        = map(string)
  default     = {}
}

variable "rivus_ui_image" {
  description = "Container image for the public ECS Express Rivus UI service (built from Dockerfile.rivus-ui)."
  type        = string
  default     = ""
}

variable "ui_server_enabled" {
  description = "Create the public AWS ECS Express Rivus UI service (serves the rivus-ui image)."
  type        = bool
  default     = false
}

variable "ui_server_service_name" {
  description = "Optional ECS Express service name for the Rivus UI. Defaults to <prefix>-ui."
  type        = string
  default     = ""
}

variable "ui_server_cpu" {
  description = "CPU units for the ECS Express Rivus UI service."
  type        = number
  default     = 512
}

variable "ui_server_memory" {
  description = "Memory in MiB for the ECS Express Rivus UI service."
  type        = number
  default     = 1024
}

variable "ui_server_min_tasks" {
  description = "Minimum ECS Express Rivus UI task count."
  type        = number
  default     = 1
}

variable "ui_server_max_tasks" {
  description = "Maximum ECS Express Rivus UI task count."
  type        = number
  default     = 2
}

variable "ui_server_scaling_metric" {
  description = "ECS Express autoscaling metric for the Rivus UI service."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.ui_server_scaling_metric)
    error_message = "ui_server_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "ui_server_scaling_target_value" {
  description = "Target value for ECS Express Rivus UI autoscaling."
  type        = number
  default     = 60
}

# ADR-060: always-on staging trading worker (ADR-018 fourth service), restored
# after ADR-055's teardown removed it as collateral. Module default stays false
# so prod/other roots are unaffected; the staging root overrides to true.
variable "trading_worker_enabled" {
  description = "Create the AWS Fargate trading-worker service behind an internal ALB and wire TRADING_WORKER_URL into the server for paper/live engine dispatch (ADR-018 fourth service, restored by ADR-060)."
  type        = bool
  default     = false
}

variable "trading_worker_cpu" {
  description = "CPU units for the AWS Fargate trading worker. Mirrors the prod trading-worker reference sizing (infra/aws/prod/ecs.tf, commented) and matches the compute worker's default."
  type        = number
  default     = 512
}

variable "trading_worker_memory" {
  description = "Memory in MiB for the AWS Fargate trading worker. Mirrors the prod trading-worker reference sizing (infra/aws/prod/ecs.tf, commented) and matches the compute worker's default."
  type        = number
  default     = 1024
}

variable "trading_worker_min_tasks" {
  description = "Desired/minimum AWS Fargate trading worker task count for staging. Fixed desired_count (no autoscaling) — ADR-027 lease/watchdog semantics tolerate N>1 workers safely if this is raised later."
  type        = number
  default     = 1
}

# ADR-061: always-on staging agent worker (ADR-018 second service), restored
# after ADR-055's teardown removed it as collateral. Module default stays
# false so prod/other roots are unaffected; the staging root overrides to true.
variable "agent_worker_enabled" {
  description = "Create the AWS ECS Express agent-worker service (runs python -m rivus.agent_worker from the shared rivus image) and wire AGENT_WORKER_URL into the server for alpha/ML research campaigns (ADR-018 second service, restored by ADR-061)."
  type        = bool
  default     = false
}

variable "agent_worker_service_name" {
  description = "Optional ECS Express service name for the Rivus agent worker. Defaults to <prefix>-agent-worker."
  type        = string
  default     = ""
}

variable "agent_worker_internal_api_url" {
  description = "Public Rivus server URL that the AWS agent worker calls for worldview, auth, and campaign persistence APIs. Required when agent_worker_enabled=true."
  type        = string
  default     = ""
}

variable "agent_worker_cpu" {
  description = "CPU units for the ECS Express agent worker."
  type        = number
  default     = 1024
}

variable "agent_worker_memory" {
  description = "Memory in MiB for the ECS Express agent worker."
  type        = number
  default     = 2048
}

variable "agent_worker_min_tasks" {
  description = "Minimum ECS Express agent-worker task count. Default 1 (single task avoids cross-task session affinity in staging)."
  type        = number
  default     = 1
}

variable "agent_worker_max_tasks" {
  description = "Maximum ECS Express agent-worker task count. Default 1; raise once externalized session state + gateway affinity are validated."
  type        = number
  default     = 1
}

variable "agent_worker_scaling_metric" {
  description = "ECS Express autoscaling metric for the agent worker."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.agent_worker_scaling_metric)
    error_message = "agent_worker_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "agent_worker_scaling_target_value" {
  description = "Target value for ECS Express agent-worker autoscaling."
  type        = number
  default     = 60
}

# ADR-061: always-on staging compute worker (ADR-018 third service), restored
# after ADR-055's teardown removed it as collateral. Module default stays
# false so prod/other roots are unaffected; the staging root overrides to true.
variable "compute_worker_enabled" {
  description = "Create the AWS Fargate compute-worker service behind an internal ALB and wire COMPUTE_WORKER_URL into the server for ML/backtest/compute dispatch (ADR-018 third service, restored by ADR-061)."
  type        = bool
  default     = false
}

variable "compute_worker_cpu" {
  description = "CPU units for the AWS Fargate compute worker."
  type        = number
  default     = 512
}

variable "compute_worker_memory" {
  description = "Memory in MiB for the AWS Fargate compute worker."
  type        = number
  default     = 1024
}

variable "compute_worker_min_tasks" {
  description = "Desired/minimum AWS Fargate compute worker task count for staging."
  type        = number
  default     = 1
}
