variable "aws_region" {
  description = "AWS region. us-east-1 has the lowest prices for most services."
  type        = string
  default     = "us-east-1"
}

variable "bedrock_invoke_regions" {
  description = "Regions permitted for Bedrock model invocation. Cross-region (us.) inference profiles route invocations to sibling US regions, so restricting to the deployment region alone 403s the routed call (staging verified 2026-07-05; fixed there via infra/aws/modules/aws_batch_runtime)."
  type        = list(string)
  default     = ["us-east-1", "us-east-2", "us-west-2"]

  validation {
    condition     = length(var.bedrock_invoke_regions) > 0
    error_message = "bedrock_invoke_regions must list at least one region."
  }
}

variable "cluster_name" {
  description = "Resource name prefix (was EKS cluster name)."
  type        = string
  default     = "rivus"
}

# Cloudflare — provider credential only
# ---------------------------------------------------------------------------
# Cloudflare routing (DNS, Load Balancer, Pages, Access) is owned by the
# standalone infra/cloudflare/ root. Only the provider credential is still
# wired into this root, by providers.tf.

variable "cloudflare_api_token" {
  description = "Cloudflare API token for this root's Cloudflare provider block (providers.tf). Store the value in terraform.tfvars (gitignored)."
  type        = string
  sensitive   = true
  default     = ""
}

variable "vpc_cidr" {
  type    = string
  default = "10.0.0.0/16"
}

variable "azs" {
  description = "Availability zones. Three AZs for HA."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}

variable "rivus_server_image" {
  description = "Container image for Batch job definitions."
  type        = string
  default     = ""
}

variable "release_id" {
  description = "Non-sensitive release identifier injected into prod Batch job definitions for smoke/version checks."
  type        = string
  default     = ""
}

variable "git_sha" {
  description = "Git SHA injected into prod Batch job definitions for smoke/version checks."
  type        = string
  default     = ""
}

variable "agent_worker_internal_api_url" {
  description = "Public Rivus server URL that the prod agent worker calls for worldview, auth, ML training readiness, and campaign persistence APIs. Empty derives from rivus_mcp_public_url."
  type        = string
  default     = ""
}

variable "batch_max_vcpus" {
  # 640 -> 448 -> 495 (2026-08-19). 640 was NOT inert: the account quota "All
  # Standard Spot Instance Requests" (us-east-1) had been raised to 500, so Batch
  # scaled this CE past it and EC2 rejected the launches with "Max spot instance
  # count exceeded". 500 is the ceiling AWS will grant us today.
  #
  # 495 deliberately does NOT hold capacity back for the paper/ingest/staging
  # Spot CEs. maxvCpus is a ceiling, not a reservation — capping this CE lower
  # would not have handed those CEs guaranteed capacity anyway, because the
  # binding constraint is the shared 500-vCPU regional quota, which Batch cannot
  # see or arbitrate. Those CEs keep their own ceilings and take capacity
  # whenever it is free.
  #
  # Note the CE can land slightly above this: with SPOT_PRICE_CAPACITY_OPTIMIZED,
  # Batch may exceed maxvCpus by up to a single instance (an m5.2xlarge, 8 vCPU).
  # That overshoot is absorbed by the account quota rejecting the launch and
  # Batch retrying; jobs stay RUNNABLE rather than failing.
  #
  # Raise past 500 only together with the service quota, never ahead of it.
  description = "Maximum vCPUs for the Batch EC2 Spot compute environment."
  type        = number
  default     = 495

  validation {
    # 500 = current us-east-1 "All Standard Spot Instance Requests" quota
    # (L-34B43A08). Setting this above the quota is what produced the
    # 2026-08-19 outage; the guard exists so it cannot happen silently again.
    condition     = var.batch_max_vcpus > 0 && var.batch_max_vcpus <= 500
    error_message = "batch_max_vcpus must be 1-500; raising it past the account Spot vCPU quota (L-34B43A08) makes Batch launches fail with 'Max spot instance count exceeded'."
  }
}

variable "batch_instance_types" {
  description = "EC2 instance types the Batch Spot compute environment may launch. Spans four families on purpose: every job spec must fit at least one of them against ECS *registered* capacity (a nominal 8 GiB m5.large registers 7707 MiB, a nominal 32 GiB m5.2xlarge registers 31358 MiB), and the more families a spec fits, the more Spot pools it can draw on when one is reclaimed. The 32 GiB size exists because the 16 GiB high-memory tier fits nothing smaller."
  type        = list(string)
  default     = ["m5.large", "m5.xlarge", "m5.2xlarge", "c5.xlarge"]
}

