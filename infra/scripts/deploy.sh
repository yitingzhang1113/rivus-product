#!/usr/bin/env bash
# deploy.sh — one-click Rivus deploy to the existing EKS cluster.
#
# Builds + pushes the rivus-server image, resolves infra values (terraform
# output OR live-cluster/AWS discovery), runs bootstrap.sh to apply all K8s
# manifests (namespace, gVisor, EFS, Karpenter pools, RBAC, campaign-worker,
# server), then rolls the deployments and verifies rollout + worker health.
#
# Idempotent: safe to re-run. Only the image tag changes per run.
#
# Usage:
#   ./infra/scripts/deploy.sh [options]
#
# Options:
#   --profile <name>    AWS profile (default: $AWS_PROFILE or "admin")
#   --region <region>   AWS region (default: us-east-1)
#   --cluster <name>    EKS cluster name (default: rivus)
#   --tag <tag>         Image tag (default: git short SHA; also tags :latest)
#   --skip-images       Skip docker build/push; reuse the current :latest
#   --skip-terraform    Never call terraform (force live-cluster/AWS discovery)
#   --dry-run           Print every action + rendered manifests; change nothing
#   -h, --help          Show this help
#
# Prereqs: aws CLI, kubectl, docker (with buildx) on PATH; an admin-capable AWS
# profile; the EKS cluster + ECR repos already provisioned (terraform apply).
set -euo pipefail

# --------------------------------------------------------------------------- #
# args
# --------------------------------------------------------------------------- #
AWS_PROFILE_ARG="${AWS_PROFILE:-admin}"
REGION="us-east-1"
CLUSTER="rivus"
TAG=""
SKIP_IMAGES=0
SKIP_TERRAFORM=0
DRY_RUN=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --profile) AWS_PROFILE_ARG="$2"; shift 2 ;;
        --region) REGION="$2"; shift 2 ;;
        --cluster) CLUSTER="$2"; shift 2 ;;
        --tag) TAG="$2"; shift 2 ;;
        --skip-images) SKIP_IMAGES=1; shift ;;
        --skip-terraform) SKIP_TERRAFORM=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) sed -n '2,40p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
export AWS_PROFILE="$AWS_PROFILE_ARG"

say()  { echo -e "\033[1;36m==>\033[0m $*"; }
warn() { echo -e "\033[1;33mWARN:\033[0m $*" >&2; }
die()  { echo -e "\033[1;31mERROR:\033[0m $*" >&2; exit 1; }
run()  { if [[ $DRY_RUN == 1 ]]; then echo "DRY-RUN: $*"; else eval "$*"; fi; }

# --------------------------------------------------------------------------- #
# preflight
# --------------------------------------------------------------------------- #
say "Preflight checks"
for t in aws kubectl docker; do
    command -v "$t" >/dev/null 2>&1 || die "$t not found on PATH"
done
ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text 2>/dev/null)" \
    || die "AWS auth failed for profile '$AWS_PROFILE'. Run: aws sso login --profile $AWS_PROFILE"
say "AWS account: $ACCOUNT_ID  profile: $AWS_PROFILE  region: $REGION  cluster: $CLUSTER"

ECR="$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com"
SERVER_REPO="$ECR/rivus-server"

if [[ -z "$TAG" ]]; then
    TAG="$(cd "$REPO_ROOT" && git rev-parse --short HEAD 2>/dev/null || echo latest)"
fi
SERVER_IMAGE="$SERVER_REPO:$TAG"

# --------------------------------------------------------------------------- #
# kubeconfig
# --------------------------------------------------------------------------- #
say "Configuring kubectl for cluster '$CLUSTER'"
run "aws eks update-kubeconfig --region '$REGION' --name '$CLUSTER' >/dev/null"

# --------------------------------------------------------------------------- #
# resolve infra values — terraform output first, else discover from cluster/AWS
# --------------------------------------------------------------------------- #
say "Resolving infra values"
TF_DIR="$REPO_ROOT/infra/aws/prod"
has_tf=0
if [[ $SKIP_TERRAFORM == 0 ]] && ( cd "$TF_DIR" && terraform output >/dev/null 2>&1 ); then
    has_tf=1
    say "  terraform state present — using terraform outputs"
fi
tf() { [[ $has_tf == 1 ]] && ( cd "$TF_DIR" && terraform output -raw "$1" 2>/dev/null ) || true; }

# kubectl-based discovery helpers (read what's already applied on the cluster).
k_sa_role()  { kubectl -n rivus get sa "$1" -o jsonpath='{.metadata.annotations.eks\.amazonaws\.com/role-arn}' 2>/dev/null || true; }
k_srv_env()  { kubectl -n rivus get deploy rivus-server -o jsonpath="{.spec.template.spec.containers[0].env[?(@.name=='$1')].value}" 2>/dev/null || true; }

RIVUS_SERVER_ROLE_ARN="$(tf rivus_server_role_arn)"; : "${RIVUS_SERVER_ROLE_ARN:=$(k_sa_role rivus-server)}"
RIVUS_AGENT_ROLE_ARN="$(tf rivus_agent_role_arn)"; : "${RIVUS_AGENT_ROLE_ARN:=$(k_sa_role rivus-agent)}"
RIVUS_S3_BUCKET="$(tf s3_bucket)"; : "${RIVUS_S3_BUCKET:=$(k_srv_env RIVUS_S3_BUCKET)}"
KARPENTER_NODE_ROLE="$(tf karpenter_node_role_name)"
EFS_ID="$(tf efs_id)"
if [[ -z "$EFS_ID" ]]; then
    EFS_ID="$(aws efs describe-file-systems --query 'FileSystems[0].FileSystemId' --output text 2>/dev/null || true)"
    [[ "$EFS_ID" == "None" ]] && EFS_ID=""
