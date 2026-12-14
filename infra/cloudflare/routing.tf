# ---------------------------------------------------------------------------
# Rivus — Cloudflare routing
#
#   rivus.global       -> separate Cloudflare Pages project ("the-website"
#                          marketing site), deployed by prod-deploy.yml.
#                          That Pages project + its rivus.global custom
#                          domain were set up directly in the Cloudflare
#                          dashboard, outside this repo/Terraform, so it is
#                          NOT a resource here.
#   app.rivus.global   -> Cloudflare Pages   (rivus-app / rivus/ui React
#                          bundle, global CDN) — managed below.
#   api.rivus.global   -> selected API origin, gated by Access
#
# API origin modes:
#   tunnel      -> Cloudflare Tunnel -> FastAPI :8000 on a single EC2
#   ecs_alb     -> proxied CNAME -> ECS Fargate Application Load Balancer
#   external_lb -> infra/aws/prod/cloudflare.tf owns api.rivus.global
# ---------------------------------------------------------------------------

terraform {
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 4.40"
    }
  }

  # After first apply, migrate state to S3 for shared team use:
  #   aws s3 mb s3://<your-prefix>-rivus-cfstate
  #   terraform init -backend-config=backend.hcl -migrate-state
  # backend "s3" {}
}

provider "cloudflare" {
  api_token = var.cloudflare_api_token
}

locals {
  api_tunnel_hostname = var.tunnel_id == "" ? "" : "${var.tunnel_id}.cfargotunnel.com"
  api_origin_hostname = var.ecs_api_alb_hostname != "" ? var.ecs_api_alb_hostname : local.api_tunnel_hostname
}

# --- Frontend: Cloudflare Pages -------------------------------------------

resource "cloudflare_pages_project" "rivus_app" {
  account_id = var.account_id
  name       = "rivus-app"

  # "main" is a Cloudflare Pages internal label — it marks which deployments are
  # "Production" (bound to app.rivus.global) vs. "Preview". It is unrelated to
  # which real git branch CI checks out. Deploys are NOT built by Cloudflare's
  # git-integration pipeline (no `source` block here on purpose): this project
  # has no connected GitHub repo, so there is no dashboard/GitHub-App
  # authorization step to keep working. Instead, CI builds `rivus/ui` and
  # publishes with `wrangler pages deploy dist --branch=main` in
  # .github/workflows/prod-deploy.yml's app UI step, triggered on pushes to
  # `release`. See infra/cloudflare/README.md#rivus-app-pages-deploy-apprivusglobal
  # for the full apply/rollback runbook and why this option was chosen over a
  # `source` block.
  production_branch = "main"
}

resource "cloudflare_pages_domain" "app" {
  account_id   = var.account_id
  project_name = cloudflare_pages_project.rivus_app.name
  domain       = "app.${var.domain}"
}

# CNAME app -> Pages. Proxied so it sits behind Cloudflare's network.
resource "cloudflare_record" "app" {
  zone_id = var.zone_id
  name    = "app"
  type    = "CNAME"
  content = cloudflare_pages_project.rivus_app.subdomain
  proxied = true
}

# --- Backend: selected API origin -----------------------------------------

resource "cloudflare_record" "api" {
  count   = var.api_origin_mode == "external_lb" ? 0 : 1
  zone_id = var.zone_id
  name    = "api"
  type    = "CNAME"
  content = local.api_origin_hostname
  proxied = true

  lifecycle {
    precondition {
      condition     = var.api_origin_mode != "tunnel" || var.tunnel_id != ""
      error_message = "tunnel_id is required when api_origin_mode=tunnel."
    }
    precondition {
      condition     = var.api_origin_mode != "ecs_alb" || var.ecs_api_alb_hostname != ""
      error_message = "ecs_api_alb_hostname is required when api_origin_mode=ecs_alb."
    }
  }
}

# --- Staging MCP: stable domain in front of the recreatable ECS Express host --
#
# AWS staging's Express MCP server gets a brand-new hostname each time it is
# destroyed and recreated. This CNAME gives it a stable externally advertised
# URL (https://mcp-staging.rivus.global/mcp) so only the CNAME target has to
# track the current AWS hostname after a recreate — the advertised URL never
# changes. Optional/staging-only: count-gated off so applies for unrelated
# app/api changes don't hard-fail before staging's MCP server is bootstrapped.
resource "cloudflare_record" "mcp_staging" {
  count   = var.aws_staging_mcp_ecs_hostname != "" ? 1 : 0
  zone_id = var.zone_id
  name    = "mcp-staging"
  type    = "CNAME"
  content = var.aws_staging_mcp_ecs_hostname
  proxied = true
}

# --- Prod MCP: stable domain in front of the sole ECS Express host -----------
#
# Puts the single prod Express MCP task behind Cloudflare so it gains the edge
# WAF / DDoS / bot mitigation and the explicit OAuth rate-limit that a bare
# ri-<hash>.ecs.us-east-1.on.aws origin has none of. Unlike staging, the prod
# ECS Express hostname is stable/hardcoded (it does not recreate on every
# apply), so the CNAME target rarely changes; mcp.rivus.global becomes the
# permanent OAuth-advertised URL (https://mcp.rivus.global/mcp).
#
# Proxied (orange-cloud) so traffic transits Cloudflare's network. The origin
# Host header is rewritten to the ECS hostname by apply-hardening.mjs
# (rivus_mcp_prod_host_override) because the ECS Express gateway 404s any Host
# other than its own AWS name.
#
# Deliberately NOT behind Cloudflare Access: the MCP server runs its own OAuth
# flow (dynamic client registration + device/authorization-code — see
# rivus/mcp/oauth.py), so an Access login gate in front would break the MCP
# client handshake. Auth is enforced by the MCP server, not the edge.
#
# Count-gated off when the hostname var is empty so unrelated app/api applies
# never hard-fail before the prod MCP fronting is bootstrapped.
resource "cloudflare_record" "mcp_prod" {
  count   = var.aws_prod_mcp_ecs_hostname != "" ? 1 : 0
  zone_id = var.zone_id
  name    = "mcp"
  type    = "CNAME"
  content = var.aws_prod_mcp_ecs_hostname
  proxied = true
}

# --- Auth gate: Cloudflare Access on the API ------------------------------

resource "cloudflare_access_application" "api" {
  account_id       = var.account_id
  name             = "Rivus API"
  domain           = "api.${var.domain}"
  session_duration = "24h"
  type             = "self_hosted"
}

# At least one of access_allowed_emails / access_allowed_domains must be set
# in terraform.tfvars, or this policy's include block is empty and Access will
# deny all requests.
resource "cloudflare_access_policy" "api_allow" {
  application_id = cloudflare_access_application.api.id
  account_id     = var.account_id
  name           = "Allow approved users"
  precedence     = 1
  decision       = "allow"

  include {
    email        = var.access_allowed_emails
    email_domain = var.access_allowed_domains
  }
}
