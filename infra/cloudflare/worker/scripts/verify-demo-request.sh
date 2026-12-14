#!/usr/bin/env bash
# Verify the production rivus-edge-router demo-request endpoint. GitHub Actions
# runner IPs can receive a Cloudflare managed challenge; when that happens, a
# cf-ray header still proves the request reached Cloudflare's edge, so CI
# downgrades that specific response to a warning.
set -euo pipefail

HOST="${1:-rivus.global}"
BASE="https://${HOST}"
TIMEOUT="${RIVUS_EDGE_VERIFY_TIMEOUT:-20}"

headers_file="$(mktemp)"
body_file="$(mktemp)"
trap 'rm -f "${headers_file}" "${body_file}"' EXIT

if [ -n "${RIVUS_EDGE_VERIFY_SECRET:-}" ]; then
  code="$(curl -sS --max-time "${TIMEOUT}" -w '%{http_code}' -D "${headers_file}" -o "${body_file}" \
    -X POST "${BASE}/api/demo-request" \
    -H 'content-type: application/json' \
    -H "X-Rivus-Edge-Verify: ${RIVUS_EDGE_VERIFY_SECRET}" \
    --data '{"name":"CI Probe","email":"ci-probe@example.com","firm":"Rivus CI","role":"CI","teamSize":"1","researchInterest":"Production edge verification"}' || true)"
else
  code="$(curl -sS --max-time "${TIMEOUT}" -w '%{http_code}' -D "${headers_file}" -o "${body_file}" \
    -X POST "${BASE}/api/demo-request" \
    -H 'content-type: application/json' \
    --data '{"name":"CI Probe","email":"ci-probe@example.com","firm":"Rivus CI","role":"CI","teamSize":"1","researchInterest":"Production edge verification"}' || true)"
fi
body="$(cat "${body_file}")"
headers="$(tr -d '\r' < "${headers_file}")"

if [ "${code}" = "200" ] && [ "${body}" = '{"ok":true}' ]; then
  echo "  PASS  POST /api/demo-request normal payload -> 200 {ok:true}"
  exit 0
fi

if [ "${code}" = "403" ] \
   && [ "${RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE:-}" = "1" ] \
   && grep -qi '^cf-mitigated:[[:space:]]*challenge' <<<"${headers}"; then
  if grep -qi '^cf-ray:' <<<"${headers}"; then
    echo "  WARN  POST /api/demo-request normal payload -> 403 Cloudflare CHALLENGE from CI runner; cf-ray proves the request reached Cloudflare edge."
    echo "::warning::verify-demo-request: endpoint probe was challenged by Cloudflare from a datacenter IP, so CI could not prove the KV-writing branch. Run a live non-CI check for full body verification."
    exit 0
  fi
  echo "::error::Cloudflare challenge response was missing cf-ray header." >&2
  exit 1
fi

if [ "${code}" = "200" ]; then
  echo "::error::Unexpected /api/demo-request response body: ${body}" >&2
else
  echo "::error::POST /api/demo-request returned ${code}. Headers: ${headers//$'\n'/ | } Body: ${body}" >&2
fi
exit 1
