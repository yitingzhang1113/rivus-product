#!/usr/bin/env bash
# One-command apply of the rivus-mcp-router edge: deploy the Worker, apply the
# WAF OAuth rate-limit, then run the verification gate. The runbook's steps 2-4
# as a single gated command. Does NOT re-point infra/aws/prod/terraform.tfvars
# or redeploy prod — that OAuth-issuer cutover (step 5) stays a deliberate human
# step (see the worker README).
#
# Requires CLOUDFLARE_API_TOKEN in the environment (Workers Scripts:Edit + zone
# Rulesets/WAF write). Fails loud if unset.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKER_DIR="$(cd "${HERE}/.." && pwd)"
CLOUDFLARE_DIR="$(cd "${WORKER_DIR}/../.." && pwd)"

# Pinned to match wrangler.toml's documented version. Override with
# WRANGLER_VERSION=... if the toml's compatibility settings ever require it.
WRANGLER_VERSION="${WRANGLER_VERSION:-4.112.0}"

if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then
  echo "ERROR: CLOUDFLARE_API_TOKEN is required (Workers Scripts:Edit + zone Rulesets/WAF write)." >&2
  exit 1
fi

echo "==> [0/4] Origin-host drift check"
node "${HERE}/check-origin-host.mjs"

echo "==> [1/4] Set edge-origin secret binding (ADR-066)"
# Distinct from CLOUDFLARE_API_TOKEN (deploy auth) — RIVUS_EDGE_ORIGIN_SECRET is
# the shared value the Worker stamps into X-Rivus-Edge-Auth on every origin
# subrequest. Soft warning (not exit 1) when unset: the other apply phases
# below are independent of it, and cutover to enforcement is a separate,
# deliberate step on the origin side (see the ADR's rollout ordering).
if [ -z "${RIVUS_EDGE_ORIGIN_SECRET:-}" ]; then
  echo "WARNING: RIVUS_EDGE_ORIGIN_SECRET is not set — skipping secret binding; Worker will not inject X-Rivus-Edge-Auth until it is added." >&2
else
  ( cd "${WORKER_DIR}" && printf '%s' "${RIVUS_EDGE_ORIGIN_SECRET}" | npx --yes "wrangler@${WRANGLER_VERSION}" secret put RIVUS_EDGE_ORIGIN_SECRET )
fi

echo "==> [2/4] Deploy Worker (rivus-mcp-router)"
( cd "${WORKER_DIR}" && npx --yes "wrangler@${WRANGLER_VERSION}" deploy )

echo "==> [3/4] Apply edge WAF OAuth rate-limit (MCP ECS host vars unset — no Enterprise-only origin override)"
# Unset BOTH the prod and staging ECS host vars so this prod-Worker apply never
# enters apply-hardening.mjs's origin-rule phase: with neither set that phase is
# skipped and left untouched (staging's existing origin override is preserved),
# whereas a stray value in the operator's shell would re-emit an origin rule.
# The rate-limit phase (the reason we run apply-hardening here) is unaffected.
( cd "${CLOUDFLARE_DIR}" && env -u AWS_PROD_MCP_ECS_HOSTNAME -u AWS_STAGING_MCP_ECS_HOSTNAME node apply-hardening.mjs )

echo "==> [4/4] Verify edge"
"${HERE}/verify-edge.sh"

echo "Done. Worker + WAF applied and verified. NEXT (manual): re-point"
echo "infra/aws/prod/terraform.tfvars rivus_mcp_public_url -> https://mcp.rivus.global/mcp"
echo "and redeploy prod. See infra/cloudflare/worker/mcp/README.md."
