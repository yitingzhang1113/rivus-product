# Rivus GCP Infrastructure

Terraform root that provisions the shared GCP runtime for Rivus research and
Preflight:

- **Cloud SQL** (Postgres 15) instance `rivus-evalos-db` (deletion-protected)
- **Cloud Run** service `rivus-server` (runs the Rivus image from Artifact Registry)
- **Cloud Run** services for the agent worker and compute worker
- **Artifact Registry** Docker repo `rivus`
- **GCS bucket** `rivus-market-data` (versioned) for market data
- **Service accounts** `rivus-workflows-sa` and `rivus-batch-sa` with their IAM bindings
- **Cloud Workflows** definitions such as Preflight `preflight-run` and campaign
  `campaign-loop`

This root has its **own Terraform state** and is independent of the AWS stack in
`infra/aws/prod/`. Nothing here touches AWS resources.

## Prerequisites

- Terraform `>= 1.5`
- `gcloud` CLI authenticated once through the repo helper:

  ```bash
  GCP_PROJECT=<project> GCP_REGION=us-central1 make gcp-auth
  ```

  The helper configures a named Cloud SDK profile, Application Default
  Credentials, the ADC quota project, and Docker auth for Artifact Registry.
  After that, Makefile targets and GCP scripts validate and refresh credentials
  non-interactively.

- The following GCP APIs enabled in the target project: Cloud SQL Admin,
  Cloud Run, Artifact Registry, Cloud Storage, IAM, and Cloud Workflows.

## Variables

| Variable                 | Required | Default       | Description                                            |
|--------------------------|----------|---------------|--------------------------------------------------------|
| `project_id`             | yes      | —             | GCP project ID hosting the stack                       |
| `region`                 | no       | `us-central1` | Region for all regional resources                      |
| `rivus_image_uri`        | yes      | —             | Rivus server Cloud Run image URI from Artifact Registry |
| `rivus_ui_image_uri`     | yes      | —             | Rivus UI Cloud Run image URI from Artifact Registry     |
| `agent_worker_image_uri` | yes      | —             | Agent worker Cloud Run image URI from Artifact Registry |
| `release_id`             | yes      | —             | Immutable release identifier for runtime metadata       |
| `git_sha`                | yes      | —             | Git SHA used to build release artifacts                 |
| `rivus_s3_bucket`        | yes      | —             | AWS S3 artifact bucket for shared S3-only Rivus stores  |
| `db_tier`                | no       | `db-g1-small` | Cloud SQL machine tier                                 |
| `worktree_filestore_enabled` | no   | `false`       | Create and mount a Filestore NFS share for agent-worker worktrees |
| `worktree_filestore_tier` | no      | `BASIC_HDD`   | Filestore tier for the shared worktree mount            |
| `worktree_filestore_capacity_gb` | no | `1024`     | Filestore capacity in GiB. Basic HDD starts at 1 TiB outside GKE CSI |
| `worktree_filestore_location` | no  | `us-central1-a` | Zone for the Filestore instance                       |
| `worktree_filestore_network` | no   | `default`     | VPC network used by Filestore and Cloud Run Direct VPC egress |
| `worktree_mount_path`    | no       | `/mnt/rivus-worktrees` | Container path for the Filestore mount          |
| `worktree_bootstrap_nonce` | no     | `1`           | Bump to force an on-demand re-run of the worktree share chown job |

Pass them via the root's `terraform.tfvars` file or explicit `-var` flags.

## Apply flow

```bash
make gcp-server-plan    # read-only preview for the full runtime root
make gcp-server-apply   # apply the full runtime root
make gcp-agent-worker-plan   # build + push worker image, then targeted preview
make gcp-agent-worker-apply  # build + push worker image, then targeted apply
make gcp-compute-worker-plan # build + push compute image, then targeted preview
make gcp-compute-worker-apply # build + push compute image, then targeted apply
```

`gcp-server-plan` and `gcp-server-apply` run Terraform against the full runtime
root using the checked-in or operator-supplied image variables. Because the
compute worker is part of this root, those targets also pass an explicit
`compute_worker_image_uri`; Terraform has no `:latest` fallback for it.
There is currently no `gcp-server-build` Makefile target; build and publish the
server/UI images through the release path, then pass their immutable image URIs
through `terraform.tfvars` or `GCP_RUNTIME_TF_ARGS`.

