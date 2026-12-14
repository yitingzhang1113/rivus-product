#!/usr/bin/env bash
# bootstrap.sh — run once after `terraform apply` to install K8s components.
# Usage: ./infra/scripts/bootstrap.sh [--dry-run]
#
# Required env vars for Rivus server deployment:
#   RIVUS_SERVER_IMAGE   — ECR URI for the rivus server image
#   ANTHROPIC_API_KEY    — Anthropic API key (written to K8s Secret)
set -euo pipefail

DRY_RUN="${1:-}"
K8S_DIR="$(cd "$(dirname "$0")/.." && pwd)/k8s"

# ---- resolve infra values (env-var-first, terraform fallback) ----
# If the caller (e.g. deploy.sh) already exported a value, use it and never
# touch terraform. Otherwise fall back to `terraform output` — but only when
# state is actually present, so this script works from any machine with
# kubectl/AWS access, not just the box that ran `terraform apply`.
TF_DIR="$(cd "$(dirname "$0")/../terraform" && pwd)"
_tf() { ( cd "$TF_DIR" && terraform output -raw "$1" 2>/dev/null ) || true; }
_has_tf_state=0
( cd "$TF_DIR" && terraform output >/dev/null 2>&1 ) && _has_tf_state=1

_resolve() { local var="$1" out="$2"; local cur="${!var:-}"; if [[ -n "$cur" ]]; then echo "$cur"; elif [[ $_has_tf_state == 1 ]]; then _tf "$out"; fi; }

CLUSTER_NAME="$(_resolve CLUSTER_NAME cluster_name)"
EFS_ID="$(_resolve EFS_ID efs_id)"
KARPENTER_NODE_ROLE="$(_resolve KARPENTER_NODE_ROLE karpenter_node_role_name)"
RIVUS_SERVER_ROLE="$(_resolve RIVUS_SERVER_ROLE_ARN rivus_server_role_arn)"
RIVUS_AGENT_ROLE="$(_resolve RIVUS_AGENT_ROLE_ARN rivus_agent_role_arn)"
RIVUS_S3_BUCKET="$(_resolve RIVUS_S3_BUCKET s3_bucket)"
AWS_REGION="$(_resolve AWS_REGION aws_region)"
: "${AWS_REGION:=us-east-1}"
: "${CLUSTER_NAME:=rivus}"

RIVUS_SERVER_IMAGE="${RIVUS_SERVER_IMAGE:-}"
ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-}"
# ACM certificate ARN for TLS on the NLB (required for HTTPS)
ACM_CERT_ARN="${ACM_CERT_ARN:-}"

echo "==> Cluster:       $CLUSTER_NAME"
echo "==> EFS ID:        $EFS_ID"
echo "==> S3 bucket:     $RIVUS_S3_BUCKET"
echo "==> Region:        $AWS_REGION"
echo "==> Server image:  ${RIVUS_SERVER_IMAGE:-<not set — deployment will be skipped>}"

# ---- configure kubectl ----
aws eks update-kubeconfig --region "$AWS_REGION" --name "$CLUSTER_NAME"

apply() {
    local file="$1"
    local rendered
    rendered=$(sed \
        -e "s|\${CLUSTER_NAME}|$CLUSTER_NAME|g" \
        -e "s|\${EFS_ID}|$EFS_ID|g" \
        -e "s|\${KARPENTER_NODE_ROLE}|$KARPENTER_NODE_ROLE|g" \
        -e "s|\${RIVUS_SERVER_ROLE_ARN}|$RIVUS_SERVER_ROLE|g" \
        -e "s|\${RIVUS_AGENT_ROLE_ARN}|$RIVUS_AGENT_ROLE|g" \
        -e "s|\${RIVUS_SERVER_IMAGE}|${RIVUS_SERVER_IMAGE}|g" \
        -e "s|\${RIVUS_S3_BUCKET}|${RIVUS_S3_BUCKET}|g" \
        -e "s|\${AWS_REGION}|${AWS_REGION}|g" \
        -e "s|\${ACM_CERT_ARN}|${ACM_CERT_ARN}|g" \
        "$file")
    if [[ "$DRY_RUN" == "--dry-run" ]]; then
        echo "--- DRY RUN: $file ---"
        echo "$rendered"
    else
        echo "==> Applying $file"
        echo "$rendered" | kubectl apply -f -
    fi
}

# ---- namespace ----
apply "$K8S_DIR/rivus/namespace.yaml"

# ---- gVisor RuntimeClass + DaemonSet ----
apply "$K8S_DIR/gvisor/runtimeclass.yaml"
apply "$K8S_DIR/gvisor/installer-daemonset.yaml"

# ---- EFS StorageClass + shared data PVC (dynamic provisioning via efs-sc) ----
apply "$K8S_DIR/efs/storageclass.yaml"
apply "$K8S_DIR/efs/shared-data-pvc.yaml"

# ---- Karpenter NodePool + EC2NodeClass ----
apply "$K8S_DIR/karpenter/ec2nodeclass.yaml"
apply "$K8S_DIR/karpenter/nodepool.yaml"

# ---- Rivus ServiceAccounts + RBAC ----
apply "$K8S_DIR/rivus/serviceaccounts.yaml"

# ---- Rivus server secrets (ANTHROPIC_API_KEY required) ----
if [[ -n "$ANTHROPIC_API_KEY" ]]; then
    if [[ "$DRY_RUN" == "--dry-run" ]]; then
        echo "--- DRY RUN: would create/update Secret rivus-server-secrets ---"
    else
        echo "==> Creating/updating Secret rivus-server-secrets"
        kubectl -n rivus create secret generic rivus-server-secrets \
            --from-literal=ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY" \
            --dry-run=client -o yaml | kubectl apply -f -
    fi
else
    echo "WARNING: ANTHROPIC_API_KEY not set — skipping rivus-server-secrets."
    echo "  Create it manually: kubectl -n rivus create secret generic rivus-server-secrets --from-literal=ANTHROPIC_API_KEY=<key>"
fi

# ---- campaign-worker: EFS PVC + Service + dispatcher Deployment ----
# PVC + Service apply unconditionally; the Deployment references
# ${RIVUS_SERVER_IMAGE} (same image as the server) and only schedules once set.
apply "$K8S_DIR/rivus/campaign-worker.yaml"

# ---- Rivus server Deployment + Service (only if image is set) ----
if [[ -n "$RIVUS_SERVER_IMAGE" ]]; then
    apply "$K8S_DIR/rivus/deployment.yaml"
    apply "$K8S_DIR/rivus/service.yaml"
else
    echo ""
    echo "NOTE: RIVUS_SERVER_IMAGE not set — skipping rivus server deployment."
    echo "  Build and push the rivus server image first, then re-run with:"
    echo "    RIVUS_SERVER_IMAGE=<ECR_URI>:latest ./bootstrap.sh"
fi

echo ""
echo "Bootstrap complete."
echo ""
echo "Next steps:"
echo "  1. Build + push rivus server image:"
echo "     docker build -f Dockerfile.rivus -t <ECR_SERVER_URI>:latest ."
echo "     docker push <ECR_SERVER_URI>:latest"
echo "  2. Re-run bootstrap with the server image:"
echo "     RIVUS_SERVER_IMAGE=<ECR_SERVER_URI>:latest \\"
echo "     ANTHROPIC_API_KEY=\$ANTHROPIC_API_KEY \\"
echo "     ./bootstrap.sh"
