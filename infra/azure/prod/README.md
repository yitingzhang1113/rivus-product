# infra/azure/prod

Azure-equivalent infrastructure for Rivus, standing up a parallel stack to
`infra/aws/prod/` — see `docs/architecture/v3/architecture_decisions.md`
ADR-175 for the full design rationale, cross-cloud mapping table, and the
open blockers this root does **not** resolve.

## Status: scaffolding, not a live migration

This root is `terraform validate`/`plan`-clean but has never been applied
against a real Azure subscription. No data has moved from AWS to Azure. Do
not run `terraform apply` here — see "Blockers" below for why, beyond the
ordinary "provisions billed resources" caution that applies to any first
apply.

## File inventory

| File | AWS analog | Purpose |
|---|---|---|
| `providers.tf` / `versions.tf` | `providers.tf` / `versions.tf` | `azurerm` + `cloudflare` providers |
| `variables.tf` / `locals.tf` | `variables.tf` / (inline locals) | Subscription/region/naming inputs |
| `network.tf` | `vpc.tf` + `vpc_endpoints.tf` | VNet, subnets, NAT gateway, private DNS for Blob/Postgres |
| `container_apps.tf` | `ecs_express_server.tf` + `compute_worker.tf` + `trading_worker.tf` + `ecs_express_agent_worker.tf` | 4 core services on Container Apps, one image differentiated by command/port |
| `batch.tf` | `batch.tf` (+ `modules/aws_batch_compute`) | Batch account + 4 pool tiers, 12 job-type sizing map |
| `storage.tf` | `s3.tf` | Blob Storage account, containers, lifecycle rules |
| `postgres.tf` | `dynamodb.tf` (functionally) | Postgres Flexible Server — reuses `PostgresBackend`, not a new Cosmos backend |
| `files.tf` | `efs.tf` | Azure Files (NFS 4.1) share for the shared `/data` volume |
| `keyvault.tf` | `secretsmanager.tf` | Key Vault + stub secrets, same name set |
| `identity.tf` | `iam.tf` | Managed Identities + RBAC role assignments |
| `egress_proxy_jp.tf` | `egress_proxy_jp.tf` | Japan East broker-egress proxy (Container Instance, not EC2) |
| `monitoring.tf` / `alerting.tf` | `monitoring_*.tf` / `alerting.tf` | Log Analytics, diagnostic settings, Action Group + alert rules |
| `outputs.tf` | `outputs.tf` | Service URLs, storage account, file share, batch pool names |

Deliberately **not** mirrored (dead/commented-out in the AWS root, not live
patterns): `ecs.tf`, `eks.tf`, `karpenter.tf`, `ec2.tf`, `cloudflare.tf`.

## Blockers before `terraform apply`

1. ~~**Postgres has no per-user isolation.**~~ **Closed.** Postgres
   Row-Level Security now exists (`rivus/migrations/006_row_level_security.sql`
   — `FORCE ROW LEVEL SECURITY` + the `rivus_store_isolation` policy on
   `rivus_store`, plus a `rivus_server` (BYPASSRLS) / `rivus_worker_scoped`
   (NOBYPASSRLS) role split), with matching Python enforcement in
   `rivus.store_postgres.PostgresBackend`'s `enforce_row_level_security` flag
   and `rivus.store_factory.make_store_backend`'s `postgres_enforce_rls`
   param. See ADR-175 §3. Remaining before `terraform apply`: item 3
   below — the migration + role passwords still need to be applied
   out-of-band once a real subscription exists.
2. ~~**The Azure Batch dispatch client does not exist.**~~ **Closed.**
   `rivus/worker/azure_batch_registry.py::AzureBatchRegistry` now attaches to
   the `BatchRegistryProtocol` seam and submits/queries/cancels real Azure
   Batch jobs (`azure-batch` SDK, `DefaultAzureCredential`-only auth).
   `rivus/preflight/dispatch.py::_dispatch_azure` submits through it
   directly, and `rivus/worker/job_api.py` branches on
   `WORKER_BACKEND=azure_batch` to construct it. See ADR-175 §4's follow-up
   note. **Not** covered by this closure — declared, not silently
   resolved: (a) the ADR-149 liveness-oracle equivalent
   (`describe_batch_job_record`'s worker-unreachable reconciliation) is
   still AWS-only; (b) no callback/orchestration mechanism exists on the
   Azure side, so a submitted job's `RunStep` row has no automated path
   past `queued` yet.
3. **No real Azure subscription/credentials were used to build this root.**
   Terraform resource shapes were validated syntactically
   (`fmt`/`init -backend=false`/`validate`), not against live Azure API
   behavior in this specific subscription/region — region-specific GA gaps
   (Container Apps internal ingress, Batch privileged-container support in
   a given region) are a real risk on first apply.

## State backend

`versions.tf` intentionally omits a `backend` block. An `azurerm` remote
state backend (blob container) is the natural analog of the AWS root's S3
backend, but the storage account it would point at is one of the resources
`storage.tf` provisions — bootstrapping state storage before the storage
account it lives in exists is an out-of-band step for whoever first applies
this root, not something this build can encode. Until then, validate with
`terraform init -backend=false`.

## Verification (this build)

```
cd infra/azure/prod
terraform fmt -check
terraform init -backend=false
terraform validate
```

No `plan`/`apply` — this build does not have Azure credentials or a
subscription to run either against.
