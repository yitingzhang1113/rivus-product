# Strategy Lifecycle via Rivus MCP

## What this does

Takes a user's strategy idea — including arbitrary custom requirements — from
spec to a gated, tradeable strategy. In a `kind="strategy"` campaign the Rivus
cloud worker **implements the strategy code**: a pipeline `Strategy`
(ADR-074's target_intents), backtested and gate-iterated to OOS. Promotion to
paper/live is separate and explicitly gated.

## Prerequisites

- Authenticated (`auth_me`); a worldview (`worldview(action="list"|"create")`).
- Signal sources **must already exist**: accepted alphas (`get_alpha_pool_summary`) and/or promoted models (`list_ml_models`).
- **ML model gate (all lifecycle modes):** a `model_version` in `default_params`/`param_overrides` must be `PROMOTED` (`promote_ml_model`) or `submit_strategy` rejects.
- Tier: `hosted-core`; live execution additionally needs `hosted-live`.
- Campaign verbs are shared across all lifecycles — see the index guide.
## Tools

| Tool | One line |
|---|---|
| `start_research_campaign(kind="strategy", worldview_id, launch_spec, campaign_id?, confirmed?)` | Launch a cloud strategy-development campaign; `launch_spec` is the StrategySpec |
| `submit_user_code(artifact_type="strategy", artifact_id, source_code, rel_path, class_name, worldview_id?)` | Store reviewed user-owned strategy source and return an immutable `source_ref` |
| `get_user_code(source_ref)` | Read the immutable source body + metadata for a `source_ref` |
| `submit_strategy(strategy_id, worldview_id, class_name, source_ref, lifecycle_mode?)` | Register the stored strategy source in the worldview catalog |
| `run_backtest(strategy_id, start_date, end_date, initial_capital, config_overrides?)` | Queue a hosted backtest job for a registered strategy |
| `get_backtest_job(job_id, log_tail?)` | Poll durable job status/summary (use instead of AWS Batch/S3) |
| `get_backtest_artifacts(job_id, artifact, limit?, offset?, timeline_table?)` | Read trades / round_trips / equity_curve / timeline for a job |
| `get_artifact_ticket(job_id, artifact, artifact_name?)` / `get_artifact_chunk(job_id, artifact, offset?, length?, ticket_id)` | Single-use ticket + chunked download for binary artifacts; archive per `result-archive.md` |
| `list_backtests(strategy_id?, source?, since?, until?, limit=?, offset=?)` | List the caller's backtest jobs (envelope + `by_status` counts); filters compose and support most-recent paging |
| `cancel_backtest(job_id)` | Cancel a queued or running backtest job (or independent-batch parent); no-op on an already-terminal job |
| `get_strategy(strategy_id)` | Lifecycle state (NOT a liveness signal — see `runtime`/`get_strategy_status`), `backtest_metrics` (recorded measurements, no gate verdict), runtime status, resolved `effective_params`, `source` pointer (`source_ref` for `get_user_code`; `null` for a builtin/SDK class) |
| `get_strategy_status(strategy_id, mode?)` | Running/durable engines (`mode` = `paper`/`live`; omit = both) |
| `get_paper_strategy_status(strategy_id)` / `start_paper_strategy(strategy_id)` | Aliases for `get_strategy_status(..., mode="paper")` and `start_strategy(..., mode="paper")` |
| `list_strategies(worldview_id?, lifecycle_state?)` | Strategy registry view incl. `source`, `is_running`/`active_engine_count` (liveness, not `lifecycle_state`), minus the detail-only `runtime` / `effective_params` |
| `list_active_engines(mode?, status?)` | Every non-terminal paper/live engine across all of the caller's strategies, one shared-projection call — no per-strategy `get_strategy_status` loop needed. Admin-only `list_all_engines()` widens this to every tenant's engines incl. terminal ones, with `desired_state`, current lease and trade/PnL aggregates; `TIER_NOT_ALLOWED` otherwise |
| `promote_strategy(strategy_id, to="live")` | Live capital transition; requires out-of-band human approval |
| `start_strategy(strategy_id, mode="paper"|"live")` | Start/restart realtime engine after backtest (default paper) |
| `strategy_action(strategy_id, action)` | `pause`, `resume`, `stop`, `retire`, `demote` |
## Happy path
1. Gather requirements. Call `start_research_campaign(kind="strategy",
   worldview_id=…, launch_spec={objective, signal_sources, portfolio, risk,
   execution, capital, requirements, …})`. Default authoring composes
   `CrossSectionalStrategy -> IdentityForecaster -> TopNConstructor(n_long, n_short, gross_exposure)`;
   request `flow_framework.v3.pipeline.osqp_portfolio_constructor.OsqpPortfolioConstructor`
   with lowercase `osqp`, `quadratic programming`, or `mean-variance` requirements.
2. Expect `needs_interview` on first attempt — the server converts every
   freeform requirement into a testable acceptance criterion and asks about
   anything ambiguous. Relay questions verbatim, submit answers with
   `answer_interview(campaign_id, answers)` (capital and risk answers need the
   user's actual words), then retry with the `campaign_id`. Drafts persist
   across sessions (expire after 7 days).
3. The response returns the compiled brief — spec, acceptance criteria, cost
   estimate — plus a `brief_token`. Show it to the user; when they agree,
   retry with `confirmed=true` and the `brief_token`.
4. Poll `get_research_campaign(campaign_id)`: the loop ledger shows each
   authoring/backtest iteration and its gate results. The worker amends until the
   IS gates pass, then freezes the candidate and runs OOS exactly once.
   `steer_research_campaign` redirects; `stop_research_campaign` ends early.
5. On `COMPLETED`: `get_strategy(strategy_id)` → report the recorded `backtest_metrics` and acceptance-criteria results to the user.
6. For direct submissions, call `run_backtest` after `submit_strategy` with the
   worldview universe and real fee/capital overrides before promotion.
7. When the user asks to paper-trade: `start_strategy(strategy_id)` (default
   `mode="paper"`) ensures a paper deploy variant, launches, sets
   `lifecycle_state=PAPER`. No `promote_strategy(to="paper")`.
8. `promote_strategy(to="live")` enforces no performance threshold (ADR-106)
   and, as of ADR-126, no lifecycle-state precondition. Requires only a broker
   with a live execution path, then returns `HUMAN_APPROVAL_REQUIRED` naming
   Rivus UI as the approval channel; retry with `approval_code=…`. Accepted
   risks: (a) an already-`LIVE`/`RETIRED` strategy can relaunch — confirm
   state via `get_strategy` first; (b) a never-paper-launched strategy sizes
   live capital from the paper-capital default — confirm `initial_capital`.

## States & blockers

`lifecycle_state` (`get_strategy`/`list_strategies`) is exactly 4 values,
amending ADR-031/ADR-106: `BACKTEST → PAPER → LIVE`, `RETIRED` reachable from
any. The prior IS/OOS split (`DRAFT`/`BACKTESTING`/`IS_PASSED`/`OOS_VALIDATED`)
and PAUSED are gone — IS/OOS progress lives in `backtest_metrics`/job
history; a paused deploy is `PAPER`/`LIVE` + `run_state=STOPPED`. Step 4's
campaign progression still uses the old 5-value vocabulary, in campaign meta.

`run_state` (same 4 tools, orthogonal to `lifecycle_state`): `RUNNING` /
`STOPPED` (paused) / `RECOVERING` (crashed, ADR-115 watchdog pending) /
`NEEDS_ATTENTION` (terminal status the watchdog will never resume, e.g.
`failed`, with stale operator intent — needs an explicit `resume`) / `IDLE`
(never launched / no engine evidence). `resume` requires `PAPER`/`LIVE` +
(`STOPPED`, `IDLE`, or `NEEDS_ATTENTION`) — never `RUNNING` (already live) or
`RECOVERING` (the watchdog owns that restart).

`promote_strategy(to="live")` checks no lifecycle state (ADR-126) — any state,
including `LIVE`/`RETIRED`, is promotable; see step 8's risks. `demote` is
`LIVE`-only (back to `PAPER`), waits for flat positions. Blockers: `GATE_FAILED`
(broker execution path — never performance/lifecycle), `HUMAN_APPROVAL_REQUIRED`
(live only), `POSITIONS_NOT_FLAT` (demote).

## Rules

- Never promote on the user's behalf without an explicit ask, and never attempt to bypass a blocker — report it.
- For direct submissions, call `submit_user_code(artifact_type="strategy")` first and pass `source_ref` to `submit_strategy`; the source must define a pipeline `Strategy` with target_intents(ctx, portfolio) — never `StrategyFlow` or `StrategyBase`, and never runnable per-user source in docs.
- OOS runs once per frozen candidate; if it fails, the fix is a new candidate, not re-tuning against the same OOS window.
- Strategy code executes only in Rivus cloud sandboxes; you never receive it.
- Research OOS gates may be tightened, never loosened below worldview minimums; govern campaign admission only, not promotion.

## Machine contract
`get_contract(topic="strategy", worldview_id=…)` returns the revision-stamped machine contract for this guide's authoring rules (`allowed_data`, `runtime_rules`, `validation`, `product_defaults`).

## Errors

| Code | Recovery |
|---|---|
| `NEEDS_INTERVIEW` | Ask the user, submit via `answer_interview`, retry with the draft `campaign_id` |
| `USER_CONFIRMATION_REQUIRED` | Show the brief to the user; retry with `confirmed=true` + the `brief_token` after they agree |
| `ANSWER_PROVENANCE_REJECTED` | A capital/risk answer needs the user's actual words — ask them |
| `INVALID_SPEC` | Fix the named field; a missing signal source means run alpha mining / ML research first |
| `GATE_FAILED` | Report the named blocker (lifecycle state or broker execution path); new campaign or amended spec for a campaign-stage failure |
| `HUMAN_APPROVAL_REQUIRED` | Point the user at their verified approval channel (Rivus UI always; email when configured — Telegram is unavailable); retry after approval (with `approval_code` if they give you one) |
| `QUOTA_EXCEEDED` / `TIER_NOT_ALLOWED` | Report compute/quota limits to user |
| `TICKET_EXPIRED` | Ticket consumed/expired — re-request with `get_artifact_ticket` |
