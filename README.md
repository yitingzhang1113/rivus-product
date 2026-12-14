# rivus-product

**UI + HTTP API + MCP only.** Engine/worker source lives in the Platform
repo, not here. `make rivus` starts the local UI and API/MCP server; Platform
imports load from the compiled `rivus-platform` wheel (`.so` inside the
`.whl`). This repo is also where infra (Terraform, K8s manifests, deploy
scripts) and other Product-owned surfaces are integrated going forward.

## Local storage (moto, not AWS)

Default `make rivus` does **not** talk to staging or prod. Boto3 is pointed at
a local [moto](https://github.com/getmoto/moto) server:

| What | Where |
|------|--------|
| Process | `python -m moto.server` on `http://localhost:4566` (`scripts/moto-up.sh`) |
| Tables | DynamoDB `rivus-store` (users, worldviews, campaigns, jobs) and `rivus-signals` (alpha pool) |
| Artifacts | S3 `rivus-297195401577-artifacts` |
| Bar/runtime files | `/tmp/rivus-product-data` (`RIVUS_DATA_ROOT`) |
| Profile | `RIVUS_ENV=local` and `validate` both use moto |

`make setup` / `make rivus` create tables then seed the fixture through the
same production storage APIs the UI reads. Moto state is **in-memory**; the
next `make rivus` re-seeds if moto was restarted.

Do not put `RIVUS_BACKEND=dynamodb` in gitignored `rivus.env` without
`RIVUS_DYNAMO_TABLE` and `AWS_ENDPOINT_URL=http://localhost:4566`. That boot
hits real AWS and fails (or loads `rivus/prod` secrets). `local` is moto.

## Fixture account

| Field | Value |
|-------|--------|
| Username | `rivus-validator` |
| Password | `TestPass2026!` |
| User ID | `rivustest01` |

Worldviews: `test-wv-001` (BTC/ETH), `us_stocks_v2` (SPY/QQQ/AAPL). Alphas:
FA-TEST-001 accepted, FA-TEST-002 rejected, FA-TEST-003 evaluating.

```bash
git lfs install
git lfs pull
make setup            # venv, wheel, moto, seed — does not pip-install Private
make rivus            # prints hashed UI + API ports
make ports
```

Ports are derived from `product:<git-branch>` so they do not collide with
Private `make rivus` on `main` (8000 / 5173).

| Path | Role |
|------|------|
| `ui/` | SPA |
| `rivus/server.py`, `rivus/routes/` | HTTP API |
| `rivus/mcp/` | MCP |
| `vendor/wheels/` | Git LFS `rivus_platform-*.whl`, one per platform; `make setup` picks by `uname` (ADR-229) |
| `rivus.env.local` | Laptop moto (default `make rivus`) |
| `docs/specs/` | Numbered feature/bug specs; one folder each |
| `tasks.json` | Product task registry (`PD-` prefix) |
| `scripts/seed_product_fixture.py` | Fixture user / worldviews / campaigns / alphas |
