#!/usr/bin/env bash
# Verify the rivus-app Cloudflare Pages deploy is live and serving the real
# rivus/ui build — the automated form of the runbook's verify step. Exits
# non-zero if any check fails, so it can gate prod-deploy.yml's app UI step
# and be run standalone after a manual `wrangler pages deploy`.
#
# This proves the static HTML/asset the browser would load is the real
# production app, not a placeholder or dev-mode page. It does NOT prove the
# client-side hash-routed /#/login route renders — that content never reaches
# the server, so it can only be verified with a real browser (Playwright) or
# manually. That check belongs to the separate MCP OAuth end-to-end
# verification already tracked in tasks/rivus.json, not to this script.
#
# Usage: verify-app-pages.sh [host]   (default host: app.rivus.global)
set -euo pipefail

HOST="${1:-app.rivus.global}"
BASE="https://${HOST}"
TIMEOUT=20
fail=0

# Layer 2 edge-verify bypass: send the secret header on every request when
# RIVUS_EDGE_VERIFY_SECRET is set, so the WAF skip rule (apply-hardening.mjs's
# rivus_edge_verify_bypass) exempts this probe from the challenge-capable
# products and the content checks run at full strength. Unset -> plain curl,
# behavior unchanged. A function (not a bash array of `-H` args) because
# expanding an empty array under macOS bash 3.2 + `set -u` throws "unbound
# variable".
cf_curl() {
  if [ -n "${RIVUS_EDGE_VERIFY_SECRET:-}" ]; then
    curl -H "X-Rivus-Edge-Verify: ${RIVUS_EDGE_VERIFY_SECRET}" "$@"
  else
    curl "$@"
  fi
}

echo "Verifying rivus-app Pages at ${BASE}"

# 1. GET / returns 200 (not a DNS/522 failure, not a Cloudflare Pages
# placeholder/404). Capture the status AND the response headers in ONE request:
# `-D -` puts headers on stdout, the body is discarded to /dev/null, and the -w
# HTTP_CODE sentinel is appended last. `##*HTTP_CODE:` takes the LAST occurrence
# (robust even if a header echoed the literal); `%HTTP_CODE:*` strips the
# sentinel back off to leave the headers for the cf-ray check (5). The headers
# are reused so a single request drives both checks.
resp=$(cf_curl -s -D - -o /dev/null -w 'HTTP_CODE:%{http_code}' --max-time "$TIMEOUT" "${BASE}/") || resp="HTTP_CODE:000"
code="${resp##*HTTP_CODE:}"
[ -n "$code" ] || code="000"
hdrs="${resp%HTTP_CODE:*}"

# `cf-mitigated: challenge` means Cloudflare's edge (not the origin) served a
# bot/challenge interstitial instead of the app — so the body is the challenge
# page, and the content checks (2-4) below would false-fail against it. Gate the
# downgrade on BOTH the CI flag AND that header so a plain 403, any other status,
# or an unset flag stays a hard FAIL (strict local/operator default). The cf-ray
# check (5) stays HARD regardless — a challenge response still traverses the
# edge, so cf-ray is the surviving edge-reachability proof.
challenged=0
if [ "$code" = "403" ] \
   && [ "${RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE:-}" = "1" ] \
   && grep -qi 'cf-mitigated:[[:space:]]*challenge' <<<"${resp//$'\r'/}"; then
  challenged=1
fi

if [ "$code" = "200" ]; then
  echo "  PASS  GET / -> 200"
elif [ "$challenged" = "1" ]; then
  echo "  WARN  GET / -> 403 Cloudflare CHALLENGE (this client was challenged as a bot from a datacenter IP; the 200 + app-content checks could NOT be performed at full strength). The cf-ray check below is the surviving edge proof."
  echo "::warning::verify-app-pages: / returned a Cloudflare challenge 403 and RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE=1 — downgraded to WARN. Edge reachability is proven by the cf-ray header. Apply the WAF skip rule (RIVUS_EDGE_VERIFY_SECRET) for full-strength verification."
else
  echo "  FAIL  GET / -> ${code} (want 200; 403 w/o challenge evidence, 000 = unreachable/DNS not resolving, 404 = Pages project has no deploy yet)"
  fail=1
fi

# 2-4. Check the served HTML is the real Vite production build, not a
# placeholder or dev-mode page. Under a challenge the body is the interstitial,
# not the app, so skip these three with one loud WARN rather than false-failing.
#
# Herestrings, not `printf '%s' "$body" | grep -q` — under `set -o pipefail`,
# grep -q exits at the first match, printf can then die of SIGPIPE (141), and
# the pipeline reports failure on content that MATCHES. Reproduced
# deterministically on macOS bash 3.2: every body check below false-failed
# against a healthy deploy.
if [ "$challenged" = "1" ]; then
  echo "  WARN  app content (title / #root / /assets/index bundle) could NOT be verified — this runner was challenged as a bot; apply the WAF skip rule (RIVUS_EDGE_VERIFY_SECRET) for full-strength verification."
  echo "::warning::verify-app-pages: app-content checks skipped under a Cloudflare challenge — only edge reachability (cf-ray) was verified. Apply the WAF skip rule for full-strength verification."
else
  body=$(cf_curl -s --max-time "$TIMEOUT" "${BASE}/") || body=""

  if grep -q '<title>Rivus</title>' <<<"$body"; then
    echo "  PASS  body contains <title>Rivus</title>"
  else
    echo "  FAIL  body does not contain <title>Rivus</title> (got: ${body:0:160})"
    fail=1
  fi

  if grep -q 'id="root"' <<<"$body"; then
    echo "  PASS  body contains id=\"root\""
  else
    echo "  FAIL  body does not contain id=\"root\""
    fail=1
  fi

  if grep -q '/assets/index' <<<"$body"; then
    echo "  PASS  body references a built /assets/index bundle (real Vite production build)"
  else
    echo "  FAIL  body does not reference /assets/index (dev-mode src/main.jsx page or placeholder, not a production build)"
    fail=1
  fi
fi

# 5. Response headers show the request was actually served through
# Cloudflare's edge — catches a CNAME that resolves but isn't actually
# proxied through Cloudflare Pages. Reuses the headers from check 1 (a challenge
# response still traverses the edge), and stays a HARD check: it is the only
# surviving proof under a full challenge, so it must never be downgraded.
if grep -qi '^cf-ray:' <<<"${hdrs//$'\r'/}"; then
  echo "  PASS  cf-ray header present (served through Cloudflare's edge)"
else
  echo "  FAIL  cf-ray header missing (request may not be reaching Cloudflare Pages)"
  fail=1
fi

if [ "$fail" -ne 0 ]; then
  echo "VERIFY FAILED (${BASE})"
  exit 1
fi
echo "VERIFY OK (${BASE})"
