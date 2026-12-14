# Production tfvars. Only overrides from variable defaults belong here.
# Secret VALUES live in Secrets Manager; this file carries ARN selectors only.

# Map ECS env var names to Secrets Manager ARN selectors. Applied to the ECS
# Express agent worker AND the public ECS Express server, so the internal
# service token and server signing secret match across services.
# RIVUS_EDGE_ORIGIN_SECRET (ADR-066): origin edge-transit verification secret.
# DELIBERATELY COMMENTED OUT so the origin stays fail-open and ANY apply of this
# file (including one that flushes unrelated unapplied drift) is safe. The origin
# middleware only enforces when this env var is present, so leaving it off cannot
# lock out prod. ACTIVATION IS THE LAST STEP, done on purpose, in this order:
#   1. Populate the shared value once:
#      rivus/prod/rivus-e3vOHW:edge_origin_secret  (aws secretsmanager put-secret-value)
#      AND the Worker binding: `wrangler secret put RIVUS_EDGE_ORIGIN_SECRET`
#      (same value in both).
#   2. Deploy + verify the Worker is injecting X-Rivus-Edge-Auth.
#   3. ONLY THEN uncomment the line below and `make aws-server-apply` — this is
#      the moment enforcement flips on; because the Worker is already injecting,
#      live traffic keeps passing. Rollback = re-comment the line + re-apply.
# If you uncomment before the Secrets Manager key exists, the ECS task fails to
# start (loud, not silent — but it IS a prod outage until the key is created).
ecs_secret_environment = {
  RIVUS_INTERNAL_SERVICE_TOKEN = "arn:aws:secretsmanager:us-east-1:297195401577:secret:rivus/prod/rivus-e3vOHW:internal_service_token::"
  RIVUS_SERVER_SECRET          = "arn:aws:secretsmanager:us-east-1:297195401577:secret:rivus/prod/rivus-e3vOHW:server_secret::"
  # DEEPSEEK_API_KEY_RIVUS (ADR-176): plaintext secret, already provisioned out-of-band
  # (value never created/rotated/read by Terraform or this codebase). Bare ARN,
  # no ":json-key::" suffix, since the secret is not a JSON blob.
  DEEPSEEK_API_KEY_RIVUS = "arn:aws:secretsmanager:us-east-1:297195401577:secret:rivus/prod/deepseek-JO6lRL"
  # RIVUS_EDGE_ORIGIN_SECRET     = "arn:aws:secretsmanager:us-east-1:297195401577:secret:rivus/prod/rivus-e3vOHW:edge_origin_secret::"
}

# Prod topology (ADR-055): Batch/storage + one always-on Express MCP server.
# Product UI is Cloudflare Pages (app.rivus.global), not ECS.
#
# Public ECS Express Rivus server (MCP + catalog API + OAuth). Runs the same
# image as Batch jobs (rivus_server_image, built by aws-server-build).
# min=max=1 because hosted MCP OAuth state is process-local.
express_server_enabled = true

# Vertical scale-up (2026-08-12, RV-rivus-server-single-task-capacity-a4e2):
# default 1024/2048 (1 vCPU / 2GB) saturated under concurrent MCP load from
# multiple sessions (CPU pinned 93-100%, /mcp calls up to 10-12 min), causing
# missed /livez health checks -> task replacement -> a 502/503 storm, plus
# very likely widening the freeze-vs-verify time gap behind the
# normalized-config-drift bug (RV-normalized-config-drift-c81c). Horizontal
# scaling is blocked by the OAuth-state-locality precondition above, so this
# is vertical: doubling to 2 vCPU / 4GB, not a larger jump, to keep the cost
# delta bounded (~$36/mo) while giving real headroom -- revisit if
# insufficient.
express_server_cpu    = 2048
express_server_memory = 4096

# OAuth-advertised URLs. rivus_mcp_public_url is the URL the MCP server
# advertises in its RFC 8414 OAuth metadata (issuer / endpoints). It stays the
# bare ECS Express host ri-7a6e3fea...ecs.us-east-1.on.aws/mcp.
#
# The mcp.rivus.global Cloudflare-fronted URL (#811) was REVERTED here on
# 2026-07-21: fronting requires rewriting the Host header to the ECS origin
# (the gateway 404s any other Host), and Origin Rules Host-header override is
# Enterprise-only — unavailable on this zone's Free plan. Do NOT re-point this
# at mcp.rivus.global until a Cloudflare Worker reverse-proxy for that hostname
# is live and verified (tracked as the "Worker proxy" follow-up); advertising a
# non-resolving OAuth issuer URL breaks all MCP client auth. The mcp.rivus.global
# CNAME exists but 404s without the Worker, so it is not yet a usable origin.
#
# rivus_app_url is the public Cloudflare UI where MCP OAuth login redirects.
rivus_mcp_public_url = "https://mcp.rivus.global/mcp"
rivus_app_url        = "https://app.rivus.global"

