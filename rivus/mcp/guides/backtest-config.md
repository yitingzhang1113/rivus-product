# Backtest Config Overrides

The full accepted-key schema for `run_backtest`'s `config_overrides`
parameter (an object or its JSON-string form, e.g.
`{"instruments": ["BTC"]}` / `'{"instruments": ["BTC"]}'`).

`config_overrides` is validated at the hosted MCP boundary before anything
else runs: both forms produce an identical payload, and a malformed or
non-object string is rejected loudly with `config_overrides must be a JSON
object string` — it is never silently treated as empty.

At the key level, any key not listed below is rejected with the offending key
name(s) named in the error — there is no silent drop of unknown keys. A
handful of identity fields (`strategy_module_path`, `strategy_class_name`,
`strategy_registry_user_id`, `strategy_registry_worldview_id`,
`strategy_source_ref`, `strategy_source_code_hash`,
`strategy_source_version_id`, `strategy_source_rel_path`,
`strategy_runtime_id`) are server-managed and always rejected if a client
sets them — strategy implementation identity comes from your worldview
catalog, never from the caller.

"Worldview inheritance" below means: if you omit the key and a
`worldview_id` resolves, the server fills it from the worldview record; a
value you pass explicitly always wins.

## Machine contract
`get_contract(topic="backtest-config")` returns the revision-stamped machine contract including the canonical `config_overrides` key set (`validation.config_override_keys`).

## Routing / universe selection

| Key | Description | Worldview inheritance |
|---|---|---|
| `instruments` | Canonical instrument symbols to trade (list of strings from `instrument_catalog`). | Derived from the resolved worldview's universe when omitted and neither `instruments` nor `prediction_universes` is set. |
| `worldview_id` | Worldview to derive `instruments` / `prediction_universes` / `reference_instruments` from. | n/a (this is itself the inheritance source). |
| `prediction_universes` | Prediction-market universe **filter objects** (Polymarket/NBA) instead of a static instrument list. NOT venue names — `["polymarket"]` is invalid. See the shape below. | Derived alongside `instruments` from the worldview contract when omitted. |
| `reference_instruments` | Reference feed instruments used to derive `exchange` for a prediction-universe backtest with no static `instruments`. A list of **objects**, not exchange-prefixed venue strings — `["kraken:BTC-USD"]` is invalid. Required (or set `exchange` directly) when a prediction-universe backtest has no static instruments; a non-routable prefix fails downstream in the worker with `cannot derive backtest exchange` (`run_backtest` validates the shape synchronously, not exchange-routability). See the shape below. | Filled from the worldview contract when omitted and the worldview declares reference instruments. |
| `variant_id` | Selects a specific strategy-registry variant to run. Routing-only — never reaches the engine config. | Not inherited; caller-supplied only. |
| `strategy_variant_id` | The engine-facing variant id (distinct from `variant_id`). Normally set by variant resolution, not by the caller. | Filled from the resolved runtime's variant id. |
| `basket_etf_instrument_ids` | Constituent instrument ids for a basket/ETF-style strategy. | Not inherited. |

### Shape of `reference_instruments` and `prediction_universes`

Both are validated synchronously by `run_backtest`, so a wrong shape is
rejected at the call instead of failing ~2 minutes later inside the Batch
worker.

```json
{
  "reference_instruments": [
    {"instrument_id": "BTC", "frequencies": ["1m"]}
  ],
  "prediction_universes": [
    {
      "asset_class": "polymarket_crypto",
      "underlying": "BTC",
      "contract_subtype": "direction",
      "min_duration_minutes": 15,
      "max_duration_minutes": 15,
      "max_contracts": 10
    }
  ]
}
```

`reference_instruments` entries accept either a canonical bare symbol
(`"BTC"`), a routable prefixed id (`"okx_perp:BTC-USDT-SWAP"`), or the object
form above with a non-empty `frequencies` list — validated synchronously by
reusing the worldview loader's own validator (`_validated_reference_instruments`),
so the accepted shape cannot drift from what the worker actually consumes. It
is NOT a list of exchange-prefixed venue strings such as `["kraken:BTC-USD"]`.

