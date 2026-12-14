# Rivus MCP Router Worker (`rivus-mcp-router`)

Cloudflare Worker reverse-proxy that fronts the **prod** Rivus MCP server at
`https://mcp.rivus.global`.

## Why a Worker (and why separate from `rivus-edge-router`)

The single prod MCP task runs on ECS Express at a bare
`ri-7a6e3fea47474dd2b131f2f75a182aab.ecs.us-east-1.on.aws` origin whose gateway
**routes strictly by Host header and 404s any other Host**. Fronting it at
`mcp.rivus.global` therefore requires rewriting the origin Host to that ri-hash
name. Cloudflare's declarative **Origin Rules Host-header override is
Enterprise-only** — PR #811 tried it, PR #813 reverted it — so on this zone's
Free plan a Worker does the rewrite instead: it `fetch()`es the ri-hash origin
URL directly, which sets the outbound `Host` to the origin host automatically.

It is a **separate** Worker from `rivus-edge-router` (which fronts the app/api on
Cloud Run) on purpose:

- Different origin (ECS Express, not Cloud Run) with a unique Host-rewrite need.
- Unique OAuth absolute-URL rewriting (issuer consistency).
- Blast-radius isolation: a bug here cannot take down the app/api edge.

## What it does

- **Route** `mcp.rivus.global/*` → fetches `https://<RIVUS_MCP_ORIGIN_HOST>/<path><query>`,
  preserving method, body, and request headers (inbound `Host` dropped so the
  runtime derives it from the origin URL). `redirect: "manual"` so OAuth 3xx
  responses reach the client intact.
- **Streams** the streamable-HTTP tool surface — and *only* that surface. The
  MCP SDK registers a single streamable route at the mount root, so the streamed
  paths are exactly `/mcp` and `/mcp/` (SSE listen-stream + chunked JSON, body
  passed straight through, never buffered). Every deeper `/mcp/<sub>` path is a
  co-mounted OAuth/metadata route and is buffered + rewritten (below).
- **Rewrites** the origin ri-hash host → `mcp.rivus.global` in:
  - OAuth response **bodies** — buffered because they are small. The MCP SDK
    mounts the OAuth routes inside the `/mcp` sub-app *and* advertises them at
    the issuer path (issuer = `https://host/mcp`), so the canonical,
    metadata-driven endpoints are `/mcp/register`, `/mcp/authorize`,
    `/mcp/token`, `/mcp/device/*`, `/mcp/login*`, `/mcp/.well-known/*`, alongside
    the additive root-level aliases (`/register`, `/.well-known/...`, etc.).
    Rewriting the bodies is what stops the device page (`/mcp/device`) from
    serving a credential form that posts to the raw origin, and keeps
    `verification_uri` on the edge, pre-cutover.
  - host-bearing response **headers** on every path (`Location`,
    `WWW-Authenticate`, `Link`) — notably `WWW-Authenticate`'s
    `resource_metadata` URL on the bare `/mcp` 401, which clients use to discover
    the OAuth server. This runs on the streaming path too (headers only, body
    untouched).

  This keeps the advertised OAuth issuer consistent as `mcp.rivus.global`
  **even before** the server's `RIVUS_MCP_PUBLIC_URL` is flipped. Post-flip the
  origin host no longer appears in responses, so the rewrite is a no-op.
- **Rate-limits** the OAuth state-creating paths (`/register`, `/authorize`,
  `/device/*`) per client IP via the Workers Rate Limiting binding — 60 req/60s
  → `429`. Defense-in-depth only (see below); guarded on the binding so the core
  proxy never depends on it.
