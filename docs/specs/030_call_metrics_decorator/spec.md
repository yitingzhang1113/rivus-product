# Spec 030: Generic `@track` decorator for per-function latency/success/error metrics

**Status**: Proposed (unassigned)
**Date**: 2026-08-25
**Priority**: Medium
**Type**: Feature request
**Depends on**: none — `prometheus_client` is already a dependency; `/metrics`
already exists and is already scraped by the dev Prometheus/Grafana stack.

## Start Here — What to Learn First

If you haven't touched this codebase's metrics before, work through these in
order before writing any code. Everything in step 1-3 already exists in this
repo — read it, don't reimplement it.

1. **The exact pattern you're generalizing.** Read `rivus/mcp/tools.py`'s
   `_log_tool` decorator top to bottom (~40 lines). It already does
   per-function timing + status + Prometheus recording, just coupled to
   MCP's `{"ok": ...}` return envelope. This spec is the same idea,
   decoupled from that envelope so it works on any function.
2. **How `/metrics` is exposed and why the registry is special.** Find the
   `@app.get("/metrics")` route in `rivus/server.py` and the
   `CollectorRegistry` it reads from — it's a dedicated registry, not
   `prometheus_client`'s global default. Read the comment explaining why
   (test isolation: FastAPI's `TestClient` re-imports this module across
   tests, and a shared global registry would raise duplicate-metric errors).
   Your new decorator must register against that same dedicated registry.
3. **The style conventions for metric code here.** Read the module docstring
   of `rivus/ws_metrics.py` in full. Two rules matter most: (a) **failure
   isolation** — a metrics bug must never break the function it's observing,
   always `try/except` around the recording call; (b) **cardinality
   discipline** — labels must come from a bounded, static set (function
   names), never user-controlled input.
