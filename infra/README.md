See [docs/infra/deployment-flow.md](../docs/infra/deployment-flow.md) for how
the AWS and GCP Make targets bind image builds to Terraform plans/applies.

# Rivus Infrastructure

Cloud infrastructure for Rivus. The active AWS path is Batch-first by default:
the Rivus server can run locally while AWS Batch executes compute jobs. AWS
staging can also deploy the public ECS Express server, UI, and agent worker
through Terraform. The shared GCP runtime root owns the Cloud Run production and
staging services.

## Directory layout

```
infra/
  scripts/
    bootstrap.sh        # K8s stack install — run once after terraform apply
    seed-secrets.sh     # Seed AWS Secrets Manager from ~/.env — run once per env
    seed-bar-cache.sh   # Apply bar-cache seed Job — warms EFS from public exchange APIs
  k8s/
    rivus/              # Namespace, ServiceAccounts, Deployment, Service
    karpenter/          # NodePool + EC2NodeClass for agent pod autoscaling
    gvisor/             # RuntimeClass + installer DaemonSet
    efs/                # StorageClass + shared bar-cache PV/PVC
    seed/               # bar-cache-seed-job.yaml (one-shot warm-up Job)
  aws/prod/             # Production/shared AWS Batch, IAM, DynamoDB, EFS, S3, optional extras
  aws/modules/          # Reusable AWS Terraform modules
  aws/staging/          # Thin AWS staging root with rivus-staging resource names
  gcp/rivus-runtime/    # Shared GCP Cloud Run production and staging services
```

## One-time state migration after the root rename

These roots use local Terraform working directories/state unless an operator has
configured a remote backend. Before the first plan/apply from a checkout that
contains this layout, move any existing gitignored local state and provider
metadata from the old roots:

```bash
mv infra/terraform/.terraform infra/aws/prod/.terraform
mv infra/terraform/terraform.tfstate* infra/aws/prod/
mv infra/terraform-staging/.terraform infra/aws/staging/.terraform
mv infra/terraform-staging/terraform.tfstate* infra/aws/staging/
mv infra/gcp/preflight/.terraform infra/gcp/rivus-runtime/.terraform
mv infra/gcp/preflight/terraform.tfstate* infra/gcp/rivus-runtime/
```

Skip any command whose source path does not exist. If a backend is configured,
run `terraform -chdir=<new-root> init -reconfigure` and confirm the selected
workspace/state before planning. Do not apply from a new root until the plan is
reading the expected existing resources.

## Cross-cloud staging

Use the top-level staging targets when you want the current checkout deployed to
both public staging clouds:

```bash
make staging-deploy
make staging-deploy-plan
make staging-deploy-apply
make staging-upgrade-images
```

`staging-deploy` is the one-command apply path. It builds and pushes the
staging release images before Terraform applies either cloud. AWS staging builds
server and UI images; GCP staging builds server and agent-worker images and
preserves the deployed UI image unless `GCP_STAGING_UI_IMAGE` is provided.
Because it runs Terraform, it can deploy pending infra changes in the staging
roots as well as image changes. Use `staging-deploy-plan` first to review that
diff.

`staging-upgrade-images` only builds and pushes the staging images and refreshes
the generated image tfvars. It does not run Terraform, update Terraform state,
or roll the live services by itself.

## AWS Batch-first staging

Use staging when you need to validate Batch job infrastructure or deploy a
public AWS staging backend before production:

```bash
make aws-staging-init
make aws-staging-infra-plan
make aws-staging-plan
make aws-staging-apply
make aws-staging-upgrade-images
```

The full staging targets build `Dockerfile.batch` and `Dockerfile.rivus-ui` as
linux/amd64, push both images to ECR, write
`infra/aws/staging/rivus_image.auto.tfvars` and
`infra/aws/staging/rivus_ui_image.auto.tfvars`, and then run Terraform in
`infra/aws/staging/`. The infra-only staging targets do not rebuild images
or enable hosted services. The full apply path enables ECS Express server, UI,
and agent worker services and prints all three URLs.
`aws-staging-upgrade-images` performs only the image build/push and generated
tfvars update steps.