- **Proves edge-transit to the origin** (ADR-066). Every origin subrequest gets
  a `X-Rivus-Edge-Auth` header set from the `RIVUS_EDGE_ORIGIN_SECRET` Worker
  secret binding, after first deleting any client-supplied copy — same
  strip-then-set pattern as `X-Rivus-Client-IP` above. The origin
  (`rivus/server.py`'s `_edge_origin_verify_middleware`) hard-rejects (403) any
  request lacking a matching header once it's configured with the same shared
  secret, closing the direct-to-origin bypass of this Worker (and of the
  Cloudflare-zone WAF, which only applies to `mcp.rivus.global` traffic). This
  is a **distinct** secret from `X-Rivus-Edge-Verify` below — that one is
  client-supplied (CI probes send it) and forwarded to the origin unchanged, so
  it cannot serve as edge-transit proof. See `## Secrets` and ADR-066 in
  `docs/architecture/v3/architecture_decisions.md`.
- **Passes through WebSocket upgrades.** Any request whose `Upgrade` header is
  `websocket` (case-insensitive) — e.g. `/ws/pnl`, `/ws/optimizer`,
  `/ws/chat/<session>` — is forwarded to the origin via the same
  `buildOriginRequest` used for every other request, so the `Upgrade` and
  `Sec-WebSocket-*` headers survive unchanged and the Workers runtime performs
  the origin handshake on that subrequest. If the origin accepts the upgrade
  (`101`, `response.webSocket` present) the Worker returns that upstream
  `Response` object **completely untouched** — a `101` response cannot be
  reconstructed (`new Response(...)` rejects status 101) and its headers are
  immutable, so the buffered `rewrittenResponse()` path used for every other
  route would throw; this passthrough is what it exists to avoid. If the
  origin refuses the upgrade (non-101 — e.g. a `401`/`403`/`404` auth or
  routing error), the response has no `webSocket` and falls through to the
  ordinary buffered `rewrittenResponse()` path, so host rewriting and edge
  headers still apply to the refusal body. `/ws/*` auth stays origin-owned —
  the Worker does not gate the upgrade itself, same as every other route.

### Rate-limit layering

The in-Worker limit is **not** the primary control:

1. **App-level** — `rivus/mcp/oauth.py` DoS hardening (bounds in-memory OAuth
   state). Primary fix, done separately.
2. **Edge WAF** — `apply-hardening.mjs` `rivus_mcp_oauth_rate_limit` rule
   (matches `mcp.rivus.global` + `mcp-staging.rivus.global` on the same paths in
   both their root and `/mcp/`-mounted forms, 60/60s, `managed_challenge`). Runs
   **before** the Worker. Authoritative edge limiter.
3. **In-Worker** (this Worker) — a second per-IP layer.

## Config (`wrangler.toml`)

- `RIVUS_MCP_ORIGIN_HOST` — bare ri-hash ECS host (not a secret; same value as
  `infra/cloudflare/terraform.tfvars` `aws_prod_mcp_ecs_hostname` and the host in
  `infra/aws/prod/terraform.tfvars` `rivus_mcp_public_url`, scheme + `/mcp`
  stripped). Update this if the prod ECS Express host ever changes.
- `[[ratelimits]] OAUTH_RATE_LIMITER` — Workers Rate Limiting binding (GA
  2025-09; requires wrangler ≥ 4.36; this repo pins 4.112). Remove the block to
  disable the in-Worker layer; proxying and the WAF rule are unaffected.

## Secrets

- `RIVUS_EDGE_ORIGIN_SECRET` — **Worker secret binding** (not in
  `wrangler.toml`'s `[vars]`, which is plaintext-only), consumed by
  `buildOriginRequest` to stamp `X-Rivus-Edge-Auth` on every origin subrequest
  (ADR-066). Must be the exact same value as the origin's
  `RIVUS_EDGE_ORIGIN_SECRET` env (injected via `infra/aws/prod/terraform.tfvars`
  `ecs_secret_environment`, sourced from Secrets Manager key
  `rivus/prod/rivus-e3vOHW:edge_origin_secret`) — a mismatch means every
  request the origin sees fails edge verification once the origin side has it
  configured. Set it with:
  - **Locally**: `cd infra/cloudflare/worker/mcp && npx wrangler secret put RIVUS_EDGE_ORIGIN_SECRET`
    (also wired into `scripts/apply.sh`, gated on the env var being present —
    a soft warning, not a hard failure, when absent).
  - **CI**: `prod-deploy.yml`'s `Set edge-origin secret binding` step, gated
    on the `secrets.RIVUS_EDGE_ORIGIN_SECRET` repo secret (same guarded-
    optional pattern as `CLOUDFLARE_API_TOKEN`).

  Absence is safe: the Worker simply doesn't set the header, and the origin
  stays fail-open until it, too, has `RIVUS_EDGE_ORIGIN_SECRET` configured —
  see ADR-066's rollout ordering for the deliberate, lockout-free cutover
  sequence (Worker first, origin second).
- `X-Rivus-Edge-Verify` / `RIVUS_EDGE_VERIFY_SECRET` — the pre-existing,
  **unrelated** client-facing WAF-bypass secret (see the `## Automation` CI
  notes below and `apply-hardening.mjs`). It is sent BY probing clients (CI,
  `verify-edge.sh`) TO Cloudflare, and the origin forwards it unchanged — it is
  never treated as edge-transit proof, and must never be reused for that
  purpose (ADR-066).

## Automation

Three `make` targets (and one CI workflow) cover the recurring operations. The
underlying scripts live in `scripts/`.

| Command | Creds | What it does |
|---|---|---|
| `make mcp-edge-check` | none | Origin-host drift check across committed sources (`scripts/check-origin-host.mjs`). |
| `make mcp-edge-verify` | none | Verify the live edge: `401` not `404`, edge issuer, no origin-host leak (`scripts/verify-edge.sh`). `HOST=…` to target another host. |
| `make mcp-edge-apply` | `CLOUDFLARE_API_TOKEN` | Deploy the Worker + apply the WAF OAuth rate-limit + verify, one gated command (`scripts/apply.sh`). Does **not** re-point prod tfvars / redeploy prod. |

**CI** — [`.github/workflows/prod-deploy.yml`](../../../../.github/workflows/prod-deploy.yml)
redeploys the Worker as part of every push/manual production release after the
AWS deploy and UI/website deploy steps, after gating on the unit tests, the
drift check, and a dry-run bundle. Requires a `CLOUDFLARE_API_TOKEN` repo
secret (Workers Scripts:Edit); push/manual production runs now fail up front if
that secret is missing, while the weekly scheduled prod run remains AWS-only.
Deploy-only (no PR trigger), consistent with PR #431.

The workflow's `Verify edge` step sets `RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE=1`, so a
`403 cf-mitigated: challenge` on the `/mcp` probe from the runner's datacenter IP
is downgraded to a loud `::warning::` instead of failing the deploy (routing stays
proven by the hard AS-metadata + protected-resource checks). It also passes the
optional `RIVUS_EDGE_VERIFY_SECRET` repo secret through, which — once the WAF skip
rule is applied — lets the probe run at full strength. See
[`../../README.md` → CI edge-verify & the datacenter-IP challenge](../../README.md#ci-edge-verify--the-datacenter-ip-challenge).

## Origin-host drift (why the check exists)

The ri-hash origin host is referenced in `wrangler.toml`
(`RIVUS_MCP_ORIGIN_HOST`, functional), `infra/cloudflare/terraform.tfvars`
(the CNAME target — **gitignored**, operator-owned) and its committed
`.example`, and — until the cutover — `infra/aws/prod/terraform.tfvars`
(`rivus_mcp_public_url`). `make mcp-edge-check` asserts the *committed* sources
agree. It cannot see the gitignored live CNAME value, so when the host changes,
update `infra/cloudflare/terraform.tfvars` by hand alongside the rest. (A
stronger model — a single committed host file that both terraform and wrangler
read — is a possible follow-up.)

## Local checks (no Cloudflare token)

```bash
cd infra/cloudflare/worker/mcp
node --test test/*.mjs                  # pure proxy-logic + challenge-downgrade tests
node scripts/check-origin-host.mjs     # or: make mcp-edge-check
npx wrangler deploy --dry-run          # validates config + bundles
```

`test/verify-edge-challenge.test.mjs` drives `verify-edge.sh` (and
`../../scripts/verify-app-pages.sh`) with a stubbed `curl` on `PATH` — fully
offline — to prove the challenge downgrade: a `403 cf-mitigated: challenge` under
`RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE=1` becomes a WARN + `VERIFY OK`, while a plain
`403`, or the same challenge without the flag, still exits non-zero. Use the
`test/*.mjs` glob (or bare `node --test` from this dir), **not** `node --test
test/` — a bare directory arg is treated as a single module and fails
MODULE_NOT_FOUND.

## Apply runbook (prod)

TL;DR: `make mcp-edge-apply` (with `CLOUDFLARE_API_TOKEN` set) does steps 2–4
below as one gated command; then do step 5 by hand. The manual steps are kept
below for detail and one-off use.

The prod redeploy and the Worker are **order-dependent**: prod will advertise
`https://mcp.rivus.global/mcp` as its OAuth issuer, so the Worker must be live +
verified **before** prod is re-pointed, or the server advertises a non-routing
OAuth URL and breaks all MCP client auth.

Both Cloudflare steps need `CLOUDFLARE_API_TOKEN` (Workers Scripts:Edit + zone
Rulesets/WAF write). `set -a && source ~/.env && set +a` loads it, per the
sibling `../README.md`.

1. **Prereqs (already on `main`, inert until now)**
   - `mcp.rivus.global` proxied CNAME exists
     (`routing.tf` `cloudflare_record.mcp_prod`, gated on
     `aws_prod_mcp_ecs_hostname`). Confirm it is applied and orange-clouded.
   - **Do NOT** set `AWS_PROD_MCP_ECS_HOSTNAME` when running
     `apply-hardening.mjs` — that emits the Enterprise-only
     `rivus_mcp_prod_host_override` origin rule, which the Worker replaces and
     which fails on the Free plan. The Worker owns the Host rewrite now.

2. **Deploy the Worker**
   ```bash
   cd infra/cloudflare/worker/mcp
   set -a && source ~/.env && set +a
   npx wrangler deploy
   ```

3. **Apply the edge WAF OAuth rate-limit** (host-override env intentionally unset)
   ```bash
   cd infra/cloudflare
   set -a && source ~/.env && set +a
   node apply-hardening.mjs          # emits rivus_mcp_oauth_rate_limit; no prod origin override
   ```
   Optionally set `RIVUS_EDGE_VERIFY_SECRET=<hex>` on this invocation to also emit
   the `rivus_edge_verify_bypass` WAF skip rule, so CI edge-verify runs at full
   strength from datacenter IPs instead of being challenged. Leave it unset and
   the firewall-custom phase is untouched. Full runbook + the Bot Fight Mode caveat:
   [`../../README.md` → CI edge-verify & the datacenter-IP challenge](../../README.md#ci-edge-verify--the-datacenter-ip-challenge).

4. **Verify through the edge** (must all pass before step 5) — `make
   mcp-edge-verify` runs all of these with a pass/fail exit code; the raw curls:
   ```bash
   # /mcp returns 401 (auth required) — NOT 404 (Host-routing failure)
   curl -s -o /dev/null -w '%{http_code}\n' https://mcp.rivus.global/mcp        # => 401

   # AS metadata resolves and advertises the mcp.rivus.global issuer
   curl -s https://mcp.rivus.global/.well-known/oauth-authorization-server/mcp | \
     grep -o '"issuer":"https://mcp.rivus.global/mcp"'

   # Protected-resource metadata resolves through the edge
   curl -s -o /dev/null -w '%{http_code}\n' \
     https://mcp.rivus.global/.well-known/oauth-protected-resource/mcp          # => 200

   # WWW-Authenticate on the 401 points discovery at the edge host
   curl -s -D - -o /dev/null https://mcp.rivus.global/mcp | grep -i www-authenticate
     # => ... resource_metadata="https://mcp.rivus.global/.well-known/oauth-protected-resource/mcp"

   # The /mcp/-mounted OAuth surface (buffered + host-rewritten, NOT streamed):
   # the device page must NOT leak the ri-hash origin in its form action.
   curl -s https://mcp.rivus.global/mcp/device | grep -o 'action="[^"]*"'
     # => action="https://mcp.rivus.global/mcp/device/approve"  (never ri-*.ecs.*.on.aws)
   ```
   Note: before step 5 the server still advertises the ri-hash host internally;
   the Worker's rewrite is what makes the metadata above read `mcp.rivus.global`.

5. **Re-point prod + redeploy** — set
   `infra/aws/prod/terraform.tfvars` `rivus_mcp_public_url =
   "https://mcp.rivus.global/mcp"` (re-applying #811, reverted in #813) and ship
   prod via the prod-deploy workflow (`make aws-server-apply`). After deploy the
   server advertises the edge issuer natively and the Worker rewrite becomes a
   no-op.

6. **Reconnect clients** at `https://mcp.rivus.global/mcp` and re-run one OAuth
   login end-to-end (register → authorize/device → token → an authenticated
   `/mcp` tool call).

## Rollback

Re-pointing prod (step 5) is the only client-visible cutover. To roll back,
revert `rivus_mcp_public_url` to the bare ri-hash host and redeploy prod; the
Worker + CNAME can stay (they are inert once nothing advertises
`mcp.rivus.global`). `npx wrangler delete` removes the Worker if needed.

To roll back a bad **Worker** deploy (independent of the cutover) to the previous
version:

```bash
cd infra/cloudflare/worker/mcp
npx --yes wrangler@4.112.0 rollback
```

The CI workflow deploys before it verifies, so a verify failure means the new
Worker is already live — its `Rollback guidance on verify failure` step prints
this exact command. (Auto-rollback isn't wired because `wrangler rollback` is
interactive; revisit at client cutover, when real traffic depends on the edge.)
