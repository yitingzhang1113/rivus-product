#!/usr/bin/env bash
# One-command operator deploy of rivus-app to Cloudflare Pages: build
# rivus/ui, publish with `wrangler pages deploy`, then verify. Mirrors
# infra/cloudflare/worker/mcp/scripts/apply.sh's shape. Does NOT run
# `terraform apply` — the Pages project, domain binding, and CNAME must
# already exist (see infra/cloudflare/README.md's apply-order runbook).
#
# Requires CLOUDFLARE_API_TOKEN (Pages:Edit) in the environment; fails loud if
# unset. Account context is resolved by wrangler from the token's account
# membership — same as .github/workflows/prod-deploy.yml's app UI deploy
# step, where a hard-required CLOUDFLARE_ACCOUNT_ID proved to be a mismatch
# hazard (a wrong value makes wrangler report `The Pages project "rivus-app"`
# does not exist while the project is live). Export CLOUDFLARE_ACCOUNT_ID
# yourself only if your token spans multiple accounts; wrangler reads it from
# the environment.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLOUDFLARE_DIR="$(cd "${HERE}/.." && pwd)"
REPO_ROOT="$(cd "${CLOUDFLARE_DIR}/../.." && pwd)"
UI_DIR="${REPO_ROOT}/rivus/ui"

# Pinned to match the rest of the repo's wrangler usage. Override with
# WRANGLER_VERSION=... only if a compatibility requirement forces it.
WRANGLER_VERSION="${WRANGLER_VERSION:-4.112.0}"

if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then
  echo "ERROR: CLOUDFLARE_API_TOKEN is required (Pages:Edit)." >&2
  exit 1
fi

echo "==> [1/3] Build rivus/ui"
( cd "${UI_DIR}" && VITE_API_BASE="https://api.rivus.global" npm run build )

echo "==> [2/3] Deploy to Cloudflare Pages (rivus-app, --branch=main is intentional; see routing.tf)"
( cd "${UI_DIR}" && npx --yes "wrangler@${WRANGLER_VERSION}" pages deploy dist --project-name=rivus-app --branch=main )

echo "==> [3/3] Verify"
"${HERE}/verify-app-pages.sh"

echo "Done. rivus-app deployed and verified at https://app.rivus.global."