Terraform owns staging runtime environment values via the
`rivus_runtime_environment` output. Use `service_secrets` in the staging tfvars
for secret-backed ECS Express env vars such as `RIVUS_SERVER_SECRET` and
`RIVUS_INTERNAL_SERVICE_TOKEN`; do not add a committed `rivus.env.staging` source
of truth. The generated image tfvars are local deployment artifacts and must not
be committed.

## GCP staging

Use the GCP staging targets when you need only the GCP side:

```bash
GCP_PROJECT=<project> GCP_REGION=us-central1 make gcp-auth
make gcp-staging-plan
make gcp-staging-apply
make gcp-staging-upgrade-images
```

`gcp-staging-plan` and `gcp-staging-apply` delegate to the targeted GCP staging
release path. They build `Dockerfile.rivus` and `Dockerfile.agent-worker` as
linux/amd64 images, preserve the deployed staging UI image unless
`GCP_STAGING_UI_IMAGE` is provided, and target only staging Cloud Run resources.
`gcp-staging-upgrade-images` performs only image build/push and writes:

```text
infra/gcp/rivus-runtime/rivus_staging_images.tfvars
```

That generated file contains the exact `rivus_image_uri`,
`rivus_ui_image_uri`, `agent_worker_image_uri`, `release_id`, and `git_sha`
used by Terraform. It is gitignored and must stay uncommitted. Do not deploy GCP
staging releases with raw `gcloud run services update`; it can roll a single
service onto an old tag without updating the rest of the staging image set or
Terraform state. `gcp-staging-upgrade-images` does not run Terraform.

## Bootstrap order

### 1. Provision infrastructure

For AWS Batch, prefer the Make targets above. Raw `terraform apply` examples
below are retained for the older EKS/Kubernetes notes and should not be used for
the Batch-first staging path.

```bash
cd infra/aws/prod
terraform init
terraform apply
```

Creates: VPC, EKS cluster (1.32), managed node group, IAM roles (IRSA), DynamoDB table `rivus-store`, EFS, S3 bucket, Secrets Manager placeholders.

### 2. Seed secrets

```bash
./infra/scripts/seed-secrets.sh [--env-file ~/.env] [--dry-run] [--region us-east-1] [--provider aws|gcp|both]
```

Reads `~/.env`, maps known env vars to the same logical contract used by
`rivus/secrets_loader.py`, and pushes provider-specific physical names:

- AWS: `rivus/prod/<group>`
- GCP: `rivus-prod-<group>`

| Env var examples | Logical secret | Stored fields |
|------------------|----------------|---------------|
| `ANTHROPIC_API_KEY` | `rivus/prod/anthropic` | `api_key` |
| `ROBINHOOD_USERNAME`, `ROBINHOOD_PASSWORD` | `rivus/prod/robinhood` | `username`, `password` |
| `COINBASE_API_KEY`, `COINBASE_API_SECRET` | `rivus/prod/coinbase` | `api_key`, `api_secret` |
| `OKX_API_KEY`, `OKX_SECRET_KEY`, `OKX_PASSPHRASE` | `rivus/prod/okx` | `api_key`, `secret_key`, `passphrase` |
| `POLY_*` / `POLYMARKET_*` | `rivus/prod/polymarket` | `api_key`, `secret`, `passphrase`, `private_key`, `funder_address` |
| `KALSHI_API_KEY`, `KALSHI_PRIVATE_KEY_PEM` | `rivus/prod/kalshi` | `api_key`, `private_key_pem` |
| `RIVUS_SMTP_*` / `SMTP_*` | `rivus/prod/smtp` | `host`, `port`, `user`, `password`, `from` |
| `RIVUS_ADMIN_TOKEN`, `RIVUS_SERVER_SECRET` | `rivus/prod/rivus` | `admin_token`, `server_secret` |
| `POSTGRES_DSN` | `rivus/prod/postgres_dsn` | plain string |

Secrets are staged through temporary `0600` payload files so values are not
printed or passed directly in command-line arguments.

### 3. Install K8s stack

```bash
# Prefer @sha256 digest refs over :latest (see "Deploy by digest" in step 4).
RIVUS_SERVER_IMAGE=<ECR_URI>@sha256:<digest> \
ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY \
./infra/scripts/bootstrap.sh
```

Installs in order: namespace → gVisor → EFS StorageClass → Karpenter NodePool/EC2NodeClass → ServiceAccounts → k8s Secret → Deployment + Service.

Pass `--dry-run` to preview rendered manifests without applying.

### 4. Build and push images