`prediction_universes` entries are AND-filter objects over the contract
catalog — the one thing `run_backtest` checks synchronously here is that each
entry is an object, not a bare venue-name string (`["polymarket"]` is
invalid). The filter is **polymorphic on `asset_class`**: a crypto direction
filter (shown above) accepts `underlying`, `contract_subtype`,
`min_duration_minutes`, `max_duration_minutes`,
`min_expiry_days_from_backtest_start`, `max_contracts`, `asset_class`,
`universe_id`; an NBA filter accepts a disjoint key set
(`game_types`/`teams`/`require_bars`); a described-events filter accepts
another (`criteria`/`min_ai_score`). Because the key sets genuinely differ per
`asset_class`, `run_backtest` does not enforce a per-key schema or require
`max_contracts` at submission — an unbounded or per-kind-specific universe is
caught downstream by the worldview/engine's own validation, not rejected here.

## Strategy identity / params

| Key | Description | Worldview inheritance |
|---|---|---|
| `strategy_name` | Registered strategy name (must exist in the strategy registry). Set from the `run_backtest(strategy_id, ...)` argument, not typically overridden here. | n/a |
| `strategy_params` | Strategy constructor kwargs (dict). Unknown keys are dropped if the strategy's `__init__` does not accept `**kwargs`. | Filled from the resolved variant's `config_params` / `strategy_params` for keys not already set by the caller. |

## Engine mode / environment

| Key | Description | Worldview inheritance |
|---|---|---|
| `mode` | Engine mode. Always `"backtest"` on this path. | n/a |
| `exchange` | Execution venue used to route bar fetches (e.g. `"okx"`, `"coinbase"`, `"nba"`, or the backtest-only `"prefix_routed"` sentinel). | Derived from the resolved `instruments` (or `reference_instruments` for a prediction-universe backtest) when omitted; an explicit value always wins. |
| `risk_profile` | Risk config preset: `"conservative"`, `"moderate"`, `"aggressive"`, or `"backtest_parity"`. | Not inherited. |
| `sandbox` | Whether the strategy runs inside the AST-restricted sandbox. | Not inherited. |
| `log_level` | Logging verbosity for the backtest run. | Not inherited. |
| `state_dir` | Directory for engine state persistence. | Not inherited. |
| `user_id` | Overrides the caller's resolved user id for the run. | Not inherited. |
| `backtest_results_subdir` | Overrides the results storage subdirectory. Normally derived from `(user_id, worldview_id, job_id)`. | Derived automatically; rarely set by a caller. |

## Time range / frequency

| Key | Description | Worldview inheritance |
|---|---|---|
| `backtest_start` | Backtest start date (ISO `YYYY-MM-DD`). Set from `run_backtest(start_date, ...)`. | n/a |
| `backtest_end` | Backtest end date (ISO `YYYY-MM-DD`). Set from `run_backtest(end_date, ...)`. | n/a |
| `start_trading_date` | First date the strategy is allowed to trade (warmup ends before this date). | Not inherited. |
| `primary_frequency` | Primary bar frequency (e.g. `"1h"`, `"15s"`). | Resolved from `config_overrides` -> variant `config_params` -> the worldview's `bar_frequency`, in that priority order; failing loud if none resolve. |
| `bar_frequencies` | All bar frequencies the strategy subscribes to. | Resolved together with `primary_frequency` by the same priority order. |
| `max_historical_bars` | Max bars of history the engine keeps in memory. | Engine-calibrated default (`launcher_engine_overrides`) applied when omitted; caller value always wins. |

## Capital / fees / execution

| Key | Description | Worldview inheritance |
|---|---|---|
| `initial_capital` | Starting capital (coerced to `Decimal`). Set from `run_backtest(initial_capital, ...)`. | n/a |
| `fees_bps` | Taker fee in basis points. | Filled from the worldview's `fee_taker_bps` when omitted; falls back to a venue-neutral default if neither the caller nor the worldview supplies one. |
| `slippage_bps` | Simulated slippage in basis points. | Engine-calibrated default applied when omitted; caller value always wins. |
| `limit_order_ttl_bars` | Bars before an unfilled limit order expires. | Engine-calibrated default applied when omitted; caller value always wins. |
| `max_position_pct` | Max position size as a percent of capital (or `null` for no cap). | Not inherited. |
| `max_position_usd` | Max position size in USD. | Not inherited. |
| `execution_policy` | Order execution policy identifier: `market` (default), `limit_at_touch`, `twap`, `limit_retreat`. | Not inherited. |
| `limit_timeout_bars` | Bars an execution-policy limit may rest before the policy stops improving price: `0` aborts on the same bar (cancels the resting limit, no market fallback), `>0` (default `1`) keeps chasing with a limit re-derived from each new bar. Distinct from `limit_order_ttl_bars`. Ignored when `execution_policy` is `market`. | Not inherited. |
| `limit_chase_max_bars` | Bounded variant of the chase above: `null` (default) chases forever per `limit_timeout_bars`; `N` chases for up to `N` unfilled attempts, then aborts (cancels, no market fallback) on attempt `N + 1`. Neither this nor `limit_timeout_bars == 0` ever crosses the spread with a market fill. Ignored when `execution_policy` is `market`. | Not inherited. |
| `market_rule_policy` | Market-rule policy identifier (e.g. tick/lot-size enforcement). | Not inherited. |
| `reconciliation_interval_seconds` | Interval between position/fill reconciliation passes. | Not inherited. |
| `fill_timeout_seconds` | Timeout waiting for an order fill. | Not inherited. |
| `health_port` | Local health-check port for the engine process. | Not inherited. |