variable "ecs_secret_environment" {
  description = "Optional ECS container secrets: map environment variable name to Secrets Manager ARN or ARN:json-key selector."
  type        = map(string)
  default     = {}
}

variable "datadog_enabled" {
  description = "Enable Datadog tracing and LLM Observability env vars on ECS Rivus services."
  type        = bool
  default     = false
}

variable "datadog_site" {
  description = "Datadog site for trace and LLM Observability intake."
  type        = string
  default     = "us5.datadoghq.com"
}

variable "datadog_env" {
  description = "Datadog environment tag for ECS Rivus services."
  type        = string
  default     = "prod"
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

variable "ecs_express_agent_worker_enabled" {
  description = "Create the AWS agent worker as an ECS Express Mode service. Off by default to avoid always-on Fargate/ALB cost."
  type        = bool
  default     = false
}

variable "ecs_express_agent_worker_service_name" {
  description = "ECS Express Mode service name for the Rivus agent worker."
  type        = string
  default     = "rivus-agent-worker"
}

variable "ecs_express_agent_worker_cpu" {
  description = "CPU units for the ECS Express Mode agent worker task."
  type        = number
  default     = 1024
}

variable "ecs_express_agent_worker_memory" {
  description = "Memory in MiB for the ECS Express Mode agent worker task."
  type        = number
  default     = 2048
}

variable "ecs_express_agent_worker_min_tasks" {
  description = "Minimum ECS Express Mode agent worker task count."
  type        = number
  default     = 1
}

variable "ecs_express_agent_worker_max_tasks" {
  description = "Maximum ECS Express Mode agent worker task count."
  type        = number
  default     = 4
}

variable "ecs_express_agent_worker_scaling_metric" {
  description = "ECS Express Mode autoscaling metric for the agent worker."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.ecs_express_agent_worker_scaling_metric)
    error_message = "ecs_express_agent_worker_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "ecs_express_agent_worker_scaling_target_value" {
  description = "Target value for ECS Express Mode agent worker autoscaling."
  type        = number
  default     = 60
}

variable "express_server_enabled" {
  description = "Create the user-facing Rivus server/MCP as an ECS Express Mode service. Off by default to avoid always-on Fargate cost."
  type        = bool
  default     = false
}

variable "express_server_service_name" {
  description = "ECS Express Mode service name for the Rivus server. Empty uses the <cluster_name>-server default."
  type        = string
  default     = ""
}

variable "express_server_cpu" {
  description = "CPU units for the ECS Express Mode Rivus server task."
  type        = number
  default     = 1024
}

variable "express_server_memory" {
  description = "Memory in MiB for the ECS Express Mode Rivus server task."
  type        = number
  default     = 2048
}

variable "express_server_min_tasks" {
  description = "Minimum ECS Express Mode Rivus server task count. Must be 1 when rivus_mcp_public_url is set (MCP OAuth state is process-local)."
  type        = number
  default     = 1
}

variable "express_server_max_tasks" {
  description = "Maximum ECS Express Mode Rivus server task count. Must be 1 when rivus_mcp_public_url is set (MCP OAuth state is process-local)."
  type        = number
  default     = 1
}

variable "express_server_scaling_metric" {
  description = "ECS Express Mode autoscaling metric for the Rivus server."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.express_server_scaling_metric)
    error_message = "express_server_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "express_server_scaling_target_value" {
  description = "Target value for ECS Express Mode Rivus server autoscaling."
  type        = number
  default     = 60
}

# ── Trading worker (ADR-018 fourth Rivus service; port 8003) ─────────────────
# Ported from the staging module into prod's flat Express layout. Enabled in
# terraform.tfvars so aws-server-apply of the flat root ships it.

variable "trading_worker_enabled" {
  description = "Create the Rivus trading worker as an ECS Express Mode service (ADR-018 fourth service; paper/live engine dispatch on port 8003). Off by default to avoid always-on Fargate cost."
  type        = bool
  default     = false
}

variable "trading_worker_service_name" {
  description = "ECS Express Mode service name for the Rivus trading worker."
  type        = string
  default     = "rivus-trading-worker"
}

variable "trading_worker_cpu" {
  description = "CPU units for the ECS Express Mode trading worker task."
  type        = number
  default     = 1024
}

