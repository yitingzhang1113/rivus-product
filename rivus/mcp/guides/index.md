# Rivus MCP — Agent Guide Index
Rivus is an automated trading research platform operated through MCP. You (a
local agent) drive three research lifecycles plus live execution over the
hosted catalog; Rivus cloud workers do the heavy research, including writing
per-user code in the user's private workspace.
> These guides document the ADR-031 target surface. The unified
> research-campaign verbs (`start_research_campaign`, `get_research_campaign`,
> `list_research_campaigns`) are the primary path. The legacy alpha aliases
> (`start_alpha_mining`, `get_alpha_mining_campaign`, `list_alpha_mining_campaigns`)
> are **deprecated** (ADR-031 Phase 4): they still work and stay on the catalog,
> but each stamps a `deprecated` / `superseded_by` field — migrate to the
> unified verbs.
## First calls, always
1. Complete the browser/device OAuth flow your MCP client shows.
2. `auth_me` — confirm identity and catalog tier.
3. `get_agent_startup_guide` — returns this index plus your tier's entry
   points.
4. `instrument_catalog(asset_class=…)` — canonical symbols for a worldview's
   `universe` / `reference_instruments`; `field_catalog()` for external field
   names a worldview's `data_fields` / a strategy's `required_fields` may
   declare. `check_field_coverage(...)` bulk-checks a universe;
   `get_field_presence(...)` reports date-level presence.
5. Read the guide for the lifecycle you need (below), then start.

## Guides
| Guide | Read when the user wants… |
|---|---|
| `rivus://guides/alpha-mining` | new alpha signals discovered/mined (`kind="alpha"`) |
| `rivus://guides/ml-research` | ML models improved, trained, or promoted (`kind="ml"`) |
| `rivus://guides/strategy` | a tradeable strategy built, backtested, promoted (`kind="strategy"`) |
| `rivus://guides/live-execution` | the production trade loop run against a broker |
| `rivus://guides/backtest-config` | the full `run_backtest` `config_overrides` key schema |

Clients without MCP resource support: call `get_guide(topic)` with
`"alpha-mining"`, `"ml-research"`, `"strategy"`, `"live-execution"`, or
`"backtest-config"` (`"strategy-lifecycle"` stays a legacy alias). Every
response carries a content-addressed `revision`; pass it back as
`if_guide_revision` for a not-modified read.

## Research campaigns — one verb set for all three lifecycles
All research runs as a campaign: interview → confirm → loops of
*hypothesize → implement → evaluate → judge*.

| Tool | One line |
|---|---|
| `start_research_campaign(kind, worldview_id, launch_spec, campaign_id?, confirmed?)` | Launch or resume; `kind` = `alpha` \| `ml` \| `strategy` |
| `answer_interview(campaign_id, answers)` | Submit interview answers (with provenance) |
| `get_research_campaign(campaign_id)` | State, progress, and per-loop ledger |
| `list_research_campaigns(kind?, worldview_id?, limit?)` | All campaigns |
| `search_recent_failures(kind?, worldview_id?, limit?)` | Your failed campaigns, stage, and persisted reason |
| `steer_research_campaign(campaign_id, guidance?, max_loops?, target_accepted_count?)` | Redirect the next loop / adjust bounds |
| `stop_research_campaign(campaign_id)` | Graceful stop |

## Shared concepts
- **Worldview** — the root object binding universe, IS/OOS periods, and
  acceptance criteria. Resolve or create one first with
  `worldview(action="list"|"create", params=…)`. Instruments must be canonical
  symbols from the catalog: call `instrument_catalog(asset_class=…)` first,
  pick `universe` (and optional `reference_instruments`) from its
  `instrument_id` results, then pass those bare symbols to
  `worldview(action="create"|"update")`. The server rejects any symbol not in
  the catalog — do not hand-type source-prefixed ids — and rejects a symbol
  with no data for the worldview's `bar_frequency` / IS/OOS window; use the
  validation error's coverage details before swapping it out. Declarable
  fields work the same way: pick `data_fields` / `required_fields` from
  `field_catalog()` and confirm coverage with
  `get_field_availability(instrument_id)` before adding —
  `check_field_coverage(instrument_ids, field_names)` does that in bulk across
  a whole universe, and `get_field_presence(field_name, instrument_id,
  start_date, end_date)` drills into a flagged gap for a specific IS/OOS
  window.
- **Typed payloads** — `worldview(params=…)`, `start_ml_training(params_json=…)`,
  and `run_backtest(config_overrides=…)` accept the object or JSON-string form,
  validated identically; malformed/non-object strings fail loudly at the boundary.
- **Interview** — `start_research_campaign` may return
  `status: "needs_interview"` with typed questions and a draft `campaign_id`.
  Ask the user each question, then submit with `answer_interview`. Every
  answer declares provenance (`USER_VERBATIM` with a quote, `USER_CONFIRMED`,
  or `AGENT_INFERRED`); capital and risk-limit answers reject
  `AGENT_INFERRED` — ask the user for their actual words. Drafts persist
  server-side and resume across sessions; a bare `start` returns your
  existing draft, never a duplicate.
- **Confirmation** — once all questions are answered, Rivus returns a
  compiled campaign brief (spec, acceptance criteria, cost estimate) with a
  `brief_token`. Show the brief to the user in conversation; when they agree,
  retry with `confirmed=true` and that `brief_token`. Launch notifies the
  user's verified channel, and the brief is persisted in the Rivus UI, so
  what you relayed is auditable. (Live promotion is stricter — see the
  strategy guide.)
- **Loops & progress** — while `RUNNING`, `get_research_campaign` returns a
  loop ledger (per loop: hypothesis, artifact refs, metrics, verdict) and
  progress counters. Watch it, `steer_research_campaign` to redirect,
  `stop_research_campaign` to end.
- **Self-driving reads** — every `get_*` response includes `state`,
  `blockers[]` (each with `resolve_with`), and `next_actions[]`. When unsure
  what to do, re-read the artifact and follow `next_actions`.
- **Blockers are server-owned** — campaigns enforce IS/OOS admission gates; live
  promotion enforces no performance threshold (ADR-106) but still requires human
  approval. Never work around `GATE_FAILED`/`HUMAN_APPROVAL_REQUIRED`; surface it.

## Tool naming and domains
Tool names are a stable public contract: lowercase snake_case verbs, never
renamed. Domain routing is served as data, not prefixes: the tool-domain
registry in `contracts.py` maps every tool to one of a closed domain set,
enforced by CI so a new tool cannot ship without a declared domain.

## Rules (all lifecycles)
- Never send broker credentials or API secrets to Rivus MCP.
- Never fabricate market data or results; if Rivus returns an error, report
  it.
- Long-running campaigns: poll `get_research_campaign` for progress; stop
  with `stop_research_campaign`, never abandon silently. Campaigns outlive your
  session — a fresh session can resume from `get_agent_startup_guide`, which
  lists campaigns awaiting confirmation or running.
- Failed campaigns: call `search_recent_failures` first, then
  `get_research_campaign(campaign_id)` for the full ledger and blockers. The
  failure search is scoped to your Rivus account and returns durable campaign
  diagnostics, not raw prompts or unbounded infrastructure logs.
## Machine contract
`get_contract(topic)` returns the revision-stamped machine contract (`allowed_data`, `runtime_rules`, `validation`, `product_defaults`); pass `worldview_id` to include worldview defaults.
