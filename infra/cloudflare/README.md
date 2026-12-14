# Rivus — Cloudflare basic routing

This wires up the front door for `rivus.global`. It does **not** touch WAF or
rate limiting. The API origin can be a single Cloudflare tunnel, an ECS Fargate
ALB, or an externally managed Cloudflare Load Balancer in `infra/aws/prod/`.

## What gets routed

```
app.rivus.global   ->  Cloudflare Pages   (React bundle, global CDN)
rivus.global / www ->  301 redirect to app.rivus.global
api.rivus.global   ->  selected FastAPI origin   (gated by Access)
```

The frontend calls the API at `https://mcp.rivus.global` (interim — see
`pages.toml`; cut back to `https://api.rivus.global` once that DNS record
exists) via the `VITE_API_BASE` build env set in
`.github/workflows/prod-deploy.yml` and documented in `pages.toml`.

## Files

| File                        | Purpose                                               |
|-----------------------------|-------------------------------------------------------|
| `routing.tf`                | DNS, Pages project + domain, apex/www redirect, Access |
| `variables.tf`              | Input variables                                       |
| `terraform.tfvars.example`  | Copy to `terraform.tfvars` and fill in                |
| `config.prod.yml`           | cloudflared tunnel ingress — lives on EC2             |
| `config.ec2-a.yml`          | EC2-A tunnel config (multi-EC2 LB setup)              |
| `config.ec2-b.yml`          | EC2-B tunnel config (multi-EC2 LB setup)              |
| `pages.toml`                | Cloudflare Pages project config                       |
| `rivus-cloudflared.service` | systemd unit for EC2                                  |

## API origin modes

Set `api_origin_mode` in `terraform.tfvars`:

- `tunnel`: single EC2 setup. `api.rivus.global` points at
  `<tunnel_id>.cfargotunnel.com`.
- `ecs_alb`: ECS Fargate setup. `api.rivus.global` points at the ECS API ALB
  hostname from the AWS Terraform root.
- `external_lb`: this root skips the `api.rivus.global` DNS record. Use this
  when `infra/aws/prod/cloudflare.tf` owns the API record or Cloudflare Load
  Balancer. Still provide `ecs_api_alb_hostname` or `tunnel_id` so apex/www
  redirect placeholder records have a proxied target.

Do not let both Terraform roots manage the same `api.rivus.global` record at
the same time.

## Apply

```bash
cd infra/cloudflare
cp terraform.tfvars.example terraform.tfvars   # then fill in the 4 values
terraform init
terraform plan
terraform apply
```

Then on the EC2 box:

```bash
# Replace TUNNEL_UUID with the UUID from `cloudflared tunnel create rivus-prod`
sudo cp infra/cloudflare/config.prod.yml /etc/cloudflared/config.yml
sudo sed -i 's/TUNNEL_UUID/YOUR_UUID/g' /etc/cloudflared/config.yml
sudo cp ~/.cloudflared/YOUR_UUID.json /etc/cloudflared/YOUR_UUID.json
sudo cloudflared service install
sudo systemctl restart cloudflared
```

## Verify

