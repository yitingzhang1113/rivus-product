#!/usr/bin/env bash
# Verify the rivus-mcp-router edge is live and correct — the automated form of
# the runbook's step-4 checks. Exits non-zero if any check fails, so it can gate
# `mcp-edge-apply` and be run standalone before the prod tfvars cutover.
#
# Usage: verify-edge.sh [host]   (default host: mcp.rivus.global)
set -euo pipefail

HOST="${1:-mcp.rivus.global}"
BASE="https://${HOST}"
TIMEOUT=20
fail=0

# Layer 2 edge-verify bypass: send the secret header on every request when
# RIVUS_EDGE_VERIFY_SECRET is set, so the WAF skip rule (apply-hardening.mjs's
# rivus_edge_verify_bypass) exempts this probe from the challenge-capable
# products and the check runs at full strength. Unset -> plain curl, behavior
# unchanged. A function (not a bash array of `-H` args) because expanding an
# empty array under macOS bash 3.2 + `set -u` throws "unbound variable".
cf_curl() {
  if [ -n "${RIVUS_EDGE_VERIFY_SECRET:-}" ]; then
    curl -H "X-Rivus-Edge-Verify: ${RIVUS_EDGE_VERIFY_SECRET}" "$@"
  else
    curl "$@"
  fi
}

echo "Verifying MCP edge at ${BASE}"

# 1. /mcp requires auth (401) rather than Host-routing failure (404).
# `|| resp="HTTP_CODE:000"` (outside the substitution) both satisfies set -e and
# avoids the double-emit that `$(curl ... || echo 000)` produces — curl already
# prints its status via -w on failure. `-D -` puts the response headers on stdout
# before the -w sentinel; the body is discarded to /dev/null. `##*HTTP_CODE:`
# takes the LAST occurrence, so parsing is robust even if a header echoed the
# literal.
resp=$(cf_curl -s -D - -o /dev/null -w 'HTTP_CODE:%{http_code}' --max-time "$TIMEOUT" "${BASE}/mcp") || resp="HTTP_CODE:000"
code="${resp##*HTTP_CODE:}"
[ -n "$code" ] || code="000"
if [ "$code" = "401" ]; then
  echo "  PASS  GET /mcp -> 401 (auth required; Host routing works)"
elif [ "$code" = "403" ] \
     && [ "${RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE:-}" = "1" ] \
     && grep -qi 'cf-mitigated:[[:space:]]*challenge' <<<"${resp//$'\r'/}"; then
  # `cf-mitigated: challenge` is the discriminator: it means Cloudflare's edge
  # (not the origin) served a bot/challenge interstitial, so this client was
  # challenged as a bot from a datacenter IP and the 401 auth check could not be
  # performed. The downgrade is deliberately gated on BOTH the CI flag AND that
  # header — a plain 403, any other status, or an unset flag stays a hard FAIL,
  # so local/operator runs are strict and a genuine routing break still fails.
  # The metadata checks (2 and 3) below stay HARD and are the routing proof.
  echo "  WARN  GET /mcp -> 403 Cloudflare CHALLENGE (this client was challenged as a bot from a datacenter IP; the 401 auth check could NOT be performed at full strength). Metadata checks below are the routing proof."
  echo "::warning::verify-edge: /mcp returned a Cloudflare challenge 403 and RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE=1 — downgraded to WARN. Routing is proven by the AS-metadata + protected-resource checks. Apply the WAF skip rule (RIVUS_EDGE_VERIFY_SECRET) for full-strength verification."
else
  echo "  FAIL  GET /mcp -> ${code} (want 401; 403 w/o challenge evidence, 404 = origin Host rewrite not working, 000 = unreachable)"
  fail=1
fi

# 2. AS metadata resolves through the edge AND advertises the edge issuer.
#    Whitespace-insensitive so it matches both compact and pretty JSON.
#
# Herestrings + parameter expansion, not `printf '%s' "$x" | grep -q` — under
# `set -o pipefail`, grep -q exits at the first match, printf can then die of
# SIGPIPE (141), and the pipeline reports failure on content that MATCHES
# (reproduced deterministically on macOS bash 3.2 in the sibling
# verify-app-pages.sh). Applies to every grep -q below.
meta=$(cf_curl -s --max-time "$TIMEOUT" "${BASE}/.well-known/oauth-authorization-server/mcp") || meta=""
if grep -q "\"issuer\":\"${BASE}/mcp\"" <<<"${meta//[[:space:]]/}"; then
  echo "  PASS  AS metadata advertises issuer=${BASE}/mcp"
else
  echo "  FAIL  AS metadata issuer is not ${BASE}/mcp (got: ${meta:0:160})"
  fail=1
fi

# 3. Protected-resource metadata resolves through the edge.
prcode=$(cf_curl -s -o /dev/null -w '%{http_code}' --max-time "$TIMEOUT" \
  "${BASE}/.well-known/oauth-protected-resource/mcp") || prcode="000"
if [ "$prcode" = "200" ]; then
  echo "  PASS  protected-resource metadata -> 200"
else
  echo "  FAIL  protected-resource metadata -> ${prcode} (want 200)"
  fail=1
fi

# 4. WWW-Authenticate on the 401 points OAuth discovery at the edge host.
wwwauth=$(cf_curl -s -D - -o /dev/null --max-time "$TIMEOUT" "${BASE}/mcp" \
  | tr -d '\r' | grep -i '^www-authenticate:') || wwwauth=""
if grep -q "resource_metadata=\"${BASE}/" <<<"$wwwauth"; then
  echo "  PASS  WWW-Authenticate resource_metadata on edge host"
elif grep -qiE 'ecs\.[a-z0-9-]+\.on\.aws' <<<"$wwwauth"; then
  echo "  FAIL  WWW-Authenticate leaks the raw ECS origin host: ${wwwauth}"
  fail=1
else
  echo "  WARN  WWW-Authenticate not matched (header: ${wwwauth:-<none>})"
fi

# 5. The /mcp/-mounted device page must serve a form that posts to the edge, not
#    the raw origin (the leak the Worker's body-rewrite closes).
dev=$(cf_curl -s --max-time "$TIMEOUT" "${BASE}/mcp/device") || dev=""
if grep -qiE 'ecs\.[a-z0-9-]+\.on\.aws' <<<"$dev"; then
  echo "  FAIL  /mcp/device form/body leaks the raw ECS origin host"
  fail=1
elif grep -q "action=\"${BASE}/mcp/device/approve\"" <<<"$dev"; then
  echo "  PASS  /mcp/device form action on edge host"
else
  echo "  WARN  /mcp/device form action not matched (page may differ; no origin-host leak detected)"
fi

if [ "$fail" -ne 0 ]; then
  echo "VERIFY FAILED (${BASE})"
  exit 1
fi
echo "VERIFY OK (${BASE})"
