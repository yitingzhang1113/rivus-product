# Alpha Mining via Rivus MCP

## What this does

Launches a Rivus cloud research campaign (`kind="alpha"`) that loops
*hypothesize → implement → evaluate → judge*: the cloud worker writes
per-user `AlphaFamily` code, evaluates information coefficient on real
market data, and admits survivors into the user's Alpha Pool. You launch,
monitor, and steer; the cloud worker does the research.
## Prerequisites

- Authenticated (`auth_me` returns your user).
- A worldview: `worldview(action="list")`, or `worldview(action="create",
  params=…)` when the user gives a new objective/universe. When creating one,
  first call `instrument_catalog(asset_class=…)` and choose `universe` (and
  optional `reference_instruments`) from its canonical `instrument_id` results
  — the server rejects any symbol not in the catalog, so do not hand-type
  source-prefixed ids.
- Tier: `hosted-core` (default). Campaign verbs are shared across all
  lifecycles — see the index guide for `start/get/list/steer/stop_research_campaign`.

## Tools

| Tool | One line |
|---|---|
| `start_research_campaign(kind="alpha", worldview_id, launch_spec, campaign_id?, confirmed?)` | Launch a cloud alpha-mining campaign |
| `validate_formula_alpha(formula, lookback_bars)` | Side-effect-free FormulaEngine preview: canonical form, hash, fields |
| `dedup_alpha_context(worldview_id, source?, description?, formula?, allowed_data?, campaign_id?)` | Read-only duplicate-risk verdict (low/medium/high/exact) + top-k similar factors |
| `submit_formula_alpha(campaign_id, loop_num, worldview_id, alpha_id, title, hypothesis, formula, lookback_bars, universe, is_start, is_end, implementation_plan, alpha_logic, bar_frequency)` | Submit one formula alpha and dispatch IS evaluation |
| `submit_alpha(campaign_id, loop_num, worldview_id, alpha_id, title, hypothesis, alpha_family_code, alpha_family_class, universe, is_start, is_end, implementation_plan, alpha_logic, bar_frequency)` | Submit one hand-authored `AlphaFamily` class and dispatch IS evaluation |
| `dispatch_eval(alpha_family, universe, is_start, is_end, campaign_id, loop_num, bar_frequency, alpha_source_ref?, admission_phase?)` | Standalone IC eval dispatch (call directly only for OOS admission) |
| `poll_compute_job(job_id)` | Poll a compute-eval job to a terminal status |
| `get_alpha_pool_summary(worldview_id, limit?)` | Accepted alphas with IC metrics |
| `get_alpha_pool_entry(worldview_id, alpha_id)` | One alpha's full metrics + rejection reason |

**Deprecated aliases (ADR-031 Phase 4):** `start_alpha_mining`,
`get_alpha_mining_campaign`, `list_alpha_mining_campaigns` still work — prefer
the unified `start/get/list_research_campaign` verbs.
## Happy path

1. `worldview(action="list", params="{}")` → pick `worldview_id`. To create a
   new one: `instrument_catalog(asset_class=…)` → select canonical symbols →
   `worldview(action="create", params={"universe": [...], ...})`.
2. `start_research_campaign(kind="alpha", worldview_id=…, launch_spec={…})`.
3. If `needs_interview`: ask the user the returned questions, submit with
   `answer_interview(campaign_id, answers)`, retry with the `campaign_id`.
4. The response returns the compiled campaign brief + `brief_token` — show
   the brief to the user; when they agree, retry with `confirmed=true` and
   the `brief_token`.
5. Poll `get_research_campaign(campaign_id)`: the loop ledger shows each
   loop's hypothesis, implementation ref, IC metrics, and verdict, plus
   progress counters. Use `steer_research_campaign` to redirect the next loop
   or adjust `max_loops`/`target_accepted_count`; `stop_research_campaign` to
   end early.
6. On `COMPLETED`: `get_alpha_pool_summary(worldview_id)` → report accepted
   alphas. Drill into one with `get_alpha_pool_entry(worldview_id, alpha_id)`
   for its `peak_ic`/`peak_ir`/`residual_ic`, coverage, and verbatim
   `pool_status_reason`.

