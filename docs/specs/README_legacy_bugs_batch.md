# Rivus UI Bug Specs — 2026-08-21 batch

Recorded from user bug reports submitted 2026-08-21 (each report included a
screenshot). Every item below is an individual folder containing a `spec.md`
that a next agent can pick up and drive through the normal
`feature-build` → plan → build → review loop.

| Spec | Folder | Type | App surface | Reported element | Summary |
|------|--------|------|-------------|------------------|---------|
| 014 | [`014_worldview_online_crud/`](014_worldview_online_crud/spec.md) | Feature | Worldviews (`/worldviews`) | `div` | Allow online edit, delete, and create of worldviews in the UI (currently MCP-only messaging). |
| 015 | [`015_worldview_interactive_metrics/`](015_worldview_interactive_metrics/spec.md) | UX redesign | Worldviews (`/worldviews`) | `div` | Make the worldview surface clickable/interactive and include the quote + technical metrics from the attached screenshot. |
| 016 | [`016_alert_retry_button/`](016_alert_retry_button/spec.md) | Bug | Observe (`/observe`) | `alert` | Alert strips that appear on fetch errors have no Retry button. |
| 017 | [`017_campaign_lifecycle_ui/`](017_campaign_lifecycle_ui/spec.md) | Feature | Alpha Pool / Mining (`/alpha-pool`) | `note` | Campaign lifecycle is managed through MCP only; expose lifecycle management in the UI. |
| 018 | [`018_alpha_stuck_in_progress/`](018_alpha_stuck_in_progress/spec.md) | Bug | Alpha Pool / Mining (`/alpha-pool`) | `span` | Campaign is done but alphas still show `IN PROGRESS`. |
| 019 | [`019_mining_list_interactive/`](019_mining_list_interactive/spec.md) | UX redesign | Alpha Pool / Mining (`/alpha-pool`) | `div` | Redesign the list to be more interactive. |
| 020 | [`020_campaign_card_ui_controls/`](020_campaign_card_ui_controls/spec.md) | Feature | Alpha Pool / Mining (`/alpha-pool`) | `div` | Remove the passive campaign detail card; make the surface UI-controllable (Resume/Stop/Delete). |
| 021 | [`021_observe_numbers_mismatch/`](021_observe_numbers_mismatch/spec.md) | Bug | Observe (`/observe`) | `div` | Displayed numbers do not match the actual running system. |

## Registry

Each item is a `not_started` row in [`tasks.json`](../../../tasks.json).

## How to pick one up

1. Read this index and the spec's Acceptance Criteria.
2. Open the folder for the item, read its `spec.md`, and treat the
   **Acceptance Criteria** as the sprint contract.
3. Run the app (`make rivus`) and tests as described in the spec, then ship
   via PR on this repo.

Specs do not include original screenshots; reproduce on the local Product UI.