variable "trading_worker_memory" {
  description = "Memory in MiB for the ECS Express Mode trading worker task."
  type        = number
  default     = 2048
}

variable "trading_worker_min_tasks" {
  description = "Minimum ECS Express Mode trading worker task count."
  type        = number
  default     = 1
}

variable "trading_worker_max_tasks" {
  description = "Maximum ECS Express Mode trading worker task count. ADR-027 lease/watchdog semantics tolerate N>1 workers safely."
  type        = number
  default     = 2
}

variable "trading_worker_scaling_metric" {
  description = "ECS Express Mode autoscaling metric for the trading worker."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.trading_worker_scaling_metric)
    error_message = "trading_worker_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "trading_worker_scaling_target_value" {
  description = "Target value for ECS Express Mode trading worker autoscaling."
  type        = number
  default     = 60
}

# ── Compute worker (ADR-018 third Rivus service; port 8001) ──────────────────
# Ported from the staging module into prod's flat Express layout (ADR-069).
# Enabled in terraform.tfvars so aws-server-apply of the flat root ships it.
# Sized smaller than the trading worker (staging's compute-worker defaults):
# it only dispatches backtest/ML/autoresearch/backfill jobs to Batch.

variable "compute_worker_enabled" {
  description = "Create the Rivus compute worker as an ECS Express Mode service (ADR-018 third service; backtest/ML-training/autoresearch/backfill dispatch on port 8001). Off by default to avoid always-on Fargate cost."
  type        = bool
  default     = false
}

variable "compute_worker_service_name" {
  description = "ECS Express Mode service name for the Rivus compute worker."
  type        = string
  default     = "rivus-compute-worker"
}

variable "compute_worker_cpu" {
  description = "CPU units for the ECS Express Mode compute worker task."
  type        = number
  default     = 512
}

variable "compute_worker_memory" {
  description = "Memory in MiB for the ECS Express Mode compute worker task."
  type        = number
  default     = 1024
}

variable "compute_worker_min_tasks" {
  description = "Minimum ECS Express Mode compute worker task count."
  type        = number
  default     = 1
}

variable "compute_worker_max_tasks" {
  description = "Maximum ECS Express Mode compute worker task count. ADR-027 lease/watchdog semantics tolerate N>1 workers safely."
  type        = number
  default     = 2
}

variable "compute_worker_scaling_metric" {
  description = "ECS Express Mode autoscaling metric for the compute worker."
  type        = string
  default     = "AVERAGE_CPU"

  validation {
    condition     = contains(["AVERAGE_CPU", "AVERAGE_MEMORY", "REQUEST_COUNT_PER_TARGET"], var.compute_worker_scaling_metric)
    error_message = "compute_worker_scaling_metric must be one of: AVERAGE_CPU, AVERAGE_MEMORY, REQUEST_COUNT_PER_TARGET."
  }
}

variable "compute_worker_scaling_target_value" {
  description = "Target value for ECS Express Mode compute worker autoscaling."
  type        = number
  default     = 60
}

variable "rivus_mcp_public_url" {
  description = "Public HTTPS base URL the hosted MCP OAuth metadata advertises (bootstrap value first, real domain after cutover). Required when express_server_enabled=true."
  type        = string
  default     = ""
}

variable "rivus_app_url" {
  description = "Public Rivus UI base URL that hosted MCP OAuth login redirects to. Required when express_server_enabled=true."
  type        = string
  default     = ""
}

variable "rivus_cors_origins" {
  description = <<-EOT
    Comma-separated list of exact browser origins allowed to call the Rivus API
    with credentials (maps to RIVUS_CORS_ORIGINS). Must NOT contain '*' — the
    server runs CORS with allow_credentials=true and rejects the wildcard at
    startup. When left empty, the express server falls back to trusting exactly
    rivus_app_url (the prod UI origin). Set this to add additional origins
    (e.g. an admin console).
  EOT
  type        = string
  default     = ""
}

variable "egress_jp_enabled" {
  description = <<-EOT
    Provision the Japan broker egress proxy (ap-northeast-1). Off by default so
    an apply of this root is a no-op until the geo is deliberately turned on.
    Standing cost when enabled is roughly $10/month (one t4g.nano + one Elastic
    IP); there is no NAT gateway in the egress VPC.
  EOT
  type        = bool
  default     = false
}

variable "egress_jp_region" {
  description = "Region hosting the Japan broker egress proxy."
  type        = string
  default     = "ap-northeast-1"
}