**Local-research alternative** (one hand-authored alpha, no autonomous
miner): steps 2-6 above hand the campaign to the cloud agent worker, which
writes its own hypotheses — you cannot point it at a specific alpha you
already wrote. For a hand-authored `AlphaFamily` you already have, call
`start_research_campaign(kind="alpha", worldview_id=…)` **bare** (no
`launch_spec` answers, never `confirmed=true`) — it mints an
`INTERVIEW`-state draft already persists a real campaign record owned by
your `user_id`. Take the returned `campaign_id`, then call `submit_alpha(campaign_id,
loop_num=1, worldview_id, alpha_id, title, hypothesis, alpha_family_code,
alpha_family_class, universe, is_start, is_end, implementation_plan,
alpha_logic, bar_frequency)` — persists your source, records the proposal,
dispatches IS evaluation, returns a `job_id` to `poll_compute_job` until
terminal. Mutually exclusive with the miner path per campaign: once
confirmed/launched a campaign gets a driver session, and further
`submit_alpha` calls on that `campaign_id` must come from that session — an
unconfirmed draft never reaches that state.

## States & blockers

Campaign: `INTERVIEW → READY_FOR_CONFIRMATION → QUEUED → RUNNING → COMPLETED | FAILED | STOPPED`.
Each loop: `HYPOTHESIZING → IMPLEMENTING → EVALUATING → JUDGED`.
Alpha artifact: `PROPOSED → EVALUATING → ACCEPTED | REJECTED | ERROR`.
Acceptance thresholds come from the worldview's `alpha_criteria` — they are
not negotiable from the client side.

## Rules

- The worldview is authoritative for universe and IS/OOS dates; do not pass a
  separate universe.
- `submit_alpha`/`dispatch_eval`/`poll_compute_job` are reachable by any
  full-scope session, same tier as `submit_formula_alpha`. Use `submit_alpha`
  when the signal cannot be expressed as a formula string; prefer
  `submit_formula_alpha` when it can.
- Before submission, call `validate_formula_alpha("$close - $low", 5)`. Valid
  formulas return `canonical_formula`, `formula_hash`, `class_name`,
  `feature_name`, and `required_fields`; no campaign state is written. Then
  call `dedup_alpha_context(...)`; resolve high-risk or exact-duplicate
  verdicts with the user before submitting.
- Formula alphas may reference `$close`, `$high`, `$low`, `$open`, `$volume`,
  registered operators (`tsmean`, `safediv`, `rank_s`, `zscore_s`, pure
  `np.<fn>` math). Output must be one 1D score per instrument; bare rolling
  2D windows are invalid unless reduced to a cross-section.
- `submit_formula_alpha` is IS-only. Do not pass `oos_start` or `oos_end`;
  a whitespace-only duplicate formula in one campaign is rejected by
  `formula_hash`.

## Machine contract
`get_contract(topic="alpha-mining", worldview_id=…)` returns the revision-stamped machine contract for this guide's authoring rules (`allowed_data`, `runtime_rules`, `validation`, `product_defaults`).
## Errors

| Code | Recovery |
|---|---|
| `AUTH_REQUIRED` | Re-run the OAuth flow, then `auth_me` |
| `NEEDS_INTERVIEW` | Ask the user, submit via `answer_interview`, retry |
| `USER_CONFIRMATION_REQUIRED` | Show the brief to the user; retry with `confirmed=true` + the `brief_token` after they agree |
| `ANSWER_PROVENANCE_REJECTED` | A capital/risk answer needs the user's actual words — ask them |
| `QUOTA_EXCEEDED` | Report to user; do not retry automatically |
| `WORKER_UNAVAILABLE` | Retry once after a minute; then surface to user |
| formula `disallowed function` / `disallowed numpy function` | Replace the call with a registered FormulaEngine operator or allowlisted pure `np.<fn>` |
| `lookback_bars must be a positive integer` | Send an integer large enough for the longest rolling window |
| formula `returned array with shape ... expected 1D` | Add a time-series or cross-sectional reduction so the output is one score per instrument |