```bash
# Rivus server — builds linux/amd64, tags with the git short SHA + :latest,
# and prints an immutable @sha256 digest reference to deploy with.
./scripts/build-push-rivus.sh            # add --deploy to also roll the live pod
```

**Deploy by digest, not `:latest`.** `kubectl rollout restart` does NOT reliably
re-pull a mutable `:latest` tag — even with `imagePullPolicy: Always`, the node
can keep serving the `:latest` it already cached (this bit us in the May-25
rollout: a fresh build wasn't picked up until the Deployment was pinned to the
`@sha256` digest). `build-push-rivus.sh` prints the digest and the exact
`kubectl set image deployment/rivus-server rivus=<repo>@sha256:…` command — use
that (or pass `--deploy`). Set `RIVUS_SERVER_IMAGE` to the digest reference when
running `bootstrap.sh` for the same reason.

### 5. (Optional) Warm the bar-cache EFS volume

A freshly-provisioned EFS volume is empty, so the first backtest of any
(instrument, frequency, year range) tuple fetches bars from the configured
public exchange API and populates the tiered cache (yearly Feather → monthly
Feather → daily Parquet under `/data/bar/`). For pre-warming a defined universe — useful right
after EFS creation or whenever you widen the instrument set — run the one-shot
seed Job:

```bash
# 1. Build and push the bar-seed image (one-time per release).
./scripts/build-push-bar-seed.sh                  # publishes :latest

# 2. Apply the Job. Wraps kubectl create + log tail + final status.
BAR_SEED_IMAGE=<ECR_URI>:latest \
BAR_SEED_COINS=BTC,ETH,SOL \
BAR_SEED_EXCHANGE=okx \
BAR_SEED_FREQS=15m,1h \
BAR_SEED_START=2024-01-01 \
./infra/scripts/seed-bar-cache.sh

# Binance USD-M futures:
BAR_SEED_IMAGE=<ECR_URI>:latest \
BAR_SEED_COINS=BTC,ETH,SOL \
BAR_SEED_EXCHANGE=binance \
BAR_SEED_BINANCE_MARKET=um \
BAR_SEED_FREQS=15m,1h \
BAR_SEED_START=2024-01-01 \
./infra/scripts/seed-bar-cache.sh

# Preview the rendered manifest without applying:
BAR_SEED_IMAGE=<ECR_URI>:latest ./infra/scripts/seed-bar-cache.sh --dry-run
```

Idempotent: `scripts/warm_cache.py` passes `use_cache=True`, so re-running only
fetches the (instrument, freq, range) tuples that are missing on EFS. Default
runtime for the full 22-coin × 2-freq universe at `--delay 30` is ~10–12 hours.

The Job uses the same `rivus-shared-data` PVC the server pod mounts, so as soon
as it finishes, every subsequent backtest in any rivus pod hits the warm cache.

**Run before live traffic.** Both the seed Job and the rivus-server pod mount
the EFS volume `ReadWriteMany`. During seeding, `consolidate_large_parquet`
rewrites yearly/monthly `*.feather` files in place; a concurrent backtest
opening the same file mid-write will see a partial read and fall back to the
configured exchange API for that run. Safe to re-run later for new
instruments or extended date ranges, but expect transient cache-miss errors in
server logs if you do it while user traffic is active.

## Karpenter node autoscaling

Karpenter provisions right-sized EC2 nodes just-in-time and removes them when idle (both pools scale from zero):

- **`agent-pool`** — gVisor (`runsc`) agent sessions on EFS-backed PVCs; `c6i/m6i/t3`; idle nodes consolidate after 30 minutes.
- **`compute-pool`** — ephemeral batch jobs (backtest / ml_train / autoresearch / tune / backfill) dispatched by `campaign-worker` as K8s Jobs; `c5/m5`, spot-first; consolidates after 5 minutes.

**Full reference — provisioning loop, NodePool/EC2NodeClass tables, the required controller IAM + EC2 Spot SLR + EKS access entry, and troubleshooting: [`infra/karpenter.md`](karpenter.md).**

Allowed instance types: `c6i.large`, `c6i.xlarge`, `m6i.large`, `t3.large`, `t3.xlarge` (spot first).

## AWS profile

Scripts default to `AWS_PROFILE=admin`. Override with `export AWS_PROFILE=<profile>` before running.
