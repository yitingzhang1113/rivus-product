/**
 * viewUrlParams.js — small URL-state helpers shared by the views that own
 * tab / campaign state. We keep the URL as the source of truth for these
 * selections so:
 *   - a deep link (or browser back/forward) lands the user on the right
 *     sub-page without re-deriving from local component state;
 *   - the App-level ViewCache can swap visible workspaces without dropping
 *     each view's last-known sub-state;
 *   - tests can assert against a single, observable contract (the search
 *     string) instead of poking at React internals.
 *
 * All helpers are pure functions over URLSearchParams + a string allowlist.
 * The caller (the view) plumbs them through react-router-dom's
 * useSearchParams hook so updates trigger a re-render via the router store.
 */

export const VIEW_IDS = Object.freeze({
  ML_TRAINING: "ml-training",
  ALPHA_POOL: "alpha-pool",
});

export const URL_PARAM = Object.freeze({
  CAMPAIGN: "campaign",
  TAB: "tab",
  WORLDVIEW_ID: "worldview_id",
});

export const ALPHA_POOL_TAB_ID = Object.freeze({
  POOL: "pool",
  CAMPAIGNS: "campaigns",
});

export const ALPHA_POOL_TAB_IDS = [
  ALPHA_POOL_TAB_ID.POOL,
  ALPHA_POOL_TAB_ID.CAMPAIGNS,
];
export const ALPHA_POOL_DEFAULT_TAB = ALPHA_POOL_TAB_ID.POOL;

/**
 * Resolve a tab id from a URLSearchParams instance, falling back to a
 * default when the param is missing or carries an unknown value.
 *
 * @param {URLSearchParams} searchParams
 * @param {string[]} validIds
 * @param {string} fallback
 * @returns {string}
 */
export function resolveTabFromParams(searchParams, validIds, fallback) {
  const raw = searchParams.get(URL_PARAM.TAB);
  return validIds.includes(raw) ? raw : fallback;
}

/**
 * Build the next search string after a tab change. Setting the tab to the
 * `fallback` value strips the param entirely so the canonical URL for the
 * default tab is the cleanest possible form (no trailing `?tab=...`). Other
 * existing search params are preserved verbatim.
 *
 * Returns a string (e.g. "tab=pool&campaign=xyz") with no leading "?".
 *
 * @param {URLSearchParams} searchParams
 * @param {string} nextTab
 * @param {string} fallback
 * @returns {string}
 */
export function buildTabSearch(searchParams, nextTab, fallback) {
  const next = new URLSearchParams(searchParams);
  if (nextTab === fallback) {
    next.delete(URL_PARAM.TAB);
  } else {
    next.set(URL_PARAM.TAB, nextTab);
  }
  return next.toString();
}

/**
 * Build the next search string after a campaign change. Clearing the
 * campaign (null/undefined/empty) strips the param so a "no selection"
 * URL has no trailing `?campaign=`.
 *
 * @param {URLSearchParams} searchParams
 * @param {string | null | undefined} campaignId
 * @returns {string}
 */
export function buildCampaignSearch(searchParams, campaignId) {
  const next = new URLSearchParams(searchParams);
  if (campaignId) {
    next.set(URL_PARAM.CAMPAIGN, campaignId);
  } else {
    next.delete(URL_PARAM.CAMPAIGN);
  }
  return next.toString();
}