fi
if [[ -z "$KARPENTER_NODE_ROLE" ]]; then
    KARPENTER_NODE_ROLE="$(kubectl get ec2nodeclass agent-nodes -o jsonpath='{.spec.role}' 2>/dev/null || true)"
fi

# Required for the manifests that reference them.
[[ -n "$RIVUS_SERVER_ROLE_ARN" ]] || die "could not resolve RIVUS_SERVER_ROLE_ARN (terraform or SA annotation)"
[[ -n "$RIVUS_AGENT_ROLE_ARN"  ]] || die "could not resolve RIVUS_AGENT_ROLE_ARN (terraform or SA annotation)"
[[ -n "$RIVUS_S3_BUCKET"       ]] || die "could not resolve RIVUS_S3_BUCKET (terraform or server env)"

say "  server role: $RIVUS_SERVER_ROLE_ARN"
say "  agent role:  $RIVUS_AGENT_ROLE_ARN"
say "  s3 bucket:   $RIVUS_S3_BUCKET"
say "  efs id:      ${EFS_ID:-<none>}"
say "  karpenter node role: ${KARPENTER_NODE_ROLE:-<none>}"
say "  image:       $SERVER_IMAGE"

# --------------------------------------------------------------------------- #
# build + push image
# --------------------------------------------------------------------------- #
if [[ $SKIP_IMAGES == 1 ]]; then
    warn "--skip-images: reusing existing $SERVER_REPO:latest (tag $TAG NOT built)"
    SERVER_IMAGE="$SERVER_REPO:latest"
else
    say "Building + pushing rivus-server image (linux/amd64)"
    run "aws ecr get-login-password --region '$REGION' | docker login --username AWS --password-stdin '$ECR'"
    run "docker buildx build --platform linux/amd64 -f '$REPO_ROOT/Dockerfile.rivus' -t '$SERVER_IMAGE' -t '$SERVER_REPO:latest' '$REPO_ROOT' --push"
fi

# --------------------------------------------------------------------------- #
# apply manifests via bootstrap.sh (env-var-first; no terraform needed)
# --------------------------------------------------------------------------- #
say "Applying K8s manifests via bootstrap.sh"
BOOTSTRAP_ENV=(
    "CLUSTER_NAME=$CLUSTER"
    "AWS_REGION=$REGION"
    "EFS_ID=$EFS_ID"
    "KARPENTER_NODE_ROLE=$KARPENTER_NODE_ROLE"
    "RIVUS_SERVER_ROLE_ARN=$RIVUS_SERVER_ROLE_ARN"
    "RIVUS_AGENT_ROLE_ARN=$RIVUS_AGENT_ROLE_ARN"
    "RIVUS_S3_BUCKET=$RIVUS_S3_BUCKET"
    "RIVUS_SERVER_IMAGE=$SERVER_IMAGE"
)
if [[ $DRY_RUN == 1 ]]; then
    run "env ${BOOTSTRAP_ENV[*]} bash '$SCRIPT_DIR/bootstrap.sh' --dry-run"
else
    env "${BOOTSTRAP_ENV[@]}" bash "$SCRIPT_DIR/bootstrap.sh"
fi

# --------------------------------------------------------------------------- #
# roll deployments + verify
# --------------------------------------------------------------------------- #
say "Rolling deployments"
run "kubectl -n rivus set image deploy/rivus-server rivus='$SERVER_IMAGE'"
run "kubectl -n rivus set image deploy/campaign-worker campaign-worker='$SERVER_IMAGE'"
run "kubectl -n rivus rollout status deploy/rivus-server --timeout=300s"
run "kubectl -n rivus rollout status deploy/campaign-worker --timeout=300s"

if [[ $DRY_RUN == 0 ]]; then
    say "Verifying campaign-worker /health"
    # Hit the worker's health endpoint from inside the cluster. The rivus
    # namespace enforces PodSecurity "restricted", so the probe pod must carry a
    # compliant securityContext or admission rejects it (silent no-op otherwise).
    hc_overrides='{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":65534,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"rivus-deploy-healthcheck","image":"curlimages/curl:8.10.1","command":["curl","-fsS","--max-time","10","http://campaign-worker:8001/health"],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]},"seccompProfile":{"type":"RuntimeDefault"}}}]}}'
    if kubectl -n rivus run rivus-deploy-healthcheck --rm -i --restart=Never \
        --image=curlimages/curl:8.10.1 --quiet \
        --overrides="$hc_overrides" 2>/dev/null; then
        echo
        say "campaign-worker is healthy."
    else
        warn "campaign-worker /health check did not return OK — inspect: kubectl -n rivus logs deploy/campaign-worker"
    fi
fi

say "Deploy complete."
echo "  Server image : $SERVER_IMAGE"
echo "  Server URL   : $(kubectl -n rivus get svc rivus-server -o jsonpath='{.status.loadBalancer.ingress[0].hostname}' 2>/dev/null || echo '<pending>')"
echo "  Worker       : http://campaign-worker:8001 (in-cluster)"
echo "  Compute jobs : dispatched as K8s Jobs on the compute-pool (Karpenter scale-from-0)"
