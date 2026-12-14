#!/usr/bin/env bash
# seed-bar-cache.sh — apply infra/k8s/seed/bar-cache-seed-job.yaml against the
# cluster, tail logs, and report the final status.
#
# When to run:
#   - After `terraform apply` + bootstrap.sh provision a fresh EFS volume.
#   - Whenever you want to widen the cached instrument universe or date range.
#
# Idempotent: warm_cache.py uses use_cache=True, so re-running only fetches
# what is missing from the tiered cache on EFS.
#
# Usage:
#   ./infra/scripts/seed-bar-cache.sh [--dry-run]
#
# Required env:
#   BAR_SEED_IMAGE   — ECR URI of the bar-seed image (see scripts/build-push-bar-seed.sh)
#
# Optional env (defaults shown):
#   BAR_SEED_COINS   = BTC,ETH,SOL              # comma-separated, no spaces
#   BAR_SEED_EXCHANGE = okx                     # okx|binance
#   BAR_SEED_BINANCE_MARKET = um                # spot|um|perp when exchange=binance
#   BAR_SEED_FREQS   = 15m,1h
#   BAR_SEED_START   = 2024-01-01               # earliest bar date
#   BAR_SEED_DELAY   = 30                       # inter-fetch seconds

set -euo pipefail

DRY_RUN="${1:-}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
K8S_DIR="$SCRIPT_DIR/../k8s"

BAR_SEED_IMAGE="${BAR_SEED_IMAGE:-}"
if [[ -z "$BAR_SEED_IMAGE" ]]; then
    echo "ERROR: BAR_SEED_IMAGE is required."
    echo "  Build and push the image first:"
    echo "    ./scripts/build-push-bar-seed.sh"
    echo "  Then re-run with the ECR URI, for example:"
    echo "    BAR_SEED_IMAGE=297195401577.dkr.ecr.us-east-1.amazonaws.com/rivus-bar-seed:latest \\"
    echo "    ./infra/scripts/seed-bar-cache.sh"
    exit 1
fi

BAR_SEED_COINS="${BAR_SEED_COINS:-BTC,ETH,SOL}"
BAR_SEED_EXCHANGE="${BAR_SEED_EXCHANGE:-okx}"
BAR_SEED_BINANCE_MARKET="${BAR_SEED_BINANCE_MARKET:-um}"
BAR_SEED_FREQS="${BAR_SEED_FREQS:-15m,1h}"
BAR_SEED_START="${BAR_SEED_START:-2024-01-01}"
BAR_SEED_DELAY="${BAR_SEED_DELAY:-30}"

# AWS_REGION mirrors infra/scripts/bootstrap.sh — read from terraform output
# when available, otherwise fall back to the env or us-east-1.
AWS_REGION="${AWS_REGION:-}"
if [[ -z "$AWS_REGION" ]] && pushd "$SCRIPT_DIR/../terraform" >/dev/null 2>&1; then
    AWS_REGION="$(terraform output -raw aws_region 2>/dev/null || true)"
    popd >/dev/null
fi
AWS_REGION="${AWS_REGION:-us-east-1}"

echo "==> BAR_SEED_IMAGE: $BAR_SEED_IMAGE"
echo "==> BAR_SEED_COINS: $BAR_SEED_COINS"
echo "==> BAR_SEED_EXCHANGE: $BAR_SEED_EXCHANGE"
echo "==> BAR_SEED_BINANCE_MARKET: $BAR_SEED_BINANCE_MARKET"
echo "==> BAR_SEED_FREQS: $BAR_SEED_FREQS"
echo "==> BAR_SEED_START: $BAR_SEED_START"
echo "==> BAR_SEED_DELAY: ${BAR_SEED_DELAY}s"
echo "==> AWS_REGION:     $AWS_REGION"

rendered=$(sed \
    -e "s|\${BAR_SEED_IMAGE}|$BAR_SEED_IMAGE|g" \
    -e "s|\${BAR_SEED_COINS}|$BAR_SEED_COINS|g" \
    -e "s|\${BAR_SEED_EXCHANGE}|$BAR_SEED_EXCHANGE|g" \
    -e "s|\${BAR_SEED_BINANCE_MARKET}|$BAR_SEED_BINANCE_MARKET|g" \
    -e "s|\${BAR_SEED_FREQS}|$BAR_SEED_FREQS|g" \
    -e "s|\${BAR_SEED_START}|$BAR_SEED_START|g" \
    -e "s|\${BAR_SEED_DELAY}|$BAR_SEED_DELAY|g" \
    -e "s|\${AWS_REGION}|$AWS_REGION|g" \
    "$K8S_DIR/seed/bar-cache-seed-job.yaml")

if [[ "$DRY_RUN" == "--dry-run" ]]; then
    echo "--- DRY RUN ---"
    echo "$rendered"
    exit 0
fi

echo "==> Applying Job"
created=$(echo "$rendered" | kubectl create -f - -o jsonpath='{.metadata.name}')
echo "    Created Job: $created"

echo "==> Waiting for the Job's pod to start running"
# Poll until the pod is actually Running (not merely created). A pod can sit
# in Pending for minutes — e.g. an unbound PVC, or PodSecurity rejecting the
# spec — and `kubectl logs -f` against a Pending pod returns immediately with
# no output, hiding the real failure. So we wait for phase=Running and surface
# the scheduling reason on timeout.
deadline=$((SECONDS + 180))
pod=""
phase=""
while [[ "$phase" != "Running" && "$phase" != "Succeeded" && $SECONDS -lt $deadline ]]; do
    pod=$(kubectl -n rivus get pods -l "job-name=$created" -o name 2>/dev/null | head -n1)
    if [[ -n "$pod" ]]; then
        phase=$(kubectl -n rivus get "$pod" -o jsonpath='{.status.phase}' 2>/dev/null)
    fi
    [[ "$phase" != "Running" && "$phase" != "Succeeded" ]] && sleep 3
done
if [[ "$phase" != "Running" && "$phase" != "Succeeded" ]]; then
    echo "ERROR: pod for Job $created did not reach Running within 180s (phase=${phase:-<none>})."
    echo "Scheduling events:"
    kubectl -n rivus describe job "$created" 2>&1 | sed -n '/Events:/,$p' | head -15
    [[ -n "$pod" ]] && kubectl -n rivus describe "$pod" 2>&1 | sed -n '/Events:/,$p' | head -15
    exit 1
fi
echo "    Pod running: $pod"
# --tail=-1 streams from the beginning. Detaching with Ctrl-C does NOT stop
# the Job — re-attach with: kubectl -n rivus logs -f $pod
kubectl -n rivus logs -f "$pod" --tail=-1 || true

echo ""
echo "==> Final status (snapshot at log-tail exit — Job may still be running)"
kubectl -n rivus get job "$created" -o wide