variable "egress_jp_azs" {
  description = "AZs for the Japan egress VPC's public subnets. Two so the single-instance ASG can relaunch into the second when one is impaired."
  type        = list(string)
  default     = ["ap-northeast-1a", "ap-northeast-1c"]
}

variable "egress_jp_broker_hosts" {
  description = <<-EOT
    Hostnames the JP proxy will CONNECT to; every other destination is denied so
    the proxy cannot be used as general-purpose egress. Leading dot matches
    subdomains (squid dstdomain semantics).

    ADR-082's Polymarket path is proxied by chaining: the engine child's HTTPS_PROXY
    points at the ADR-043 egress-allowlist proxy, which relays an already-allowlisted
    CONNECT upstream to this one. As of the ADR-082 correction of 2026-08-02 that
    relay is scoped to the BROKER venue's hosts
    (rivus.worker.bounded_strategy_backtest.resolve_engine_broker_hosts); a reference-
    data venue is dialled directly at the first hop and never reaches this proxy. So
    this proxy is the SECOND filter on a geo-tagged engine's BROKER traffic — orders
    plus that venue's own uncredentialed reads, which share its hostnames — and a
    broker host missing here is an order that fails.

    It is therefore wider than strictly required: a venue that appears only as a
    market-data source no longer needs an entry. Leaving the extra coverage in place
    is safe (squid still requires auth, and the ADR-043 hop decides admission first)
    and avoids a prod apply for no behavioural gain.

    Each entry is dotted rather than an exact host so it covers the whole set
    rivus.worker.bounded_strategy_backtest._venue_hosts derives for that venue,
    which is what ADR-043 admits at the first hop:
      .okx.com         -> ws.okx.com, www.okx.com
      .polymarket.com  -> clob, gamma-api, data-api and
                          ws-subscriptions-clob.polymarket.com
    An exact-host list would have denied ws-subscriptions-clob.polymarket.com and
    silently taken out the live CLOB price stream for a JP engine. Being coarser
    here costs no tenant isolation: the ADR-043 hop has already narrowed the
    destination set from its DataClosure before anything reaches this proxy.
  EOT
  type        = list(string)
  default     = [".okx.com", ".polymarket.com"]
}

variable "egress_jp_broker_ports" {
  description = <<-EOT
    Destination PORTS the JP proxy will CONNECT to — the port half of the same
    allowlist as egress_jp_broker_hosts, and denied first: squid's
    `http_access deny CONNECT !SSL_ports` runs before the allow rule, so an
    allowlisted host on an unlisted port fails identically to an unlisted host.

    443 covers every endpoint currently chained. Every Polymarket endpoint is
    https/wss on 443, including ws-subscriptions-clob. OKX's market-data
    WebSocket is `wss://ws.okx.com:8443` and would need 8443 added — but only if
    OKX is ever chained, which happens only when OKX is the BROKER venue. A
    venue reached as reference data is dialled directly and never presents a
    CONNECT here.

    Do not widen this to make a reference-data feed work: that would be routing
    a read through Tokyo to satisfy a filter, when the correct fix is for that
    feed not to be chained at all. Widen it only when a venue that genuinely
    needs geo egress answers on another port.

    tests/infra/test_egress_proxy_module.py asserts this covers every port the
    chained venues' own URL constants declare, so a venue that moves ports is
    caught here rather than at the first live launch.
  EOT
  type        = list(number)
  default     = [443]
}

variable "tags" {
  description = "Tags applied to all resources."
  type        = map(string)
  default = {
    Project   = "rivus"
    ManagedBy = "terraform"
  }
}

variable "alarm_notification_email" {
  description = "Email address subscribed to both CloudWatch alarm SNS topics (rivus-alerts-critical, rivus-alerts-warning). Empty stands up the topics and alarms without a subscriber — same empty-string-disables convention as cloudflare_alert_email."
  type        = string
  default     = ""
}

variable "egress_proxy_healthcheck_schedule" {
  description = "EventBridge schedule expression for the JP egress proxy synthetic auth-challenge check."
  type        = string
  default     = "rate(5 minutes)"
}

variable "engine_restart_monitor_schedule" {
  description = "EventBridge schedule expression for the AWS Batch engine-restart auditor (item 3: counts distinct Batch job submissions sharing one engine job name)."
  type        = string
  default     = "rate(15 minutes)"
}
