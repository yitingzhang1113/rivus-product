# Live Execution via Rivus MCP

## What this does

Runs the production trade loop for a strategy in `PAPER` or `LIVE`. Rivus
owns predictions, strategy state, risk-policy evaluation, and trade intents;
a broker MCP (Robinhood, IBKR) owns account state, order preview, and order
placement. You are the courier between the two — broker credentials never
touch Rivus.

## Prerequisites

- Authenticated (`auth_me`); tier `hosted-live` (granted after readiness
  passes).
- A strategy in `PAPER` or `LIVE` (`get_strategy`).
- A connected broker MCP for the same account.

## Tools

> Availability: these five live-execution tools are registered on the hosted
> MCP catalog. Access is bearer-authenticated and every tool enforces
> per-user engine ownership; the `hosted-live` tier gate (`TIER_NOT_ENABLED`,
> backed by persisted readiness state) is still future work, so readiness
> from `check_integration_readiness` is advisory today.
>
> ADR-049: state reporting and trade-intent delivery are two independent
> calls, not one. `get_trade_intents` is a pure read — it never rejects for
> staleness and can be called before you have ever reported anything.
> `report_strategy_execution_state` is the only call that ingests order
> events and is still gated by the snapshot-freshness rail.

| Tool | One line |
|---|---|
| `check_integration_readiness(workspace_id, broker)` | Verify the Rivus-side integration contract before the first loop |
| `get_strategy_sync_requirements(engine_id, broker, cursor)` | What broker state Rivus needs this cycle |
| `get_trade_intents(strategy_id, mode, broker)` | Pure read: pending trade intents, superseded ids, halt directive, staleness metadata |
| `report_strategy_execution_state(strategy_id, mode, broker, broker_snapshot, order_events, order_events_complete_as_of, cursor)` | Ingest broker snapshot + order events; persist report state |
| `record_execution_events(engine_id, broker, execution_events)` | Report what actually happened at the broker |

`get_trade_intents` also returns an `activity` object for clients that cannot
read engine logs directly. It separates strategy-engine liveness from broker
executor reporting:

- `activity.last_activity` summarizes the freshest visible engine activity, for
  example a strategy-evaluated event with `evaluation_state` and
  `signal_count`, or a live `worker_runtime` observation for a Batch engine.
- `activity.last_engine_activity_at` and `activity.engine_activity_overdue`
  describe strategy-engine activity only.
- `activity.last_executor_report_at` mirrors `last_reported_at`; it stays null
  until `report_strategy_execution_state` writes a broker-state report.
- `activity.executor_report_overdue` and `activity.state_report_status` describe
  broker/executor report freshness only. `activity.activity_status` combines the
  two views, including `engine_running_without_executor_report` when the engine
  is alive but no broker/executor report has arrived yet.
- `activity.outbox_routed` reports whether the strategy's effective params
  actually route execution through this outbox at all (ADR-045/050 —
  `execution_owner=user_agent`/`signal_delivery=mcp_pull`, or venue-aware
  routing). Most paper/live strategies do **not** opt into this outbox — they
  execute in-engine and their fills are visible via `get_engine_trades`, not
  here. When `outbox_routed` is confirmed `false`, `activity.activity_status`
  is `engine_active_self_executing` or `self_executing_no_outbox` instead of
  the `*_executor_report*` values above — an empty `trade_intents` list there
  is expected, not a stalled executor. `outbox_routed` is `null` when the
  strategy record itself cannot yet be resolved (e.g. before any report).

## Happy path (one cycle)

1. `check_integration_readiness(workspace_id, broker)` — first run only;
   resolve any blockers it returns.
2. `get_strategy_sync_requirements(engine_id, broker, cursor)`.
3. `get_trade_intents(strategy_id, mode, broker)` — see what the strategy
   wants executed right now. Safe to call on every cycle, even before the
   first report; check `halt` first.
4. Fetch the requested snapshot (positions, open orders, recent order events)
   from the **broker MCP**, then place orders per the intents you received.
   **Execution policy is between you and the user** — agree up front whether
   you auto-execute intents through the broker MCP or present each trade for
   approval first; Rivus does not enforce either mode. When you do place
   orders, respect intent limits exactly (side, quantity, price bounds).
5. `report_strategy_execution_state(…)` with the broker snapshot and any
   fills/cancels observed — on a regular cadence even with zero events, since
   this is what keeps `state_report_overdue` from going stale server-side.
6. `record_execution_events(…)` with fills/rejects/cancels (and explicitly
   skipped intents, so Rivus state stays truthful).
7. Persist the returned `cursor` for the next cycle.

## States & blockers

The loop serves a strategy whose lifecycle state is `PAPER` or `LIVE` (see
`rivus://guides/strategy-lifecycle`). Common blockers: `SYNC_STALE` (broker
snapshot too old — refetch; applies to `report_strategy_execution_state`
only, never to `get_trade_intents`), `RISK_HALT` (Rivus risk policy paused
intents — report to user, do not trade). A read never fails on staleness — it
sets `state_report_overdue: true` instead, so the halt directive is always
reachable. The `cursor` is an idempotent continuation token: if yours is
stale (e.g. another session reported for this run), the next
`get_strategy_sync_requirements` call simply returns the current one.

## Rules

- Never send broker credentials or API secrets to Rivus MCP.
- Never place an order without a current trade intent authorizing it, and
  never modify intent quantities or prices.
- If `report_strategy_execution_state` rejects the report, fix the data and
  retry — do not trade on stale state.
- On any ambiguity between broker state and Rivus state, stop and report; do
  not reconcile by guessing.

## Machine contract
`get_contract(topic="live-execution")` returns the revision-stamped machine contract for this guide's authoring rules (`allowed_data`, `runtime_rules`, `validation`, `product_defaults`).

## Errors

| Code | Recovery |
|---|---|
| `AUTH_REQUIRED` | Re-run the OAuth flow |
| `TIER_NOT_ENABLED` | Run `check_integration_readiness` and resolve all blockers it returns before retrying |
| `NOT_FOUND` (engine_id) | Confirm via `get_strategy_run_history`; engine id may be stopped, wrong, or belong to another user |
| `SYNC_STALE` | Refetch broker snapshot, resend to `report_strategy_execution_state` |
| `RISK_HALT` | Report to user; resume only after Rivus clears the halt |
