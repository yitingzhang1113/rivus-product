# ---------------------------------------------------------------------------
# Core / identity
# ---------------------------------------------------------------------------

variable "azure_subscription_id" {
  description = "Azure subscription ID this root deploys into."
  type        = string
  default     = ""
}

variable "azure_location" {
  description = "Azure region. East US is the closest analog to the AWS root's us-east-1 (lowest prices for most services, same continent)."
  type        = string
  default     = "eastus"
}

variable "cluster_name" {
  description = "Resource name prefix (mirrors infra/aws/prod's local.cluster_name convention)."
  type        = string
  default     = "rivus"
}

variable "resource_group_name" {
  description = "Name of the resource group this root manages. Empty derives '<cluster_name>-prod'."
  type        = string
  default     = ""
}

variable "tags" {
  description = "Tags applied to all resources."
  type        = map(string)
  default = {
    Project   = "rivus"
    ManagedBy = "terraform"
  }
}

# ---------------------------------------------------------------------------
# Networking
# ---------------------------------------------------------------------------

variable "vnet_cidr" {
  type    = string
  default = "10.1.0.0/16"
}

variable "app_subnet_cidr" {
  description = "Subnet delegated to the Container Apps environment."
  type        = string
  default     = "10.1.0.0/23"
}

variable "batch_subnet_cidr" {
  description = "Subnet the Azure Batch pools' VMs join."
  type        = string
  default     = "10.1.2.0/24"
}

variable "data_subnet_cidr" {
  description = "Subnet hosting private endpoints (Blob Storage, Postgres Flexible Server, Files)."
  type        = string
  default     = "10.1.3.0/24"
}

# ---------------------------------------------------------------------------
# Container Apps (4 core services)
# ---------------------------------------------------------------------------

variable "rivus_image" {
  description = "Container image (ACR reference) shared by all four Container Apps, differentiated by command/port. Empty is a valid plan-time default; a real tag is required before apply."
  type        = string
  default     = ""
}

variable "acr_login_server" {
  description = "Azure Container Registry login server, e.g. rivusacr.azurecr.io."
  type        = string
  default     = ""
}

variable "container_apps_min_replicas" {
  description = "Minimum replica count per Container App, keyed by service (server, agent_worker, compute_worker, trading_worker)."
  type        = map(number)
  default = {
    server         = 1
    agent_worker   = 0
    compute_worker = 1
    trading_worker = 0
  }
}

variable "container_apps_max_replicas" {
  description = "Maximum replica count per Container App, keyed by service."
  type        = map(number)
  default = {
    server         = 1
    agent_worker   = 4
    compute_worker = 4
    trading_worker = 2
  }
}

variable "container_apps_cpu" {
  description = "vCPU allocation per Container App, keyed by service (Azure Container Apps requires memory to scale with this in fixed combinations)."
  type        = map(number)
  default = {
    server         = 1.0
    agent_worker   = 1.0
    compute_worker = 0.5
    trading_worker = 1.0
  }
}

variable "container_apps_memory_gi" {
  description = "Memory (GiB) per Container App, keyed by service."
  type        = map(number)
  default = {
    server         = 2.0
    agent_worker   = 2.0
    compute_worker = 1.0
    trading_worker = 2.0
  }
}

variable "rivus_mcp_public_url" {
  description = "Public HTTPS base URL the hosted MCP OAuth metadata advertises."
  type        = string
  default     = ""
}

variable "rivus_app_url" {
  description = "Public Rivus UI base URL that hosted MCP OAuth login redirects to."
  type        = string
  default     = ""
}

variable "rivus_cors_origins" {
  description = "Comma-separated list of exact browser origins allowed to call the Rivus API with credentials. Must NOT contain '*'."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Azure Batch (job execution)
# ---------------------------------------------------------------------------

variable "batch_pool_vm_size" {
  description = "VM SKU for the four Batch pools (compute/live/paper/ingest tiers). One SKU across tiers keeps the pool set simple; per-tier autoscale formulas (batch.tf) size headcount, not VM shape."
  type        = string
  default     = "Standard_D2s_v5"
}

variable "batch_pool_max_nodes" {
  description = "Maximum node count per Batch pool tier."
  type        = map(number)
  default = {
    compute = 20
    live    = 2
    paper   = 4
    ingest  = 4
  }
}

# ---------------------------------------------------------------------------
# Storage / Postgres / Files
# ---------------------------------------------------------------------------

variable "storage_account_replication_type" {
  description = "Blob Storage account replication SKU suffix (LRS/GRS/ZRS)."
  type        = string
  default     = "LRS"
}

variable "postgres_sku_name" {
  description = "Azure Database for PostgreSQL Flexible Server SKU."
  type        = string
  default     = "GP_Standard_D2s_v3"
}

variable "postgres_storage_mb" {
  type    = number
  default = 32768
}

variable "postgres_admin_username" {
  description = "Postgres Flexible Server admin login. The password is provisioned out-of-band via Key Vault, never in Terraform state."
  type        = string
  default     = "rivusadmin"
}

variable "postgres_admin_password" {
  description = "Postgres Flexible Server admin password. Never committed — supplied at apply time via a separate, gitignored tfvars file or TF_VAR_postgres_admin_password. Empty default keeps `terraform validate`/`plan` runnable without it; `terraform apply` will fail server creation on an empty password, which is the intended fail-loud behavior rather than a silent default credential."
  type        = string
  sensitive   = true
  default     = ""
}

variable "files_quota_gb" {
  description = "Azure Files (NFS 4.1) share quota in GiB — the shared /data volume analog to infra/aws/prod/efs.tf."
  type        = number
  default     = 1024
}

# ---------------------------------------------------------------------------
# Egress proxy (Japan East)
# ---------------------------------------------------------------------------

variable "egress_jp_enabled" {
  description = "Provision the Japan broker egress proxy (Japan East). Off by default, mirroring infra/aws/prod/egress_proxy_jp.tf's egress_jp_enabled."
  type        = bool
  default     = false
}

variable "egress_jp_location" {
  type    = string
  default = "japaneast"
}

variable "egress_jp_broker_hosts" {
  description = "Hostnames the JP proxy will CONNECT to — same allowlist contract as infra/aws/prod/variables.tf's egress_jp_broker_hosts."
  type        = list(string)
  default     = [".okx.com", ".polymarket.com"]
}

# ---------------------------------------------------------------------------
# Cloudflare (shared with the AWS root's variables — new origin mode only)
# ---------------------------------------------------------------------------

variable "cloudflare_enabled" {
  description = "Manage the Azure origin in Cloudflare from this root. Off by default so Azure-only plans do not need Cloudflare credentials."
  type        = bool
  default     = false
}

variable "cloudflare_api_token" {
  type      = string
  sensitive = true
  default   = ""
}

variable "cloudflare_zone_id" {
  type    = string
  default = ""
}

variable "cloudflare_account_id" {
  type    = string
  default = ""
}

# ---------------------------------------------------------------------------
# Monitoring
# ---------------------------------------------------------------------------

variable "alarm_notification_email" {
  description = "Email address subscribed to the Action Group. Empty stands up Action Groups/alert rules without a subscriber — same empty-string-disables convention as the AWS root."
  type        = string
  default     = ""
}
