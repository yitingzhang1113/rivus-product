variable "aws_region" {
  description = "AWS region for staging resources."
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment name used in resource names and tags."
  type        = string
  default     = "staging"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,20}[a-z0-9]$", var.environment))
    error_message = "environment must be 3-22 lowercase letters, numbers, or hyphens, starting with a letter and ending with a letter or number."
  }
}

variable "name_prefix" {
  description = "Application prefix used with environment in resource names."
  type        = string
  default     = "rivus"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,20}[a-z0-9]$", var.name_prefix))
    error_message = "name_prefix must be 3-22 lowercase letters, numbers, or hyphens, starting with a letter and ending with a letter or number."
  }
}

variable "vpc_cidr" {
  description = "CIDR block for the isolated staging VPC."
  type        = string
  default     = "10.42.0.0/16"
}

variable "azs" {
  description = "Availability zones for staging subnets."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b"]

  validation {
    condition     = length(var.azs) >= 2
    error_message = "azs must include at least two availability zones for Fargate Batch."
  }
}

variable "rivus_server_image" {
  description = "Non-empty container image for staging Batch job definitions. Written by make aws-staging-server-build to infra/aws/staging/rivus_image.auto.tfvars."
  type        = string

  validation {
    condition     = trimspace(var.rivus_server_image) != ""
    error_message = "rivus_server_image must be non-empty. Run make aws-staging-server-build or create infra/aws/staging/rivus_image.auto.tfvars with a non-empty rivus_server_image."
  }
}

variable "rivus_mcp_public_url" {
  description = "External staging MCP URL used for hosted OAuth metadata, for example https://server.example/mcp. Required — staging runs an always-on Express MCP server (ADR-056)."
  type        = string
  default     = ""

  validation {
    condition     = can(regex("^https://[^[:space:]]+/mcp/?$", trimspace(var.rivus_mcp_public_url)))
    error_message = "rivus_mcp_public_url is required and must be an HTTPS URL ending in /mcp because staging's Express MCP server is always on (ADR-056)."
  }
}

variable "rivus_app_url" {
  description = "External staging Rivus UI URL used for browser-based MCP OAuth login. Required — staging runs an always-on Express MCP server (ADR-056)."
  type        = string
  default     = ""

  validation {
    condition     = can(regex("^https://[^[:space:]]+/?$", trimspace(var.rivus_app_url)))
    error_message = "rivus_app_url is required and must be an HTTPS URL because staging's Express MCP server always advertises a public UI for OAuth login (ADR-056)."
  }
}

variable "release_id" {
  description = "Non-sensitive release identifier injected into staging Batch job definitions."
  type        = string
  default     = ""
}

variable "git_sha" {
  description = "Git SHA injected into staging Batch job definitions."
  type        = string
  default     = ""
}

variable "batch_max_vcpus" {
  description = "Maximum vCPUs for the staging Batch Fargate Spot compute environment."
  type        = number
  default     = 16

  validation {
    condition     = var.batch_max_vcpus > 0 && var.batch_max_vcpus <= 256
    error_message = "batch_max_vcpus must be between 1 and 256."
  }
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
  description = "Developer IAM user/role ARNs additionally trusted to assume rivus-staging-batch-job-scoped-dynamodb directly, so a local Rivus process running under that admin identity can use the ADR-038 scoped second hop. Staging only — the prod stack never sets this."
  type        = list(string)
  # admin1 is the shared staging admin developer identity (AdministratorAccess).
  # It already has table-wide access, so direct scoped-role trust adds no new
  # data reach; it only unblocks the app's single-hop AssumeRole+TagSession path
  # that local staging backtest dispatch depends on.
  default = ["arn:aws:iam::297195401577:user/admin1"]

  validation {
    condition = alltrue([
      for principal_arn in var.scoped_dynamodb_dev_trusted_principal_arns :
      can(regex("^arn:aws[a-zA-Z-]*:iam::[0-9]{12}:(?:role|user)/[A-Za-z0-9+=,.@_/-]+$", principal_arn))
    ])
    error_message = "scoped_dynamodb_dev_trusted_principal_arns must be exact IAM role or user ARNs."
  }
}

