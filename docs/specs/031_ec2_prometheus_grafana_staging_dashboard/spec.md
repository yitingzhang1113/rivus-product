# Spec 031: EC2-hosted Prometheus + Grafana dashboard for staging, behind Cloudflare Access

**Status**: Proposed
**Date**: 2026-08-25
**Priority**: Medium
**Depends on**: None. Complements (does not block, and is not blocked by)
[Spec 030](../030_call_metrics_decorator/spec.md) — the dashboard is useful
today off the HTTP/memory metrics that already exist; Spec 030's `@track`
decorator adds more series to the same dashboard later.

---

## Start Here — What to Learn First

This spec crosses more unfamiliar ground than most — work through these in
order before touching Terraform.

1. **Why this work lives in this repo, not `rivus`.** Skim
   [`docs/infra/product-private-split.md`](https://github.com/rivusglobal/rivus/blob/main/docs/infra/product-private-split.md)
   (a few paragraphs — ADR-208). Short version: `rivus` owns domain/worker
   code, this repo owns UI+API+MCP+**ops**. This spec is ops, so it belongs
   here even though the patterns it copies live there.
2. **What already exists in the `rivus` repo that you're porting.** You'll
   need a checkout of `rivus` (this repo's sibling) to read these three
   files directly:
   - `docker-compose.observability.yml` — the working Prometheus+Grafana
     stack, today scraping a laptop.
   - `infra/aws/prod/ec2.tf` — a *commented-out* EC2 block. Read the comment
     explaining why it's unused; the shape underneath (security group, IAM
     role, instance profile, instance) is what you're copying here.
   - `docs/operations/datadog.md` — context for why Datadog was considered
     and not chosen for this (see this spec's own Context section).
3. **AWS networking basics, if new to you.**
   - [VPCs and subnets](https://docs.aws.amazon.com/vpc/latest/userguide/what-is-amazon-vpc.html) —
     a VPC is an isolated virtual network; a subnet is a slice of it.
   - [Security groups](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-security-groups.html) —
     a stateful firewall attached to an instance. AC 2's "zero inbound
     rules" means nothing can initiate a connection *into* this instance
     from the internet at all.
   - [IAM roles for EC2](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_switch-role-ec2.html)
     and [SSM Session Manager](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager.html) —
     how you get a shell on this instance without SSH keys.
4. **Cloudflare Tunnel + Access, if new to you.** This is the unusual part
   if you're used to public ALBs/SSH:
   - [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) —
     `cloudflared` runs *on* the instance and opens an *outbound* connection
     to Cloudflare; Cloudflare then routes inbound web traffic through that
     tunnel. No inbound port ever opens on the instance.
   - [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/policies/access/) —
     the separate SSO gate in front of the tunnel; nobody reaches Grafana
     without first passing the team's identity provider login.
   - Read this repo's own `infra/cloudflare/routing.tf` to see the
     `cloudflare_access_application`/`cloudflare_access_policy` pattern
     already live for `api.rivus.global` — you're adding a second instance
     of the same pattern, not inventing one.
5. **Terraform basics, if new to you.**
   - [Terraform in 5 minutes](https://developer.hashicorp.com/terraform/tutorials/aws-get-started) —
     the official intro tutorial if Terraform itself is new.
   - [Backend configuration](https://developer.hashicorp.com/terraform/language/settings/backends/configuration) —
     what "state" is and why this repo needing a new S3+DynamoDB backend
     (AC 1 / Notes) is a real decision, not boilerplate to skip past.
6. **Prometheus + Grafana operational basics, if new to you.**
   - [Prometheus getting started](https://prometheus.io/docs/prometheus/latest/getting_started/) —
     scrape configs, targets, retention.
   - [PromQL basics](https://prometheus.io/docs/prometheus/latest/querying/basics/) —
     needed to understand the existing dashboard panels and to write AC 6's
     new success-rate panel.
   - [Grafana getting started](https://grafana.com/docs/grafana/latest/getting-started/) —
     dashboards, panels, provisioning (the dev stack already provisions
     both automatically; you're porting that config, not learning Grafana's
     UI from scratch).
7. **What's genuinely undecided, not yours to invent.** This spec flags two
   open architecture questions in its Notes section (Terraform state
   location, VPC reuse-vs-new). Don't pick an answer yourself — raise them
   with the architect first.

Once you can explain, in one sentence, why the security group has zero
inbound rules and how anyone reaches Grafana anyway, you're ready to start.

---

## Goal

Team members currently have no way to see request latency, error rate, RPS,
or memory/CPU for the staging server without SSHing in or running the
`rivus` repo's dev-only `docker-compose.observability.yml` stack on their own
laptop. Stand up one small, persistent EC2 instance running that same proven
Prometheus + Grafana stack, scraping staging's real `/metrics`, reachable
only through the Cloudflare Access/Tunnel setup this repo already uses for
`api.rivus.global` — no new auth system, no public inbound port, no VPN.

## Context

**Why this repo, not `rivus`:** per [ADR-208 / docs/infra/product-private-split.md](../../infra/product-private-split.md)
in the `rivus` repo, Product (this repo) is the intended owner of infra/ops —
`rivus` keeps `flow_framework` and worker implementations. This spec is
infra/ops for a dashboard, not domain logic, so it belongs here.

**What this repo already has, ready to reuse directly:**
- [infra/cloudflare/rivus-cloudflared.service](../../../infra/cloudflare/rivus-cloudflared.service) —
  ready-to-copy systemd unit for the Cloudflare Tunnel.
- [infra/cloudflare/routing.tf](../../../infra/cloudflare/routing.tf) — already
  defines `cloudflare_access_application` / `cloudflare_access_policy`
  resources gating `api.rivus.global`. A new Access application + policy of
  the same shape, on a new hostname (e.g. `grafana.rivus.global`), gates the
  dashboard behind the team's existing identity provider — no separate
  Grafana login to manage.

**What only exists in the `rivus` repo today, and has to be ported here —
this is the first `infra/aws/` Terraform in this repo, which is expected
under ADR-208, not a shortcut being taken:**
- The dashboard stack: `rivus`'s `docker-compose.observability.yml` +
  `monitoring/observability/` (Prometheus config + Grafana provisioning +
  the 15-panel `rivus.json` dashboard — RPS, p95 latency, in-flight
  requests, memory RSS, CPU%, MCP tool latency, trading metrics). It
  currently scrapes `host.docker.internal:8000` (a laptop); port it to
  scrape staging's real address instead.
- The EC2 provisioning shape: `rivus`'s `infra/aws/prod/ec2.tf` has a
  commented-out `aws_instance.rivus_server` block (unused today because prod
  runs `ecs_alb` mode, not `ec2_tunnels`) with the exact shape needed here —
  security group, an IAM role scoped to `AmazonSSMManagedInstanceCore` only
  (Session Manager shell access, no SSH keypair), an instance profile, and
  an `aws_instance` on Amazon Linux 2023 with an encrypted root volume. Copy
  the *shape*, not the IAM policy body — this instance doesn't need
  S3/DynamoDB/Batch access, only outbound HTTP to scrape and a `cloudflared`
  process.

**Datadog was the other option on the table and was explicitly not chosen**
for this: it's a real per-host + per-GB-of-logs cost with an already-lived
incident (`rivus`'s `infra/aws/staging/datadog_logs.tf` account-wide
log-forwarding pause, PR #1622, root-caused in ADR-174), versus this
option's ~$15-20/month EC2 list price. This spec is the self-hosted path;
Datadog stays available as a config flip in `rivus`, not a rebuild — see
`docs/operations/datadog.md` there.

**Scope is staging, not prod.** Staging already has real traffic and a real
`/metrics` endpoint to validate against, with far lower blast radius than
anything prod-facing. Prod is an explicit, separate follow-up (see Out of
Scope).

## Interface — Input / Output

**Input**: staging's existing `/metrics` HTTP endpoint(s) — already live,
nothing new to build on the app side.

**Output**: a Grafana URL (e.g. `https://grafana.rivus.global`) that:
- Redirects to Cloudflare Access SSO login on first visit — no separate
  Grafana credential to distribute or rotate.
- Shows the same panel set as the `rivus` repo's local dev dashboard, plus
  one new panel (HTTP success rate — see AC 6).
- Is not reachable at all without passing Cloudflare Access — the EC2
  instance has no open inbound ports (see AC 2).

## Acceptance Criteria

1. New Terraform in this repo (e.g. `infra/aws/staging/observability_ec2.tf`
   — the first `infra/aws/` root here; confirm state/backend setup with the
   architect before applying, since this repo has none today) provisions one
   EC2 instance — instance type a small burstable class (starting point:
   `t4g.small`, 2 vCPU / 2GB; confirm during build against staging's actual
   metric cardinality) — with an **encrypted** root EBS volume sized for a
   named retention window (starting point: 15 days of Prometheus TSDB data;
   pick an explicit size, don't leave it to the AMI default).
2. The instance's security group has **zero inbound rules** — nothing open
   to `0.0.0.0/0`, unlike `rivus`'s commented `rivus_server` SG's
   8000/8001-to-anywhere pattern, which this spec deliberately does not
   copy. All inbound access is via the Cloudflare Tunnel, which only makes
   outbound connections from the instance.
3. IAM role attaches `AmazonSSMManagedInstanceCore` only — Session Manager
   for shell access, no SSH keypair. No S3/DynamoDB/Batch permissions; this
   instance's only job is scraping an HTTP endpoint and serving Grafana.
4. The instance runs a ported copy of `rivus`'s `docker-compose.observability.yml`
   with exactly one required change: the Prometheus scrape target is
   staging's real server address, not `host.docker.internal`. Grafana's
   admin password is **not** the dev file's hardcoded `admin/admin` — it's
   sourced from Secrets Manager and injected via `user_data`, since this
   instance (unlike the dev stack) is a real, reachable service.
5. `cloudflared` runs on the instance via the existing
   [rivus-cloudflared.service](../../../infra/cloudflare/rivus-cloudflared.service)
   unit, publishing Grafana through a new Cloudflare Tunnel route. A new
   `cloudflare_access_application` + `cloudflare_access_policy` pair (same
   resource shape as [routing.tf](../../../infra/cloudflare/routing.tf)) gates
   it to the team's identity provider.
6. The provisioned dashboard adds one panel beyond `rivus`'s existing 15:
   HTTP success rate — `sum(rate(http_requests_total{status=~"2.."}[5m])) /
   sum(rate(http_requests_total[5m]))`.
7. Scoped to **staging only**. No prod resources are created by this spec.
8. `terraform plan` for the new resources is reviewed and clean. **Applying**
   it (real AWS spend, and this repo's first `infra/aws/` apply) happens only
   after explicit go-ahead separate from this spec being "done" — this
   spec's AC is satisfied by working, plan-clean Terraform, not by a running
   instance.

## Out of Scope

- **Prod instance** — a deliberate follow-up spec once staging is validated,
  not bundled here.
- **HA / multi-instance Prometheus, remote-write to a managed long-term store
  (Thanos, Cortex, Amazon Managed Prometheus)** — one instance, local TSDB,
  bounded retention is enough for "the team can see current health."
- **Auto-scaling** — a single fixed instance; this is a dashboard, not a
  scraped fleet.
- **Alerting wiring** (Grafana Alerting → Slack, or any paging path) — a
  separate follow-up spec once the dashboard itself is live; noted as the
  natural next step but not built here.
- **Datadog** — explicitly the road not taken for this spec; see Context.
- **The `@track` decorator** (Spec 030) — complementary, not a dependency in
  either direction.

## Notes for the builder

Everything referenced above already exists somewhere and is meant to be
copied from, not redesigned:
- `rivus` repo, `infra/aws/prod/ec2.tf` — the commented-out
  `aws_instance.rivus_server` block is the IAM-role/instance-profile/
  security-group/instance shape.
- `rivus` repo, `docker-compose.observability.yml` +
  `monitoring/observability/` — the actual Prometheus config and Grafana
  provisioning; only the scrape target and the admin-password source need
  to change for staging.
- This repo's own `infra/cloudflare/rivus-cloudflared.service` and
  `infra/cloudflare/routing.tf` — copy the Access/Tunnel pattern in place,
  no cross-repo lookup needed for these two.
- Since this is the first `infra/aws/` Terraform in this repo, confirm with
  the architect where its state lives (new S3 backend + DynamoDB lock table
  here, vs. a workspace in `rivus`'s existing staging state) before writing
  the backend block — that's a real decision, not a default to assume.
- **This repo also has no VPC/subnet Terraform of its own** (checked: no
  `aws_vpc`, no VPC module, no VPC ID referenced anywhere). Two real options,
  not a default to assume: (a) look up staging's existing VPC/subnet by tag
  via a `data "aws_vpc"` / `data "aws_subnet"` source — same AWS account, so
  this instance can join the network `rivus`'s Terraform already created,
  cheapest path; or (b) provision a small dedicated VPC here. Confirm with
  the architect before writing the instance's `subnet_id`.
