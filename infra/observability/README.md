# observability (shared)

Cross-cutting logging/metrics/tracing conventions used by **both** Product
(this repo's `rivus/server.py`, MCP tools, routes) and Private (the monorepo's
`flow_framework`, workers) — the one exception to "Product never imports
Private source" (ADR-208), because this package must never import engine,
strategy, or worker-internal code itself. It only defines conventions (log
field names, metric naming, span/context helpers) that both sides format
their own logs/metrics against.

Rule for anything added here: if a change to this package would require
importing anything from `flow_framework`, a worker, or strategy/alpha code,
it belongs in one of those places instead, not here.

The monorepo consumes this via the same `external/rivus-product` git
submodule as `infra/` and `ui/` (symlinked at its repo root as
`observability/`) — not a copy, not the compiled `rivus_platform` wheel.

Currently a scaffold: no shared convention has been ported here yet.
`rivus/worker/runtime_observability.py` (monorepo) is the concrete candidate
once its Product-only pieces (currently imported directly by `rivus/mcp/tools_*.py`)
and its worker-only pieces are actually separated — do that split before
moving code in, not the whole file wholesale.