variable "service_secrets" {
  description = "Secret environment values for Batch jobs: map environment variable name to Secrets Manager ARN or ARN:json-key selector."
  type        = map(string)
  default     = {}
}

variable "google_wif_project_number" {
  description = "GCP project number hosting the Workload Identity Pool used by AWS staging for Google ADC."
  type        = string
  default     = "325126638344"
}

variable "google_wif_pool_id" {
  description = "GCP Workload Identity Pool ID for AWS staging Google ADC."
  type        = string
  default     = "rivus-aws-staging"
}

variable "google_wif_provider_id" {
  description = "GCP Workload Identity Pool provider ID for AWS staging Google ADC."
  type        = string
  default     = "aws-staging"
}

variable "google_wif_service_account_email" {
  description = "GCP service account AWS staging should impersonate for Vertex-backed Google ADK calls."
  type        = string
  default     = "rivus-agent-worker-sa@rivus-498910.iam.gserviceaccount.com"
}

variable "datadog_enabled" {
  description = "Enable Datadog tracing and LLM Observability env vars on staging Batch job definitions."
  type        = bool
  default     = false
}

variable "datadog_site" {
  description = "Datadog site for trace and LLM Observability intake."
  type        = string
  default     = "us5.datadoghq.com"
}

variable "datadog_env" {
  description = "Datadog environment tag for AWS staging traces, runtime metrics, and LLM Observability."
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

variable "datadog_log_account_policy_name" {
  description = "CloudWatch Logs account-level subscription policy name that forwards AWS logs to Datadog."
  type        = string
  default     = "datadog-forward-all-logs"

  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+$", var.datadog_log_account_policy_name)) && !startswith(var.datadog_log_account_policy_name, "aws/")
    error_message = "datadog_log_account_policy_name must be a valid CloudWatch Logs account policy name and cannot start with aws/."
  }
}

variable "datadog_log_forwarder_lambda_arn" {
  description = "Datadog Forwarder Lambda ARN used by the account-level CloudWatch Logs subscription policy."
  type        = string
  default     = "arn:aws:lambda:us-east-1:297195401577:function:DatadogIntegration-ForwarderStack-1C67SC-Forwarder-xLQW0Tr1X3JY"

  validation {
    condition     = can(regex("^arn:aws[a-zA-Z-]*:lambda:[a-z0-9-]+:[0-9]{12}:function:[A-Za-z0-9-_]+$", var.datadog_log_forwarder_lambda_arn))
    error_message = "datadog_log_forwarder_lambda_arn must be a Lambda function ARN."
  }
}

variable "datadog_forwarder_log_group_name" {
  description = "Datadog Forwarder CloudWatch log group excluded from account-level forwarding to avoid recursive log forwarding."
  type        = string
  default     = "/aws/lambda/DatadogIntegration-ForwarderStack-1C67SC-Forwarder-xLQW0Tr1X3JY"

  validation {
    condition     = startswith(var.datadog_forwarder_log_group_name, "/aws/lambda/")
    error_message = "datadog_forwarder_log_group_name must be the Datadog Forwarder Lambda log group name."
  }
}

variable "staging_topology_profile" {
  description = "Staging service topology, declared once in infra/aws/staging/topology.tfvars and read by every apply path (ADR-145). \"full\" = ADR-056/058/060/061 topology (Express MCP server, UI, trading worker, agent worker, compute worker). \"scale_down\" = Express MCP server only; staging is not usable for product validation in this mode — see ADR-145 Decision 7."
  type        = string

  validation {
    condition     = contains(["full", "scale_down"], var.staging_topology_profile)
    error_message = "staging_topology_profile must be \"full\" or \"scale_down\"."
  }
}

variable "express_server_service_name" {
  description = "ECS Express staging server service name. The -v2 suffix forces one clean replacement of the wedged legacy service whose listener rule had two serving target groups."
  type        = string
  default     = "rivus-staging-server-v2"
}

