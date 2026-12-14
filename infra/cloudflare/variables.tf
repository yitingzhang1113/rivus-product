# ---------------------------------------------------------------------------
# Rivus — Cloudflare routing variables
# Fill these in terraform.tfvars (gitignored). Do NOT commit secrets.
# ---------------------------------------------------------------------------

variable "cloudflare_api_token" {
  description = "Cloudflare API token with Zone:DNS:Edit, Pages:Edit, Access:Edit, Tunnel:Edit"
  type        = string
  sensitive   = true
}

variable "account_id" {
  description = "Cloudflare account ID"
  type        = string
}

variable "zone_id" {
  description = "Cloudflare zone ID for rivus.global"
  type        = string
}

variable "domain" {
  description = "Apex domain"
  type        = string
  default     = "rivus.global"
}

variable "api_origin_mode" {
  description = "API origin mode: tunnel for single EC2, ecs_alb for ECS Fargate ALB, or external_lb when infra/aws/prod/cloudflare.tf owns api.rivus.global."
  type        = string
  default     = "tunnel"

  validation {
    condition     = contains(["tunnel", "ecs_alb", "external_lb"], var.api_origin_mode)
    error_message = "api_origin_mode must be one of: tunnel, ecs_alb, external_lb."
  }
}

variable "tunnel_id" {
  description = "Cloudflare Tunnel UUID for single-EC2 mode. Required when api_origin_mode=tunnel."
  type        = string
  default     = ""
}

variable "ecs_api_alb_hostname" {
  description = "ECS API ALB DNS hostname from `terraform output ecs_api_url`, without http://. Required when api_origin_mode=ecs_alb."
  type        = string
  default     = ""
}

variable "aws_staging_mcp_ecs_hostname" {
  description = "Raw ECS Express Gateway hostname for AWS staging's Express MCP server, from `infra/aws/staging` output `rivus_staging_server_url` with the https:// scheme and /mcp path stripped (e.g. ri-<hash>.ecs.us-east-1.on.aws). When set, mcp-staging.rivus.global CNAMEs to it; leave empty to skip the record."
  type        = string
  default     = ""
}

variable "aws_prod_mcp_ecs_hostname" {
  description = "Raw ECS Express Gateway hostname for AWS prod's Express MCP server, taken from `infra/aws/prod/terraform.tfvars` `rivus_mcp_public_url` with the https:// scheme and /mcp path stripped (e.g. ri-<hash>.ecs.us-east-1.on.aws). Unlike staging, the prod ECS Express host is stable/hardcoded — it does not recreate on every apply — so this value rarely changes. When set, mcp.rivus.global CNAMEs to it; leave empty to skip the record."
  type        = string
  default     = ""
}

variable "access_allowed_emails" {
  description = "Emails allowed through the Cloudflare Access gate on the API"
  type        = list(string)
  default     = []
}

variable "access_allowed_domains" {
  description = "Email domains allowed through Access (e.g. [\"rivus.global\"])"
  type        = list(string)
  default     = []
}
