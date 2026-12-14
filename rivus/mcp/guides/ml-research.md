# ML Research via Rivus MCP

## What this does

Launches a Rivus cloud research campaign (`kind="ml"`) with the same loop as
alpha mining — *hypothesize → implement → evaluate → judge*: the cloud worker
proposes experiments, may author per-user feature-family and label-transform
code in the user's workspace, runs bounded training jobs on cloud compute,
diagnoses results against the worldview's `ml_criteria`, and registers models
that pass. Promotion makes a registered model consumable by the user's
strategies.

## Prerequisites

- Authenticated (`auth_me`).
- A worldview with training data coverage (the interview will tell you if
  coverage is insufficient).
- Tier: `hosted-core`. Campaign verbs are shared across all lifecycles — see
  the index guide.

## Tools

| Tool | One line |
|---|---|
| `start_research_campaign(kind="ml", worldview_id, launch_spec, campaign_id?, confirmed?)` | Launch a cloud ML research campaign |
| `list_ml_models(worldview_id?, limit?)` | Registered models |
| `get_ml_model(model_id)` | Diagnostics verdict, gate report, lineage |
| `get_ml_diagnostics(model_id)` | On-demand diagnostics for a trained model |
| `get_ml_training_setup(worldview_id?)` | Training-readiness check and bounded setup |
| `check_signal_coverage(worldview_id, alpha_signal_ids?, window_start?, window_end?)` | Per-alpha persisted-signal coverage vs. the training window |
| `start_ml_training(params_json)` | Start one validated training job |
| `list_ml_jobs(limit?)` / `get_ml_job(job_id)` | Read hosted training-job state |
| `promote_ml_model(model_id, worldview_id)` | Gate-checked promotion (per-worldview); strategies can then consume the model |

## Happy path

1. Resolve `worldview_id` via `worldview(action="list")`.
2. `start_research_campaign(kind="ml", worldview_id=…, launch_spec={…})`.
3. If `needs_interview`: ask the user, submit via
   `answer_interview(campaign_id, answers)`, retry with the `campaign_id`.
4. The response returns the compiled campaign brief + `brief_token` — show
   the brief to the user; when they agree, retry with `confirmed=true` and
   the `brief_token`.
5. Poll `get_research_campaign(campaign_id)`: each loop-ledger entry shows
   the experiment hypothesis, any authored code refs, training metrics, and
   verdict. `steer_research_campaign` redirects the next experiment;
   `stop_research_campaign` ends early.
6. When `COMPLETED`: `list_ml_models(worldview_id)` → `get_ml_model(model_id)`
   to review the final registered model.
7. If the user wants it usable by strategies:
   `promote_ml_model(model_id, worldview_id)`. On `GATE_FAILED`, report the
   gate report — do not retry with different arguments.

## States & blockers

Campaign: `INTERVIEW → READY_FOR_CONFIRMATION → QUEUED → RUNNING → COMPLETED | FAILED | STOPPED`.
Each loop: `HYPOTHESIZING → IMPLEMENTING → EVALUATING → JUDGED`.
Model: `PROPOSED → TRAINING → DIAGNOSING → REGISTERED → PROMOTED`, with
`REJECTED` (failed diagnostics/gates) and `ARCHIVED` (superseded) exits.
Common blockers: `GATE_FAILED` (metrics below `ml_criteria`),
`INSUFFICIENT_DATA` (worldview lacks history for the requested horizon).

## Rules

- Training, feature, and label code runs only in Rivus cloud sandboxes under
  the user's namespace — never ask for or handle raw training data locally.
- The campaign owns the experiment loop. `start_ml_experiment` remains an
  internal worker action; the hosted catalog also exposes bounded training
  setup, launch, and job-read tools for user-directed ML work. Do not use those
  tools to duplicate a running campaign loop.
- Never present a `REGISTERED` model as production-ready; only `PROMOTED`
  models are consumable by strategies.
- Before selecting `alpha_signal_ids` for `start_ml_training`, call
  `check_signal_coverage(worldview_id, alpha_signal_ids)` to confirm the
  persisted signal parquet actually covers the resolved training window —
  `get_alpha_pool_entry`'s `is_span_coverage` is evaluation-time-relative, not
  current-window-relative, so it can look fine here and still fail at
  launch. Never use this tool's output to shrink or pick a training window —
  it only reports coverage against the window the worldview already
  declares.

## Machine contract
`get_contract(topic="ml-research", worldview_id=…)` returns the revision-stamped machine contract for this guide's authoring rules (`allowed_data`, `runtime_rules`, `validation`, `product_defaults`).

## Errors

| Code | Recovery |
|---|---|
| `AUTH_REQUIRED` | Re-run the OAuth flow |
| `NEEDS_INTERVIEW` | Ask the user, submit via `answer_interview`, retry |
| `USER_CONFIRMATION_REQUIRED` | Show the brief to the user; retry with `confirmed=true` + the `brief_token` after they agree |
| `ANSWER_PROVENANCE_REJECTED` | A capital/risk answer needs the user's actual words — ask them |
| `GATE_FAILED` | Report gate report to user; a new campaign/loop is the fix |
| `QUOTA_EXCEEDED` / `TIER_NOT_ALLOWED` | Report compute limits to user |
| `WORKER_UNAVAILABLE` | Retry once after a minute; then surface to user |