variable "express_server_cpu" {
  description = "CPU units for the ECS Express staging Rivus server."
  type        = number
  default     = 1024
}

variable "express_server_memory" {
  description = "Memory in MiB for the ECS Express staging Rivus server."
  type        = number
  default     = 2048
}

variable "express_server_min_tasks" {
  description = "Minimum ECS Express staging Rivus server task count."
  type        = number
  default     = 1
}

variable "express_server_max_tasks" {
  description = "Maximum ECS Express staging Rivus server task count. Keep at 1 while hosted MCP OAuth state is process-local."
  type        = number
  default     = 1
}

variable "express_server_scaling_metric" {
  description = "ECS Express autoscaling metric for the staging Rivus server."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.express_server_scaling_metric)
    error_message = "express_server_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "express_server_scaling_target_value" {
  description = "Target value for ECS Express staging Rivus server autoscaling."
  type        = number
  default     = 60
}

variable "tags" {
  description = "Extra tags applied to staging resources."
  type        = map(string)
  default     = {}
}

variable "ui_server_service_name" {
  description = "ECS Express staging UI service name. The -v2 suffix forces one clean replacement of the wedged legacy service whose listener rule had two serving target groups."
  type        = string
  default     = "rivus-staging-ui-v2"
}

variable "rivus_ui_image" {
  description = "Container image for the staging ECS Express Rivus UI. Written by make aws-staging-ui-build to infra/aws/staging/rivus_ui_image.auto.tfvars. May be empty when ui_server_enabled=false."
  type        = string
  default     = ""
}

variable "ui_server_cpu" {
  description = "CPU units for the staging ECS Express Rivus UI service."
  type        = number
  default     = 512
}

variable "ui_server_memory" {
  description = "Memory in MiB for the staging ECS Express Rivus UI service."
  type        = number
  default     = 1024
}

variable "ui_server_min_tasks" {
  description = "Minimum ECS Express staging Rivus UI task count."
  type        = number
  default     = 1
}

variable "ui_server_max_tasks" {
  description = "Maximum ECS Express staging Rivus UI task count. Keep at 1 while ECS Express gateway rollouts must converge to a single serving target group."
  type        = number
  default     = 1
}

variable "ui_server_scaling_metric" {
  description = "ECS Express autoscaling metric for the staging Rivus UI service."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.ui_server_scaling_metric)
    error_message = "ui_server_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "ui_server_scaling_target_value" {
  description = "Target value for ECS Express staging Rivus UI autoscaling."
  type        = number
  default     = 60
}

variable "trading_worker_cpu" {
  description = "CPU units for the AWS Fargate trading worker."
  type        = number
  default     = 512
}

variable "trading_worker_memory" {
  description = "Memory in MiB for the AWS Fargate trading worker."
  type        = number
  default     = 1024
}

variable "trading_worker_min_tasks" {
  description = "Desired/minimum AWS Fargate trading worker task count for staging."
  type        = number
  default     = 1
}

variable "agent_worker_service_name" {
  description = "ECS Express staging agent-worker service name. The -v2 suffix forces one clean replacement of the wedged legacy service whose listener rule had two serving target groups."
  type        = string
  default     = "rivus-staging-agent-worker-v2"
}

variable "agent_worker_internal_api_url" {
  description = "Public Rivus server URL the agent worker calls for worldview, auth, and campaign persistence APIs. Empty derives from rivus_mcp_public_url."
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
  description = "Minimum ECS Express agent-worker task count for staging."
  type        = number
  default     = 1
}

variable "agent_worker_max_tasks" {
  description = "Maximum ECS Express agent-worker task count for staging."
  type        = number
  default     = 1
}

variable "agent_worker_scaling_metric" {
  description = "ECS Express autoscaling metric for the agent worker."
  type        = string
  default     = "AVERAGE_CPU"
}

variable "agent_worker_scaling_target_value" {
  description = "Target value for ECS Express agent-worker autoscaling."
  type        = number
  default     = 60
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