4. **Prometheus metric types, if new to you.** You only need two:
   - [Counter](https://prometheus.io/docs/concepts/metric_types/#counter) — a
     number that only goes up (e.g. call count).
   - [Histogram](https://prometheus.io/docs/concepts/metric_types/#histogram) —
     a distribution you can later compute rates/averages/percentiles from
     (e.g. latency).
   - The [Python client library docs](https://github.com/prometheus/client_python)
     show the exact `Counter(...)`/`Histogram(...)` API this repo uses.
5. **Python decorator mechanics, if new to you.**
   - [`functools.wraps`](https://docs.python.org/3/library/functools.html#functools.wraps) —
     preserves the wrapped function's name/docstring/signature; without it,
     `fn.__qualname__` (your metric label) would report the wrapper's name,
     not the real function's.
   - [`inspect.iscoroutinefunction`](https://docs.python.org/3/library/inspect.html#inspect.iscoroutinefunction) —
     needed because this decorator must work on both `def` and `async def`
     (MCP tools are sync, but most of this app is `async`).
   - [Real Python: Primer on Python Decorators](https://realpython.com/primer-on-python-decorators/) —
     a full tutorial if decorators themselves are new to you, including the
     sync/async wrapping pattern this spec needs.

Once you can explain, in one sentence, why `@_log_tool` uses a dedicated
registry instead of the Prometheus default one, you're ready to start.

## Goal

`rivus/mcp/tools.py` already has a working per-function metrics decorator
(`@_log_tool`) that times every MCP tool call, derives a success/error
status, and records it via `record_mcp_call()` into a Prometheus
`Counter{tool, status}` + `Histogram{tool}` pair — visible today on `/metrics`.
It only works for the 18 MCP tool functions because it's coupled to their
`{"ok": ...}` envelope return convention.

Generalize that exact pattern into one small, reusable `@track` decorator
that any function — HTTP route, worker task, arbitrary helper — can apply to
get call counts by outcome and a latency distribution, with zero new
infrastructure: same `prometheus_client` library, same `/metrics` endpoint,
same Grafana dashboard already running at `localhost:3000`.

## Interface — Input / Output Contract

This is the black-box contract the next engineer implements against. The
decorator takes no configuration arguments — it is purely a wrapper.

**Input**

- `@track` applied directly to a `def` or `async def` function — no
  parameters, no config:
  ```python
  @track
  def send_message(user_id: str, text: str) -> ChatResponse: ...

  @track
  async def run_backtest_job(job_id: str) -> BacktestResult: ...
  ```
- The wrapped function's own arguments/return value/exceptions pass through
  completely unchanged — `@track` never inspects, mutates, or logs argument
  values (unlike `@_log_tool`, which formats args for a debug log; that's
  explicitly not part of this contract — see Out of Scope). The only thing
  read from the function is its static `__qualname__`, used as the `fn`
  label.

**Output — side effects per call**

Exactly two Prometheus instruments are updated, once per invocation,
regardless of success or failure:

| Instrument | Type | Labels | Value written |
|---|---|---|---|
| `call_total` | Counter | `fn`, `status` | +1, `status="ok"` on normal return, `status="error"` on any raised exception (the exception itself still propagates to the caller — `@track` never swallows it) |
| `call_duration_seconds` | Histogram | `fn` | wall-clock seconds via `time.monotonic()`, recorded in a `finally` so it fires on both success and error |

**Output — what `/metrics` exposes**

Once a decorated function has been called at least once, `curl
localhost:8000/metrics` includes lines shaped like:

```
call_total{fn="rivus.routes.chat.send_message",status="ok"} 42
call_total{fn="rivus.routes.chat.send_message",status="error"} 3
call_duration_seconds_bucket{fn="rivus.routes.chat.send_message",le="0.1"} 40
call_duration_seconds_bucket{fn="rivus.routes.chat.send_message",le="0.5"} 44
call_duration_seconds_bucket{fn="rivus.routes.chat.send_message",le="+Inf"} 45
call_duration_seconds_sum{fn="rivus.routes.chat.send_message"} 12.4
call_duration_seconds_count{fn="rivus.routes.chat.send_message"} 45
```

**Output — what a dashboard consumer queries**

No new panel is required to be built (see Out of Scope), but any consumer
(Grafana, ad-hoc PromQL, a future Datadog forward) derives:

- avg latency: `rate(call_duration_seconds_sum{fn="..."}[5m]) / rate(call_duration_seconds_count{fn="..."}[5m])`
- error rate: `rate(call_total{fn="...",status="error"}[5m]) / rate(call_total{fn="..."}[5m])`
- raw call volume: `rate(call_total{fn="..."}[5m])`

## Acceptance Criteria

1. A new decorator (module path builder's choice, e.g. `rivus/call_metrics.py`)
   applies to both `def` and `async def` functions.
2. Registers exactly two instruments against the **app's existing metrics
   registry** (the dedicated `CollectorRegistry` already used in
   `rivus/server.py`, not the global default — required for the test-isolation
   reason documented at `rivus/server.py:1466`, since FastAPI's TestClient
   re-imports `rivus.server` across tests):
   - `Counter{fn, status}` — status is `"ok"` on normal return, `"error"` on
     any raised exception. No coupling to any particular return envelope —
     this must work on arbitrary functions, unlike `@_log_tool`.
   - `Histogram{fn}` — wall-clock duration via `time.monotonic()`.
3. The `fn` label is always the decorated function's static `__qualname__` —
   never a user-controlled string — so cardinality stays bounded by the
   number of decorated call sites, matching the cardinality-discipline
   convention documented in `rivus/ws_metrics.py`.
4. Failure isolation: a bug inside the metrics-recording path (registry
   error, label mismatch) must never propagate out of the wrapper and break
   the wrapped function — same try/except-and-log convention already used by
   `record_mcp_call()` / every `record_*` helper in `rivus/ws_metrics.py`.
5. `/metrics` exposes `call_total{fn=...,status=...}` and
   `call_duration_seconds_bucket{fn=...}` for any decorated function after
   it's been called at least once.
6. Avg latency and error rate are computable directly from the two
   instruments with standard PromQL, documented in the spec's follow-up
   notes (not a new Grafana panel — reuse the existing dev dashboard):
   - avg latency: `rate(call_duration_seconds_sum[5m]) / rate(call_duration_seconds_count[5m])`
   - error rate: `rate(call_total{status="error"}[5m]) / rate(call_total[5m])`
7. Unit tests cover: a sync function success path, a sync function raising,
   an async function success path, an async function raising — asserting the
   counter/histogram values after each, not just that no exception escaped.

## Out of Scope

- Migrating `@_log_tool` / the 18 existing MCP tool call sites to the new
  decorator — that's a separate, deliberate follow-up so this spec doesn't
  touch a working, tested call path.
- Datadog wiring or log forwarding — currently disabled repo-wide
  (`datadog_enabled` unset in both prod/staging tfvars); a separate decision
  already discussed and not gated on this feature.
- Any new Grafana dashboard/panel beyond documenting the two PromQL queries
  above — the existing dev dashboard at `localhost:3000` is sufficient.
- Distributed cross-service request tracing (`ddtrace`) — separate track,
  not a per-function metrics concern.