`gcp-agent-worker-plan` and `gcp-agent-worker-apply` build and push
`Dockerfile.agent-worker` as a linux/amd64 image tagged with `AGENT_WORKER_TAG`
(the current git SHA by default). They pass that SHA-tagged image as
`agent_worker_image_uri`, stamp the worker revision with
`AGENT_WORKER_RELEASE_ID` / `AGENT_WORKER_GIT_SHA`, and add Terraform targets
for only the production agent worker Cloud Run service and its invoker IAM
binding. A worker rollout therefore does not also roll the server or UI services
onto stale `:latest` placeholders.

`gcp-compute-worker-plan` and `gcp-compute-worker-apply` build and push
`Dockerfile.batch` as a linux/amd64 image tagged with `COMPUTE_WORKER_TAG`
(the current git SHA by default). They pass that image as
`compute_worker_image_uri`, stamp the revision with
`COMPUTE_WORKER_RELEASE_ID` / `COMPUTE_WORKER_GIT_SHA`, and target only the
production compute-worker Cloud Run service plus its invoker IAM bindings.

Pass variables through `GCP_RUNTIME_TF_ARGS`, e.g.:

```bash
make gcp-server-plan GCP_RUNTIME_TF_ARGS='-var project_id=my-proj \
  -var rivus_image_uri=us-central1-docker.pkg.dev/my-proj/rivus/rivus-server:latest'
```

Or run Terraform directly:

```bash
terraform -chdir=infra/gcp/rivus-runtime plan
terraform -chdir=infra/gcp/rivus-runtime apply
```

## Agent worker worktrees

The agent worker requires `RIVUS_WORKTREE_ROOT`. With
`worktree_filestore_enabled=false`, Terraform points it at
`/tmp/rivus-user-worktrees`; `rivus.user_worktree` creates that directory at
startup so fresh Cloud Run instances survive missing-directory bootstraps.

For long-running alpha campaigns that need worktrees to survive Cloud Run
instance replacement and be shared across agent-worker instances, enable the
Filestore mount:

```hcl
worktree_filestore_enabled     = true
worktree_filestore_tier        = "BASIC_HDD"
worktree_filestore_capacity_gb = 1024
worktree_filestore_location    = "us-central1-a"
worktree_filestore_network     = "default"
worktree_mount_path            = "/mnt/rivus-worktrees"
```

When enabled, Terraform creates a Filestore NFS share named `worktrees`, mounts
it into both agent-worker Cloud Run services, enables Direct VPC egress for
private NFS traffic, and changes `RIVUS_WORKTREE_ROOT` to
`/mnt/rivus-worktrees`. Do a cost check before enabling it: Google lists a 1 TiB
Basic HDD example at `$327.68`/month on the Filestore pricing page.

### Share root permissions (uid 1000 bootstrap)

Filestore creates the `worktrees` export root as `root:root 0755`, but the agent
worker containers run as `USER rivus` (uid 1000, see `Dockerfile.agent-worker`).
At runtime `rivus.user_workspace.provision_user_workspace()` does
`mkdir(<root>/<uid>)`, which against a root-owned root fails with
`PermissionError [Errno 13]` — this broke `start_autoresearch` on 2026-06-24.

