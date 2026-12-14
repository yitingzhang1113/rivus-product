# Rivus Edge Router Worker

This Worker proxies same-origin production traffic from `rivus.global` to the
AWS ECS Express Gateway hosting the unified Rivus server (the same origin
`infra/cloudflare/worker/mcp` uses for `mcp.rivus.global`):

- `https://rivus.global/api/*` -> `https://ri-7a6e3fea47474dd2b131f2f75a182aab.ecs.us-east-1.on.aws/api/*`
- `wss://rivus.global/ws/*` -> `wss://ri-7a6e3fea47474dd2b131f2f75a182aab.ecs.us-east-1.on.aws/ws/*`

Cloudflare Pages still serves the landing page and app bundle:

- `https://rivus.global/`
- `https://rivus.global/app/`

Deploy with Wrangler:

```bash
cd infra/cloudflare/worker
npx wrangler deploy
```

For a dry run:

```bash
cd infra/cloudflare/worker
npx wrangler deploy --dry-run
```

After changing the Worker, deploy with:

```bash
cd infra/cloudflare/worker
set -a && source ~/.env && set +a
npx wrangler deploy
```

Apply zone-level cache and rate-limit hardening rules with:

```bash
cd infra/cloudflare
set -a && source ~/.env && set +a
node apply-hardening.mjs
```

The hardening script requires a Cloudflare token with zone Rulesets/WAF write
permissions. It updates only rules carrying the `rivus-edge-hardening` marker
and preserves unrelated dashboard-managed rules.