## Market microstructure / diming

| Key | Description | Worldview inheritance |
|---|---|---|
| `theo_std_bps` | Theoretical price standard-deviation band, in basis points. | Not inherited. |
| `base_edge_bps` | Base required edge, in basis points, before quoting. | Not inherited. |
| `diming_levels` | Number of price-improvement (diming) levels to quote. | Not inherited. |
| `diming_protection_bps` | Minimum protection, in basis points, between diming levels. | Not inherited. |
| `tick_size` | Instrument tick size override. | Not inherited. |
| `spread_fraction` | Fraction of the spread used for quote placement. | Not inherited. |

## Prediction-market specific

| Key | Description | Worldview inheritance |
|---|---|---|
| `polymarket_dense_bars` | Use densified (gap-filled) historical bars for Polymarket contracts. | Defaults to `true` when omitted and `mode == "backtest"`. |
| `polymarket_data_source` | Polymarket data source: `"live"` or `"rivus"` (in-house durable bars). | Filled from the worldview's declared source when omitted; `rolling_btc*` strategies default to `"rivus"` if neither caller nor worldview sets it. |
| `nba_prices_parquet_path` | Path to a local NBA prices parquet file (research/offline use). | Not inherited. |
| `resolved_contract_specs` | Pre-resolved prediction-market contract specs (advanced; normally resolved internally). | Not inherited. |
| `prediction_universe_preresolved` | Marks `prediction_universes` as already resolved to concrete contracts (advanced; skips server-side resolution). | Not inherited. |

## Alpha / family evaluation

| Key | Description | Worldview inheritance |
|---|---|---|
| `alpha_definition` | A `SignalDefinition` (or its dict form) to evaluate instead of a registered strategy's built-in signal. | Not inherited. |
| `evaluate_alpha_only` | Run only alpha/IC evaluation, skipping full portfolio simulation. | Not inherited. |
| `record_signals` | Record per-bar signal scores for later inspection. | Not inherited. |

## Misc / bookkeeping

| Key | Description | Worldview inheritance |
|---|---|---|
| `record_timeline` | Record the full engine event timeline (debug/diagnostics). | Not inherited. |
| `prod_sim_record_dir` | Directory to record a prod-sim replay trace. | Not inherited. |
| `user_script_path` | Path to a user-authored script strategy (legacy `user_id`-scoped path). | Not inherited. |

## Multi-window batching (`batch_semantics` / `days_per_job`)

These are `run_backtest` arguments, not `config_overrides` keys. **Prefer
`days_per_job` over issuing one `run_backtest` call per window yourself** for
any multi-window request (full IS/OOS history, a long range split into
3/7/14-day chunks, etc.) — it's a single call, the platform dispatches and
tracks every child job, and it avoids exhausting the per-account
concurrent-backtest cap on manually-fired individual calls.

Two batch modes exist, with different eligibility rules for
`prediction_universes`-driven (rolling contract, e.g. Polymarket) strategies:

- `batch_semantics="stateful"` rejects any request whose *resolved* config
  carries `prediction_universes` — including when the strategy's own
  registered defaults resolve to one (as every `rolling_btc_*` /
  Polymarket-rolling-contract strategy does, since those contracts have no
  fixed instrument list). Error: `"stateful backtest batching currently
  requires a static instrument universe"`. No `config_overrides` workaround
  exists; only a static `instruments: [...]` list satisfies this path. This is
  an intentional consequence of checkpoint-chaining, not a defect: stateful
  batching carries a portfolio/position checkpoint from each window into the
  next (ADR-103/ADR-046 Decision 4), which is only well-defined against a
  stable instrument universe — a rolling `prediction_universes` contract set
  has no such stable identity across windows.