1. `dig app.rivus.global` resolves to a Cloudflare IP.
2. `https://app.rivus.global` serves the React app — run
   `bash infra/cloudflare/scripts/verify-app-pages.sh` (or `make app-pages-verify`)
   instead of checking by hand; see
   [`rivus-app Pages deploy`](#rivus-app-pages-deploy-apprivusglobal) below.
3. `https://rivus.global` 301-redirects to `app.rivus.global`.
4. `https://api.rivus.global/livez` returns 200 (after passing the Access login). `/api/health`
   is an admin-only operator surface as of ADR-161 and will 401/403 for a caller without an
   admin token, even after a valid Access login — use `/livez` to verify the origin is up.
5. A WebSocket from the app to `wss://api.rivus.global/ws/...` connects and stays open.

## Scaling to multi-EC2 (Load Balancer)

When you need a second EC2, apply `infra/aws/prod/cloudflare.tf` which creates
a Cloudflare Load Balancer at `api.rivus.global`. The LB overrides the single
tunnel CNAME; remove the `cloudflare_record.api` resource from `routing.tf`
state first:

```bash
cd infra/cloudflare
terraform state rm cloudflare_record.api
```

Then apply the LB Terraform:

```bash
cd infra/aws/prod
terraform apply
```

Full LB runbook: `docs/infra/cloudflare_load_balancer.md`.

## ECS Fargate

The AWS root no longer manages a classic ECS ALB. Take the origin hostname
from the ECS Express Mode server endpoint
(`terraform -chdir=../aws/prod output -raw rivus_server_url`, minus the
`https://` prefix), then set this root's `api_origin_mode = "ecs_alb"` and
`ecs_api_alb_hostname` to it.

## Prod MCP fronting (`mcp.rivus.global`)

Puts the single prod Express MCP task behind Cloudflare (mirroring how staging
fronts its MCP at `mcp-staging.rivus.global`), so the sole MCP task gains the
edge WAF / DDoS / bot mitigation plus an explicit per-IP rate-limit on the
OAuth surface — closing a HIGH finding (bare `ri-<hash>.ecs.us-east-1.on.aws`
origin with no WAF and unbounded in-memory OAuth state).

`mcp.rivus.global` is a proxied CNAME to the **stable** prod ECS Express host
(it does not recreate like staging). It is deliberately **not** behind
Cloudflare Access — the MCP server runs its own OAuth flow, so an Access gate
would break the client handshake.

**Host rewrite is done by a Worker, not Origin Rules.** The ECS Express gateway
404s any Host other than its own ri-hash AWS name, so the origin Host must be
rewritten. Cloudflare's declarative Origin Rules Host-header override is
**Enterprise-only** — PR #811 tried it (`rivus_mcp_prod_host_override`), PR #813
reverted it because this zone is on the **Free plan**. The
[`rivus-mcp-router` Worker](worker/mcp/README.md) does the rewrite instead by
fetching the ri-hash origin URL directly, and additionally rewrites OAuth
absolute URLs (issuer consistency) and rate-limits the OAuth state-creating
paths. See that README for the full behavior + apply runbook.

Config (values, not secrets):

- `infra/cloudflare/worker/mcp/wrangler.toml` `RIVUS_MCP_ORIGIN_HOST` — the bare
  ri-hash ECS host (same value as below), the Worker's origin target.
- `infra/cloudflare/terraform.tfvars`:
  `aws_prod_mcp_ecs_hostname = "ri-7a6e3fea47474dd2b131f2f75a182aab.ecs.us-east-1.on.aws"`
  (the bare host from `infra/aws/prod` `rivus_mcp_public_url`, scheme + `/mcp`
  stripped) — this drives the proxied `mcp.rivus.global` CNAME. `terraform.tfvars`
  is gitignored — the value is documented in `terraform.tfvars.example`.
- **Leave `AWS_PROD_MCP_ECS_HOSTNAME` UNSET** when running `apply-hardening.mjs`:
  that env var emits the Enterprise-only `rivus_mcp_prod_host_override` origin
  rule, which the Worker replaces and which fails on the Free plan.

The OAuth rate-limit (`rivus_mcp_oauth_rate_limit`) matches
`mcp.rivus.global` + `mcp-staging.rivus.global` on the OAuth state-creating
paths only (`/register`, `/authorize`, `/device/*`) at 60 requests / 60s per
IP (`managed_challenge`). It is emitted by `apply-hardening.mjs` independent of
`AWS_PROD_MCP_ECS_HOSTNAME`, runs **before** the Worker, and is the
authoritative edge limiter (the Worker adds a second in-isolate layer). The
`/mcp` JSON-RPC tool surface is intentionally left unthrottled so normal tool
traffic is never challenged.

### Apply-order runbook (prod)

The prod redeploy and the Cloudflare change are order-dependent: prod advertises
`https://mcp.rivus.global/mcp` as its OAuth issuer, so the CNAME + the Worker
must be live **before** prod is redeployed, or the server advertises a
non-routing OAuth URL. Full step-by-step (deploy the Worker, apply the WAF
rate-limit with the host-override env unset, verify `401`/metadata through the
edge, re-point `rivus_mcp_public_url`, reconnect clients) is in
[`worker/mcp/README.md`](worker/mcp/README.md#apply-runbook-prod).

## CI edge-verify & the datacenter-IP challenge

**Symptom.** The deploy workflows' verify steps run from GitHub Actions runner
IPs (datacenter ranges). Cloudflare's edge challenges those IPs, so
`GET https://mcp.rivus.global/mcp` returns **403** with a `cf-mitigated:
challenge` header (the script wants `401`), and `GET https://app.rivus.global/`
returns the challenge interstitial instead of the app — while the exact same
scripts pass from a normal network. The metadata / `cf-ray` checks still pass
from the runner, so Host routing is proven and the 403 is purely edge bot
mitigation singling out the unauthenticated probe from a datacenter IP.

Two complementary layers keep CI green without weakening protection for real
clients:

### Layer 1 — challenge-aware verify (default in CI, no secret)

Both `scripts/verify-app-pages.sh` and `worker/mcp/scripts/verify-edge.sh`
downgrade a probe check to a loud `WARN` + a GitHub Actions `::warning::`
**only** when all of: the status is `403`, the response carries `cf-mitigated:
challenge`, and `RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE=1` is set. The two verify
workflow steps set that flag. A plain `403` (no challenge header), any other
unexpected status, and every other check stay hard `FAIL`s. Local/operator runs
(no flag — including `scripts/apply.sh`/`make mcp-edge-apply`) are unchanged and
strict. The routing proof is never downgraded: verify-edge keeps the AS-metadata
+ protected-resource checks hard, and verify-app-pages keeps the `cf-ray` header
check hard, so a genuine routing break still exits non-zero even under a
challenge.

### Layer 2 — scoped WAF skip rule (opt-in, full-strength verification)

`apply-hardening.mjs` can additionally emit a WAF custom rule
(`rivus_edge_verify_bypass`, phase `http_request_firewall_custom`, action
`skip`) that skips the challenge-capable products **only** for requests carrying
the exact `X-Rivus-Edge-Verify: <secret>` header on the three probed hosts
(`mcp.rivus.global`, `mcp-staging.rivus.global`, `app.rivus.global`). Both verify
scripts send that header on every request when `RIVUS_EDGE_VERIFY_SECRET` is set,
and both workflows pass the `RIVUS_EDGE_VERIFY_SECRET` repo secret to their verify
step. Secret absent → header not sent, Layer 1 carries CI.

Setup runbook (leaves the zone untouched here — the local `~/.env` Cloudflare
token was **stale/rejected (API code 9109) as of 2026-07-21**, so this is a
runbook, not applied):

```bash
# 1. Generate a random secret.
openssl rand -hex 32

# 2. Emit the skip rule (needs a zone-level token with Rulesets/WAF write).
cd infra/cloudflare
set -a && source ~/.env && set +a
RIVUS_EDGE_VERIFY_SECRET=<hex> node apply-hardening.mjs
#   -> emits rivus_edge_verify_bypass in http_request_firewall_custom
#      (prepended so it runs first). Unset -> the phase is left untouched;
#      the managed-ref preservation keeps unmanaged custom rules across re-runs.

# 3. Add the same value as the GitHub Actions repo secret
#    RIVUS_EDGE_VERIFY_SECRET. Both verify workflows already pass it through.
```

**Bot Fight Mode caveat.** Free-tier **Bot Fight Mode is NOT skippable** by a WAF
custom rule. If that is the product challenging the runner, Layer 1 is the
operative CI fix and the skip rule helps only for the skippable products it
lists (`securityLevel`, `bic`, `uaBlock`, `zoneLockdown`, `hot`). This zone is on
the Free plan (PR #813 reverted an Enterprise-only origin rule), so the paid
`waf` / `bot_management` skip products are deliberately not used.

## rivus-app Pages deploy (`app.rivus.global`)

`app.rivus.global` is the OAuth-advertised `rivus_app_url` for prod MCP
(`infra/aws/prod/terraform.tfvars`), used by the MCP authorization-code
browser login flow (`rivus/mcp/oauth.py:_rivus_app_login_url` ->
`{app_url}/#/login`). Before this change, `cloudflare_pages_project.rivus_app`
existed in `routing.tf` but had no `source` block, no CI workflow, and no
`Makefile` target ran `wrangler pages deploy` for `rivus/ui` — applying the
Terraform created an empty Pages project that served nothing.

### What changed

- `routing.tf`'s `cloudflare_pages_project.rivus_app` dropped its
  `build_config` and `deployment_configs` blocks — those are Cloudflare
  git-integration-build concepts that only take effect when Cloudflare's own
  build pipeline runs against a connected git repo, which this project
  deliberately does not have.
- `.github/workflows/prod-deploy.yml` now builds `rivus/ui` and runs
  `wrangler pages deploy` on every push to `release` (plus manual dispatch),
  after the production AWS deploy and before the website deploy.
- `infra/cloudflare/scripts/verify-app-pages.sh` and `deploy-app-pages.sh`
  mirror `worker/mcp/scripts/verify-edge.sh` / `apply.sh`'s shape.

### Why CI + `wrangler pages deploy`, not a `source` block (git integration)

Connecting Cloudflare Pages' git integration requires the Cloudflare Workers &
Pages GitHub App to already be authorized for this repo — a one-time,
dashboard-only OAuth click Terraform cannot perform, and (per the now-deleted
`HANDOVER.md`) that authorization state was unverified/stale, not confirmed
live. Picking the git-integration option would silently reintroduce the same
"terraform apply looks complete but nothing actually builds" trap this change
exists to close. CI + `wrangler pages deploy` is also the already-proven
pattern from the MCP edge Worker (`worker/mcp/`, above): fully automatable
from code, no dashboard step beyond scoping a token. Full reasoning is in the
PR description for this change.

**`--branch=main` in the wrangler deploy step is intentional even though the
workflow triggers off `release` pushes.** That flag is Cloudflare Pages'
internal "is this a Production deployment bound to the custom domain, or a
Preview deployment" label — it is unrelated to which git ref CI checked out,
and must match `routing.tf`'s `production_branch = "main"`. Passing
`--branch=release` there would silently create a Preview deployment that
never binds to `app.rivus.global`.

### Apply-order runbook

0. **Prerequisite:** the `CLOUDFLARE_API_TOKEN` GitHub Actions secret needs
   `Pages:Edit` scope (the existing token, scoped for the MCP Worker, likely
   lacks it — confirm/widen on the live Cloudflare dashboard). Do **not** set
   a `CLOUDFLARE_ACCOUNT_ID` secret: wrangler resolves the account from the
   token's (single) account membership, and the first real deploy
   (2026-07-21) confirmed the explicit secret is a pure mismatch hazard — a
   wrong value made `wrangler pages deploy` fail with `The Pages project
   "rivus-app" does not exist` while the project was live in the token's own
   account. The workflow no longer reads that secret.
1. `cd infra/cloudflare && terraform apply` — creates the (still-empty)
   `rivus-app` Pages project, the `app.rivus.global` domain binding, and the
   proxied CNAME. DNS will resolve and the proxy will be correct, but the
   project has no build yet — expect a 404 or Cloudflare's placeholder page
   until the first deploy (step 2) runs. This two-step bootstrap is
   deliberate; do not assume `terraform apply` alone is sufficient.
2. First deploy: either push to `release` (`prod-deploy.yml` runs
   automatically) or run `bash infra/cloudflare/scripts/deploy-app-pages.sh`
   locally with `CLOUDFLARE_API_TOKEN` set (`make app-pages-deploy`).
3. Verify: `bash infra/cloudflare/scripts/verify-app-pages.sh` (`make
   app-pages-verify`). This proves the served HTML/assets are the real
   production build (title, root div, hashed `/assets/index-*` bundle,
   `cf-ray` header). It does **not** prove the client-side hash-routed
   `/#/login` route renders — that requires a real browser (Playwright) or a
   manual check; do that separately as part of the MCP OAuth end-to-end
   verification tracked in `tasks/rivus.json`.

### Rollback

There is no `wrangler pages deployment rollback` CLI command (confirmed via
`wrangler pages deployment --help` — only `list` / `create` / `tail` /
`delete` exist). If a bad build goes live: use the Cloudflare dashboard
(Pages > rivus-app > Deployments > pick the last-known-good deployment >
"Rollback to this deployment"), or re-run `prod-deploy.yml` against a
known-good `release` commit.

### Rejected: path-based migration

An earlier proposal (`HANDOVER.md`, `PATH_MODEL_MIGRATION.md`, now deleted)
argued for replacing this subdomain model with a single-hostname, path-split
model (`rivus.global/app`, `/api`, `/ws`) behind a Worker router. That
migration was **rejected** (2026-07-21) — the subdomain model
(`app.rivus.global`) already matches what `routing.tf` declares and what prod
MCP's OAuth flow already advertises, and re-architecting routing was out of
scope for getting the app actually live. See git history for this commit for
the old proposal if it needs revisiting.

### DNS records not managed in Terraform

Pulled forward from the deleted `HANDOVER.md` so this bookkeeping isn't only
recoverable via `git show` — none of the following are declared in `routing.tf`
and none should be touched without checking the live zone first:

- `rivus.global` MX → `smtp.google.com`
- `_autodiscover._tcp` SRV → `privateemail.com`
- 2× `_acme-challenge` TXT
- `cf2024-1._domainkey`, `google._domainkey` TXT (DKIM)
- `rivus.global` TXT (google-site-verification)

A prior zone cleanup also deleted 14 bogus proxied A/AAAA records pointing at
Cloudflare anycast IPs (`104.21.93.72`, `172.67.206.103`, `2606:4700:*`) for
apex/www/mail/autodiscover — imported from an earlier proxied zone, they threw
Error 1000 and served nothing. Do not recreate them.