# agent_worker_internal_api_url overrides the RIVUS_INTERNAL_API_URL derivation in
# infra/aws/modules/rivus_worker_env/locals.tf, which otherwise falls back to stripping
# "/mcp" off rivus_mcp_public_url above - landing on the Cloudflare-fronted mcp.rivus.global
# host and getting 403'd by the bot-challenge WAF on every agent-worker->server internal call
# (RC-campaign-e0db/-abc8/-066c/-369b, 2026-07-28). Point it at the ECS Express server's own
# (non-Cloudflare) origin instead - i.e. `terraform output rivus_server_url` in this directory,
# NOT `ecs_express_agent_worker_url` (verified 2026-07-27 against live prod state via
# `AWS_PROFILE=admin terraform output`; an earlier draft of this value transcribed from a
# CloudWatch log line accidentally cited the agent worker's own origin instead of the server's,
# which would have pointed the agent worker at itself).
agent_worker_internal_api_url = "https://ri-7a6e3fea47474dd2b131f2f75a182aab.ecs.us-east-1.on.aws"

# Agent worker is always-on in live prod. Enabled here to match live reality
# AND the prod-deploy `make aws-agent-worker-apply` step (which forces
# ecs_express_agent_worker_enabled=true): if this stayed false, the first
# `aws-server-apply` of the flat root would DESTROY the running agent worker and
# the following agent-worker apply would RE-CREATE it on every deploy. Keeping
# it true here removes that destroy/recreate churn (both applies see count=1).
ecs_express_agent_worker_enabled = true

# Trading worker (ADR-018 fourth Rivus service; port 8003). Re-adds a standalone
# trading worker to prod after ADR-055 tore it out, following ADR-060's staging
# restoration. Enabled here so aws-server-apply of the flat prod root creates it
# and wires its Express endpoint into the server as TRADING_WORKER_URL — without
# it rivus/server.py returns HTTP 503 for every paper/live launch.
trading_worker_enabled = true

# Compute worker (ADR-018 third Rivus service; port 8001). Re-adds a standalone
# compute worker to prod after ADR-055 tore it out, following ADR-061's staging
# restoration (ADR-069). Enabled here so aws-server-apply of the flat prod root
# creates it and wires its Express endpoint into both the server and the agent
# worker as COMPUTE_WORKER_URL — without it rivus/server.py returns HTTP 503 for
# every backtest/ML-training/autoresearch/backfill dispatch.
compute_worker_enabled = true

# Japan broker egress proxy (ap-northeast-1). Some brokers geoblock US source
# IPs; this routes ONLY the exchange adapter's HTTP session through Tokyo, while
# compute, state, and market data stay in us-east-1. ~$10/mo standing (one
# t4g.nano + one Elastic IP) — there is no NAT gateway in the egress VPC.
#
# Set here rather than passed as -var so a later apply cannot silently destroy
# the proxy a live strategy is routing its orders through.
#
# Flipped true to provision the proxy (step 2 of the rollout below). Terraform
# creates the credentials secret with no VALUE (the value is written
# out-of-band so it never enters state or a diff), and the boot script fails
# closed on an unpopulated secret — so this apply alone produces an unbounded
# ASG replacement loop until the secret is populated:
# get-secret-value fails -> fail_boot -> poweroff -> ASG replaces -> repeat.
# Order of operations:
#   1. DONE — applied with this false (created nothing in ap-northeast-1)
#   2. apply with this true -> the secret shell and the proxy are created
#   3. populate rivus/prod/egress_proxy_jp with endpoint + credentials
#   4. refresh the ASG instance
# Steps 2-4 must not be separated by a long gap; between 2 and 3 the ASG churns.
egress_jp_enabled = true

# CloudWatch alarm delivery. Both rivus-alerts-{critical,warning} topics existed
# with ZERO subscribers until 2026-08-20 — all 11 prod alarms fired into nothing.
# Same inbox the prod server already sends frontend demo-request notifications
# to (rivus/routes/auth.py). Email subscriptions require the recipient to click
# AWS's confirmation link per topic; an unconfirmed subscription delivers nothing.
alarm_notification_email = "founders@rivus.global"