- `batch_semantics="independent"` — the correct multi-window path for
  prediction-market pipeline strategies once opted in — requires the strategy
  to opt in. Legacy `StrategyBase` subclasses default to opted-in and opt out
  via `independent_windowing_enabled = False`; pipeline (`Strategy` protocol)
  implementations default to fail-closed and opt IN by implementing
  `flow_framework.v3.pipeline.independent_windowing.IndependentWindowingDeclaring`
  — its `IndependentWindowingDeclaring.supports_independent_windowing()`
  classmethod returning `True` (ADR-088, closing ADR-074 gap (e)). Error if undeclared: `"... does not
  support independent backtest batch windowing ..."`. Eligible today, on
  worldview `polymarket-crypto-btc-direction-15m`:
  `rolling_btc_rich_side_reversal_veto_pipeline_partial_tp`,
  `rolling_btc_rich_side_reversal_veto_pipeline_partial_tp_wide_entry`, and
  `rolling_btc_rich_side_reversal_veto_pipeline_wide_entry` — each carries no
  cross-window state (no overnight position held across a window boundary, no
  capital compounding between windows), so `days_per_job` with
  `batch_semantics="independent"` works for them as a single `run_backtest`
  call.

Net effect: independent-mode eligibility is per-strategy, not universal for
every `prediction_universes`-driven strategy. The three strategies named above
are eligible; `rolling_btc_rich_side_reversal_veto_pipeline_no_tp` and
`..._no_tp_dynmargin` — the still-undeclared siblings that originally
motivated this guidance — and any other pipeline strategy that has not opted
in remain ineligible and still require the manual per-window fallback: skip
`days_per_job` for them and issue individual `run_backtest` calls per window,
batching submissions to stay under the concurrent-backtest cap. `stateful`
batching remains unavailable to the whole `prediction_universes` family
regardless of opt-in status, per the intentional design above.

## Batch grouping (`batch_id`) and job/strategy history

`batch_id` is an optional `run_backtest` argument (not a `config_overrides`
key) for tagging individually-submitted jobs — the manual per-window fallback
used when a strategy is not (yet, or never) eligible for
`batch_semantics="independent"` (see above), or when re-running a subset of
windows. Set the same `batch_id` string on every `run_backtest` call you
consider part of one logical sweep, then retrieve them together with
`list_backtests(batch_id=...)`.

- Rejected at submission if combined with `days_per_job` — the platform
  already assigns `parent_batch_id` on that path; the two would be
  disagreeing identities on one job.
- Basic shape only: non-empty, 1-64 chars, matching the job-id character
  class (alphanumeric, `_`, `-`, starting alphanumeric). The platform does
  **not** interpret, deduplicate, or validate the value's meaning — this is
  caller-trust-boundary data, exactly like `config_overrides`. Two callers
  reusing the same `batch_id` for unrelated sweeps will see each other's jobs
  when filtering; uniqueness is your responsibility.
- `get_backtest_job` echoes `batch_id` back when present (omitted, never
  `null`, when not set).
- `get_backtest_job` also now exposes the existing internal AWS-Batch-OOM
  retry relationship as real fields: `logical_backtest_job_id`,
  `active_attempt_job_id`, `backtest_attempts` (a list of per-attempt rows).
  All three are omitted for a job that has never been OOM-retried.
- `get_strategy`'s `backtest_metrics` block carries a `job_history` list —
  `{job_id, batch_id, created_at, status}` per entry, newest first, capped at
  100 — so you don't need N individual `get_backtest_job` calls to
  reconstruct a strategy's recent activity. As of ADR-141, `list_strategies`
  no longer includes `job_history` in its per-row `backtest_metrics` (an
  unbounded nested list is unsafe to multiply across every row of a page) —
  call `list_backtests(strategy_id=...)` instead for a strategy's job history
  when listing.

## Errors

- Any key not in the tables above is rejected by name — fix the typo or
  remove the key.
- The nine server-managed identity fields listed at the top are always
  rejected if present in `config_overrides`, regardless of value.
- A prediction-universe backtest with no static `instruments` and no
  `reference_instruments` (directly or inherited from the worldview) raises
  "cannot derive backtest exchange" — set `reference_instruments` in
  `config_overrides`, or set `exchange` directly.
