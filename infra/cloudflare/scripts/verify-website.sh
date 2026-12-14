#!/usr/bin/env bash
# Verify the marketing site (the-website/) Cloudflare Pages deploy is live and
# serving the real production build at rivus.global — the automated form of
# the manual "curl the title" checks used throughout the website work. Exits
# non-zero if any check fails, so it can gate prod-deploy.yml's website step
# and be run standalone after a manual `wrangler pages deploy`.
#
# This proves the static HTML/asset the browser would load is the real
# production build, not a placeholder or dev-mode page. It does NOT prove the
# client-side routed /demo or /solutions/<slug> pages render, or that the
# Worker-served /api/demo-request endpoint actually works in production — those
# need a real browser (Playwright) or a manual hard-refresh + form submission
# check, same caveat noted in PR #883.
#
# Usage: verify-website.sh [host]   (default host: rivus.global)
set -euo pipefail

HOST="${1:-rivus.global}"
BASE="https://${HOST}"
TIMEOUT=20
fail=0

# Same edge-verify bypass pattern as verify-app-pages.sh — see that script for
# the full rationale. A function (not a bash array of `-H` args) because
# expanding an empty array under macOS bash 3.2 + `set -u` throws "unbound
# variable".
cf_curl() {
  if [ -n "${RIVUS_EDGE_VERIFY_SECRET:-}" ]; then
    curl -H "X-Rivus-Edge-Verify: ${RIVUS_EDGE_VERIFY_SECRET}" "$@"
  else
    curl "$@"
  fi
}

echo "Verifying website Pages deploy at ${BASE}"

# 1. GET / returns 200 (not a DNS/522 failure, not a Cloudflare Pages
# placeholder/404). Capture status + headers in one request: `-D -` puts
# headers on stdout, body discarded, -w HTTP_CODE sentinel appended last.
resp=$(cf_curl -s -D - -o /dev/null -w 'HTTP_CODE:%{http_code}' --max-time "$TIMEOUT" "${BASE}/") || resp="HTTP_CODE:000"
code="${resp##*HTTP_CODE:}"
[ -n "$code" ] || code="000"
hdrs="${resp%HTTP_CODE:*}"

# See verify-app-pages.sh for the full rationale on this downgrade — GitHub
# Actions runner IPs get challenged (403 cf-mitigated:challenge) from a
# datacenter IP; the cf-ray check (5) stays the hard edge-reachability proof
# regardless of this downgrade.
challenged=0
if [ "$code" = "403" ] \
   && [ "${RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE:-}" = "1" ] \
   && grep -qi 'cf-mitigated:[[:space:]]*challenge' <<<"${resp//$'\r'/}"; then
  challenged=1
fi

if [ "$code" = "200" ]; then
  echo "  PASS  GET / -> 200"
elif [ "$challenged" = "1" ]; then
  echo "  WARN  GET / -> 403 Cloudflare CHALLENGE (this client was challenged as a bot from a datacenter IP; the 200 + content checks could NOT be performed at full strength). The cf-ray check below is the surviving edge proof."
  echo "::warning::verify-website: / returned a Cloudflare challenge 403 and RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE=1 — downgraded to WARN. NOTE: unlike app.rivus.global, apply-hardening.mjs's rivus_edge_verify_bypass rule does not yet include this host, so RIVUS_EDGE_VERIFY_SECRET currently has no effect here — extend that rule's host allow-list before this can reach full-strength verification."
else
  echo "  FAIL  GET / -> ${code} (want 200; 403 w/o challenge evidence, 000 = unreachable/DNS not resolving, 404 = Pages project has no deploy yet)"
  fail=1
fi

# 2-4. Check the served HTML is the real production build, not a placeholder
# or dev-mode page. Herestrings, not `printf '%s' "$body" | grep -q` — under
# `set -o pipefail`, grep -q's early exit on first match can SIGPIPE the
# printf and report failure on content that MATCHES (reproduced
# deterministically against a healthy deploy — see verify-app-pages.sh).
if [ "$challenged" = "1" ]; then
  echo "  WARN  site content (title / #root / /assets/index bundle) could NOT be verified — this runner was challenged as a bot. RIVUS_EDGE_VERIFY_SECRET has no effect for this host yet (apply-hardening.mjs's bypass rule doesn't include it — see the ::warning:: above)."
  echo "::warning::verify-website: content checks skipped under a Cloudflare challenge — only edge reachability (cf-ray) was verified."
else
  body=$(cf_curl -s --max-time "$TIMEOUT" "${BASE}/") || body=""

  if grep -q '<title>Rivus Global' <<<"$body"; then
    echo "  PASS  body contains <title>Rivus Global...</title>"
  else
    echo "  FAIL  body does not contain <title>Rivus Global (got: ${body:0:160})"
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
    echo "  FAIL  body does not reference /assets/index (dev-mode or placeholder page, not a production build)"
    fail=1
  fi
fi

# 5. Response headers show the request was actually served through
# Cloudflare's edge. Stays a HARD check regardless of the challenge downgrade
# — it is the only surviving proof under a full challenge.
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
echo
echo "NOTE: this proves the static home page is live and real. It does NOT prove"
echo "/demo, /solutions/<slug>, or the /api/demo-request Function work — do one"
echo "manual hard-refresh check on each after the first deploy (see PR #877, #883)."