So, when `worktree_filestore_enabled = true`, Terraform also creates a one-shot
Cloud Run job `rivus-worktree-bootstrap` (`worktree_storage.tf`) that runs as
root (the busybox image's default user), mounts the same share, and
`chown 1000:1000` + `chmod 0775` the export root. Filestore does not root-squash,
so the root NFS client may chown the export root. The job is **not** an init step
inside the agent worker (the worker is non-root and cannot chown its own mount) —
it is a separate privileged one-shot on a dedicated zero-IAM service account
(`rivus-worktree-bootstrap-sa`).

Execution is declarative via the google-beta provider's `run_execution_token`:
Terraform blocks until the execution **completes successfully**, so a failed
chown fails the apply loudly. The token is keyed on the live Filestore IP plus
`var.worktree_bootstrap_nonce`, so:

- a **Filestore recreate** (new server IP) re-runs the bootstrap automatically on
  the next apply — surviving the exact failure mode the earlier manual one-time
  root job did not, and
- an operator can force an on-demand re-run with
  `-var worktree_bootstrap_nonce=<new value>` without touching anything else.

The chown/chmod is idempotent. `google-beta` is pinned to the same `~> 5.0`
family as `google` and is used **only** by this job: the GA google provider at
this version does not expose NFS volumes or `run_execution_token` on
`google_cloud_run_v2_job`.

Verify the resulting ownership from the job logs (the job prints `ls -ld` of the
root), or directly against the live mount with a uid-1000 `mkdir` probe:

```bash
gcloud run jobs execute rivus-worktree-bootstrap --region "$GCP_REGION" --wait
gcloud run jobs executions logs read \
  "$(gcloud run jobs executions list --job rivus-worktree-bootstrap \
      --region "$GCP_REGION" --limit 1 --format='value(name)')" \
  --region "$GCP_REGION"   # expect: drwxrwxr-x ... 1000 1000 /mnt/rivus-worktrees
```

## Runtime paths

This Terraform root is the shared GCP runtime stack for Rivus research services.
It provisions both production and staging Cloud Run services plus the Preflight
control-plane resources.

Do not infer that all research jobs execute through the Preflight
`preflight-run` workflow:

- Alpha-mining and ML-research campaigns use the campaign runtime. In GCP cloud
  mode, `campaign-loop` orchestrates one campaign iteration by calling the agent
  worker, dispatching compute, waiting for compute completion, and asking the
  Rivus server whether to stop or spawn the next loop.
- Preflight `preflight-run` is the evaluator admission/execution workflow. It
  expects registered artifacts, evaluator specs, data partitions, idempotency
  keys, and workspace leases, then creates Cloud Batch evaluator jobs.

See `docs/infra/campaign-drivers.md` for the campaign/preflight boundary.

For staging incident checks, including slow UI loads, failed campaign launches,
and chat sessions that do not attach, use
`docs/infra/gcp-staging-logs.md`.

## Agent worker scaling

The GCP agent worker stays budget friendly by keeping `min_instance_count = 0`,
`cpu = "1"`, and `memory = "2Gi"`. It scales horizontally to at most three Cloud
Run instances, which is enough to let unrelated chat sessions spread out without
paying for always-on capacity or a multi-process Python refactor.

Cloud Run session affinity is enabled for the worker. The Rivus server captures
the worker affinity cookie when it creates an agent session and replays it on
that session's `/alive`, `/messages`, and delete calls, so the worker's
in-memory session state keeps landing on the same instance. Raising CPU alone is
not expected to speed up one agent turn because the worker runs one Python
process per instance.

## Cloud Run environment variables

Cloud Run wires the following env vars (placeholders are empty until populated
with real values via a follow-up apply or out-of-band configuration):

| Env var                  | Source / meaning                                      |
|--------------------------|-------------------------------------------------------|
| `WORKER_BACKEND`         | Selects the compute backend, for example `gcp_batch` for Preflight Batch dispatch |
| `GCP_PROJECT_ID`         | Project ID (`var.project_id`)                         |
| `GCP_LOCATION`           | Region (`var.region`)                                 |
| `GOOGLE_GENAI_USE_VERTEXAI` | Forces Google ADK to use Vertex AI instead of API-key mode |
| `GOOGLE_CLOUD_PROJECT`   | Project ID consumed by Google ADK / Vertex AI         |
| `GOOGLE_CLOUD_LOCATION`  | Region consumed by Google ADK / Vertex AI             |
| `RIVUS_GOOGLE_ADK_MODEL` | Google ADK campaign model (`gemini-2.5-pro`)          |
| `RIVUS_AGENT_RUNTIME_BACKEND` | Selects the default Google ADK agent runtime backend |
| `RIVUS_SERVER_SECRET`    | Plain Secret Manager secret `rivus-server-secret` for durable worker auth |
| `AWS_ACCESS_KEY_ID`      | Secret Manager ref `rivus-aws-access-key-id` for DynamoDB signal reads |
| `AWS_SECRET_ACCESS_KEY`  | Secret Manager ref `rivus-aws-secret-access-key` for DynamoDB signal reads |
| `S3_BUCKET`              | Explicit AWS artifact bucket for S3-only artifact helpers |
| `RIVUS_S3_BUCKET`        | Same explicit AWS artifact bucket for legacy helper compatibility |
| `GCP_PREFLIGHT_WORKFLOW_ID` | Preflight Cloud Workflows workflow id (`preflight-run`) |
| `GCP_CAMPAIGN_WORKFLOW_ID` | Campaign Cloud Workflows workflow id (`campaign-loop`) |
| `PREFLIGHT_CALLBACK_URL` | Callback URL for Preflight workflow events            |
| `RIVUS_CLOUD_CALLBACK_URL` | Optional callback URL for campaign workflow events   |
| `POSTGRES_DSN`             | Postgres DSN for the Cloud SQL instance (placeholder) |
| `GCP_PREFLIGHT_DATA_BUCKET` | Market-data GCS bucket name                        |
| `GCP_PREFLIGHT_JOB_IMAGE` | Image used for Preflight Batch jobs                  |
| `GCP_WORKFLOWS_SA_EMAIL` | Workflows service-account email                       |

### Compute worker contract

`rivus-compute-worker` and `rivus-compute-worker-staging` are owned by this
Terraform root. Keep their Cloud Run config aligned with the server/agent
worker contract here:

- `S3_BUCKET` and `RIVUS_S3_BUCKET` must point to `rivus_s3_bucket`, not the GCS
  market-data bucket. Cached bars on GCP read from the `GCP_PREFLIGHT_DATA_BUCKET`
  mount at `RIVUS_DATA_ROOT/bar`.
- `GCP_PREFLIGHT_DATA_BUCKET` must be declared in Terraform from the GCS
  market-data bucket (`google_storage_bucket.market_data.name` in production,
  `var.gcs_bucket_name` in staging) so it cannot drift from the bucket config.
- `compute_worker_image_uri` is required. Full-root, staging, and targeted
  compute-worker applies must pass an immutable image URI rather than relying on
  an implicit tag.
- `RIVUS_DYNAMO_TABLE` must point to `rivus-store` by default; the compute-eval dispatch
  path still reconstructs its eval job store from DynamoDB even when the GCP app
  store is `postgres`.
- `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` must be Secret Manager-backed
  env vars so DynamoDB/S3-backed stores can be read from GCP.
- CPU must be always allocated when it runs the `local` worker backend, because
  compute evals are launched in a background thread after the dispatch request
  returns.

## Outputs

| Output                      | Description                                       |
|-----------------------------|---------------------------------------------------|
| `cloud_run_url`             | Public URL of the Rivus Cloud Run service         |
| `rivus_staging_server_url`  | Public URL of the staging Rivus Cloud Run service |
| `rivus_staging_agent_worker_url` | Public URL of the staging agent worker service |
| `rivus_staging_ui_url`      | Public URL of the staging UI service              |
| `compute_worker_url`        | Stable URL expected by `COMPUTE_WORKER_URL`       |
| `cloud_sql_connection_name` | `project:region:instance` connection name         |
| `artifact_registry_url`     | Full registry repo URL for pushing images         |
| `gcs_bucket_name`           | Market-data bucket name                            |
| `workflows_sa_email`        | Workflows service-account email                   |
| `batch_sa_email`            | Batch service-account email                        |
| `worktree_root_path`        | Effective `RIVUS_WORKTREE_ROOT` for the agent worker |
| `worktree_bootstrap_job_name` | Cloud Run job that chowns the worktree share root to uid 1000 (empty when Filestore disabled) |
| `worktree_filestore_ip`     | Filestore private IP when the worktree mount is enabled |

## Related scripts

- `scripts/gcp_deploy_workflows.sh` — deploys `rivus/preflight/gcp_workflow_def.yaml`
  as the `preflight-run` Cloud Workflows workflow.
- `scripts/gcp_sync_data.sh` — mirrors `$RIVUS_DATA_ROOT` into
  `gs://rivus-market-data/`.
