import { scheduleFetch } from "./requestScheduler.js";
import { getStorageItem } from "./safeStorage.js";

export const BASE = import.meta.env?.VITE_API_BASE ?? "";
const POLL_TIMEOUT_MS = 12_000;
const POLL_BACKOFF = { initialMs: 5_000, maxMs: 60_000 };
const TOKEN_EXPIRES_AT_KEY = "rivus_token_expires_at";

function base64UrlToUtf8(base64Url) {
  const padded = `${base64Url}`.replace(/-/g, "+").replace(/_/g, "/");
  const padLength = padded.length % 4;
  const withPadding = padLength ? padded + "=".repeat(4 - padLength) : padded;
  if (typeof atob === "function") return atob(withPadding);
  return Buffer.from(withPadding, "base64").toString("utf-8");
}

function decodeJwtExpMs(token) {
  try {
    if (typeof token !== "string" || !token.includes(".")) return null;
    const payload = token.split(".")[1];
    if (!payload) return null;
    const json = JSON.parse(base64UrlToUtf8(payload));
    const exp = Number(json?.exp);
    if (!Number.isFinite(exp) || exp <= 0) return null;
    return exp * 1000;
  } catch {
    return null;
  }
}

function isTokenExpired(token) {
  const storedExpiry = Number(getStorageItem(TOKEN_EXPIRES_AT_KEY));
  if (Number.isFinite(storedExpiry) && storedExpiry > 0) {
    return storedExpiry <= Date.now();
  }
  const decodedExp = decodeJwtExpMs(token);
  if (!Number.isFinite(decodedExp) || decodedExp <= 0) return false;
  return decodedExp <= Date.now();
}

function pollFetchOptions(path, options = {}) {
  return {
    rivusPriority: options.priority ?? "background",
    rivusTimeoutMs: options.timeoutMs ?? POLL_TIMEOUT_MS,
    rivusDedupeKey: `poll:${path}`,
    rivusBackoff: options.backoff ?? POLL_BACKOFF,
  };
}

/**
 * Return the X-Rivus-Token header dict for the stored JWT, or {}.
 *
 * Used by every fetch() in this module so every Rivus REST call carries
 * the caller's user identity. Returns {} when no JWT is present (legacy
 * caller / pre-login) so the server can fall back to existing behaviour.
 */
export function getAuthHeaders() {
  const token = getStorageItem("rivus_jwt");
  if (!token) return {};
  if (isTokenExpired(token)) return {};
  return { "X-Rivus-Token": token };
}

export async function completeMcpLogin(state) {
  const res = await fetch(`${BASE}/mcp/login/complete`, {
    method: "POST",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify({ state }),
  });
  if (!res.ok) throw new Error(`Failed to complete MCP login: ${res.status}`);
  return res.json();
}

/**
 * Approve a pending OAuth device authorization using the current session.
 *
 * Mirrors completeMcpLogin: the server binds the pending device_code to the
 * caller's authenticated user via the X-Rivus-Token header — no password is
 * ever sent. The body is form-encoded because /device/approve reads form data.
 */
export async function approveDevice(userCode) {
  const res = await fetch(`${BASE}/mcp/device/approve`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: new URLSearchParams({ user_code: userCode }),
  });
  if (!res.ok) throw new Error(`Failed to approve device: ${res.status}`);
  return res.json();
}

function hasRivusTokenHeader(headers) {
  if (!headers) return false;
  if (headers instanceof Headers) {
    return Boolean(headers.get("X-Rivus-Token"));
  }
  if (Array.isArray(headers)) {
    return headers.some(
      ([key, value]) => String(key).toLowerCase() === "x-rivus-token" && Boolean(value),
    );
  }
  return Object.entries(headers).some(
    ([key, value]) => String(key).toLowerCase() === "x-rivus-token" && Boolean(value),
  );
}

function isPassiveUnauthorizedPath(url) {
  try {
    const path = new URL(String(url), "http://rivus.local").pathname;
    return path === "/api/ml/jobs" || path.startsWith("/api/ml/jobs/");
  } catch {
    return String(url).includes("/api/ml/jobs");
  }
}

/**
 * Thin fetch wrapper: fires a "rivus:unauthorized" CustomEvent on 401 so
 * App.jsx can redirect to the login screen without each call site needing
 * its own handler. Passes through all other responses unchanged.
 */

/**
 * Extract a human-readable message from a failed Rivus API response body.
 */
async function parseApiErrorBody(res, fallback) {
  const text = await res.text();
  try {
    const body = JSON.parse(text);
    const detail = body?.detail;
    if (typeof detail === "string" && detail.trim()) return detail.trim();
    if (detail != null) return JSON.stringify(detail);
  } catch {
    // not JSON
  }
  if (text.trim()) return text.trim();
  return fallback;
}

export async function rivusFetch(url, options = {}) {
  const {
    rivusPriority = "normal",
    rivusTimeoutMs,
    rivusDedupeKey,
    rivusDedupe = false,
    rivusBackoff = false,
    rivusBypassScheduler = false,
    rivusLogoutOnUnauthorized = true,
    ...fetchOptions
  } = options;
  const res = rivusBypassScheduler
    ? await fetch(url, fetchOptions)
    : await scheduleFetch(url, fetchOptions, {
        priority: rivusPriority,
        timeoutMs: rivusTimeoutMs,
        dedupeKey: rivusDedupeKey,
        dedupe: rivusDedupe,
        backoff: rivusBackoff,
      });
  if (
    res.status === 401 &&
    rivusLogoutOnUnauthorized &&
    !isPassiveUnauthorizedPath(url) &&
    hasRivusTokenHeader(fetchOptions.headers)
  ) {
    window.dispatchEvent(new CustomEvent("rivus:unauthorized"));
  }
  return res;
}

async function campaignJson(path, options = {}) {
  const {
    method = "GET",
    body,
    errorLabel = `Campaign request failed (HTTP {status})`,
    poll = false,
  } = options;
  const headers = body
    ? { "Content-Type": "application/json", ...getAuthHeaders() }
    : getAuthHeaders();
  const res = await rivusFetch(`${BASE}${path}`, {
    method,
    headers,
    ...(body ? { body: JSON.stringify(body) } : {}),
    ...(poll ? pollFetchOptions(path) : {}),
  });
  if (!res.ok) {
    const fallback = errorLabel.replace("{status}", String(res.status));
    const detail = await parseApiErrorBody(res, fallback);
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

/**
 * Validate the stored JWT against the server. Returns true when the token
 * is accepted, false on 401 or network failure (offline = don't lock out).
 */
export async function checkAuthMe() {
  try {
    const token = getStorageItem("rivus_jwt");
    if (!token || isTokenExpired(token)) return false;
    const res = await fetch(`${BASE}/auth/me`, { headers: getAuthHeaders() });
    return res.status !== 401;
  } catch {
    return true; // offline / server down — don't lock the user out
  }
}

export async function fetchAuthConfig() {
  const res = await fetch(`${BASE}/auth/config`);
  if (!res.ok) throw new Error(`auth-config: ${res.status}`);
  return res.json();
}

export async function loginWithGoogle(credential) {
  const res = await fetch(`${BASE}/auth/google`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ credential }),
  });
  if (!res.ok) {
    const detail = await parseApiErrorBody(res, `Google Sign-In failed (${res.status})`);
    throw new Error(detail);
  }
  return res.json();
}

export async function fetchAgentRuntimeSettings() {
  const res = await rivusFetch(`${BASE}/api/settings/agent-runtime`, {
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(`agent-runtime-settings: ${res.status}`);
  return res.json();
}

export async function fetchAlphas(scope = null) {
  const qs = scope ? `?scope=${encodeURIComponent(scope)}` : "";
  const res = await rivusFetch(`${BASE}/api/alphas${qs}`, { headers: getAuthHeaders() });
  if (!res.ok) throw new Error("Failed to fetch alphas");
  return res.json();
}

// Canonical instrument catalog for worldview universe / reference_instruments
// selection. When assetClass is omitted the server returns every asset class.
// Returns { instruments: [{ instrument_id, asset_class, frequencies?, ... }] }.
export async function fetchInstrumentCatalog(assetClass = null) {
  const qs = assetClass ? `?asset_class=${encodeURIComponent(assetClass)}` : "";
  const res = await rivusFetch(`${BASE}/api/instrument-catalog${qs}`, {
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new Error(`Failed to fetch instrument catalog: ${res.status}`);
  return res.json();
}

export async function fetchResearch(worldviewId = null, options = {}) {
  const qs = worldviewId
    ? `?worldview_id=${encodeURIComponent(worldviewId)}`
    : "";
  const res = await rivusFetch(`${BASE}/api/research/campaigns${qs}`, {
    headers: getAuthHeaders(),
    rivusPriority: options.priority ?? "normal",
    rivusTimeoutMs: options.timeoutMs,
  });
  // A 404 means the campaigns registry has not been created for this caller
  // (e.g. new account, no active worldview, freshly migrated workspace under
  // the worldview-scoped DynamoDB layout introduced in PR #936). Surface it
  // as an empty list so the UI renders the "No campaigns yet" empty state
  // — the same shape as a successful response with no entries — instead of
  // an error banner that hides the "+ New campaign" affordance.
  if (res.status === 404) return [];
  if (!res.ok) throw new Error("Failed to fetch research campaigns");
  return res.json();
}

const alphaPoolInflight = new Map();

// Fetch every hypothesis tested in a campaign (any verdict). Backed by
// /api/research/campaigns/{campaign_name}/hypotheses, which reads per-loop
// results.json files and falls back to findings.tsv. Returns
// `{hypotheses: [...], message?: "..."}` — a sentinel `message` field is
// present when the campaign has no data anywhere.
export async function fetchCampaignHypotheses(campaignName, options = {}) {
  const res = await rivusFetch(
    `${BASE}/api/research/campaigns/${encodeURIComponent(campaignName)}/hypotheses`,
    {
      headers: getAuthHeaders(),
      rivusPriority: options.priority ?? "normal",
      rivusTimeoutMs: options.timeoutMs,
    }
  );
  if (!res.ok) throw new Error(`Failed to fetch campaign hypotheses: ${res.status}`);
  return res.json();
}

export async function fetchCampaignDetail(campaignName, options = {}) {
  const res = await rivusFetch(
    `${BASE}/api/research/campaigns/${encodeURIComponent(campaignName)}/detail`,
    {
      headers: getAuthHeaders(),
      rivusPriority: options.priority ?? "normal",
      rivusTimeoutMs: options.timeoutMs,
    }
  );
  if (!res.ok) throw new Error(`Failed to fetch campaign detail: ${res.status}`);
  return res.json();
}

export async function clearQueuedCampaigns() {
  const res = await rivusFetch(`${BASE}/api/research/campaigns/queued`, { headers: getAuthHeaders(), method: "DELETE" });
  if (!res.ok) throw new Error(`Failed to clear queued campaigns: ${res.status}`);
  return res.json();
}

export async function fetchRunBacktest(config) {
  const res = await rivusFetch(`${BASE}/backtests`, { method: "POST",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify(config), });
  if (!res.ok) throw new Error(`Failed to run backtest: ${res.status}`);
  return res.json();
}

// Enriched single-job detail matching the shape of /api/backtests entries.
// Includes `logs` so a deep-linked Backtests page (?job=<id>) can render
// in-progress log output immediately, without waiting on the list poll.
export async function fetchBacktestJobV2(jobId) {
  const res = await rivusFetch(`${BASE}/api/backtests/${encodeURIComponent(jobId)}`, { headers: getAuthHeaders() });
  if (!res.ok) throw new Error(`Failed to fetch backtest job: ${res.status}`);
  return res.json();
}

export async function fetchAlphaPool(worldview_id, options = {}) {
  const params = [];
  const addParam = (key, value) => {
    params.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
  };
  if (worldview_id) addParam("worldview_id", worldview_id);
  if (options.limit != null) addParam("limit", options.limit);
  if (options.cursor) addParam("cursor", options.cursor);
  if (options.sort) addParam("sort", options.sort);
  if (options.stage && options.stage !== "all") addParam("stage", options.stage);
  if (options.q) addParam("q", options.q);
  const qs = params.join("&");
  const url = `${BASE}/api/alpha-pool${qs ? `?${qs}` : ""}`;
  if (alphaPoolInflight.has(url)) {
    return alphaPoolInflight.get(url);
  }
  const request = rivusFetch(url, { headers: getAuthHeaders() })
    .then(async (res) => {
      if (!res.ok) throw new Error("Failed to fetch alpha pool");
      return res.json();
    })
    .finally(() => {
      alphaPoolInflight.delete(url);
    });
  alphaPoolInflight.set(url, request);
  return request;
}

export async function fetchStrategyVersions(strategyId) {
  const res = await rivusFetch(
    `${BASE}/api/strategies/${encodeURIComponent(strategyId)}/versions`, { headers: getAuthHeaders() });
  if (!res.ok) throw new Error(`Failed to fetch versions for ${strategyId}`);
  return res.json();
}

export async function fetchDeployTemplates(worldviewId) {
  if (!worldviewId) throw new Error("worldview_id is required");
  const path = `/api/deploy/templates?worldview_id=${encodeURIComponent(worldviewId)}`;
  const res = await rivusFetch(`${BASE}${path}`, {
    headers: getAuthHeaders(),
    ...pollFetchOptions(path),
  });
  if (!res.ok) throw new Error("Failed to fetch deploy templates");
  return res.json();
}

// Backtest-stage strategy rows from the per-user strategy catalog.
export async function fetchResearchConfigs(worldviewId) {
  if (!worldviewId) throw new Error("worldview_id is required");
  const path = `/api/research/configs?worldview_id=${encodeURIComponent(worldviewId)}`;
  const res = await rivusFetch(`${BASE}${path}`, {
    headers: getAuthHeaders(),
    ...pollFetchOptions(path),
  });
  if (!res.ok) throw new Error(`Failed to fetch research configs: ${res.status}`);
  return res.json();
}

// Promote a Backtest-stage strategy to paper. DB-native variants update their
// lifecycle mode in the catalog; legacy research JSON rows use the migration
// fallback on the server.
export async function promoteResearchConfig(strategyId) {
  const res = await rivusFetch(
    `${BASE}/api/research/configs/${encodeURIComponent(strategyId)}/promote`, { headers: getAuthHeaders(), method: "POST" });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to promote research config: ${res.status} ${detail}`);
  }
  return res.json();
}

// Promote a COMPLETED backtest job to a running paper engine in one click.
// Creates the paper StrategyConfig and starts + dispatches the paper engine
// server-side (see POST /api/backtests/{job_id}/promote). Returns
// { status, config_id, engine_id, deployment_id, mode }.
export async function promoteBacktest(jobId) {
  const res = await rivusFetch(
    `${BASE}/api/backtests/${encodeURIComponent(jobId)}/promote`,
    { method: "POST", headers: getAuthHeaders() }
  );
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to promote backtest: ${res.status} ${detail}`);
  }
  return res.json();
}

/** Create a DB-native ml_score strategy variant for a trained model_version. */
export async function createResearchFromMlModel(payload) {
  const res = await rivusFetch(`${BASE}/api/research/configs/create-from-ml-model`, { method: "POST",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify(payload), });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to create research config from model: ${res.status} ${detail}`);
  }
  return res.json();
}

// `mode` is optional: when paper/ and live/ both contain a config with the
// same filename stem (e.g. csm-v1.json, doge.json) the same strategy_id
// surfaces twice in the deploy listing. Passing the listing entry's `mode`
// disambiguates; otherwise the backend returns 409 to avoid silently picking
// the wrong file.
export async function fetchStrategyConfig(strategyId, mode) {
  const qs = mode ? `?mode=${encodeURIComponent(mode)}` : "";
  const res = await rivusFetch(
    `${BASE}/api/deploy/templates/${encodeURIComponent(strategyId)}/config${qs}`, { headers: getAuthHeaders() });
  if (!res.ok) throw new Error(`fetchStrategyConfig: ${res.status}`);
  return res.json();
}

export async function updateAlphaStatus(slug, status) {
  const res = await rivusFetch(
    `${BASE}/api/research/alphas/${encodeURIComponent(slug)}/status`, { method: "PUT",
      headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify({ pool_status: status }), });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to update alpha status: ${res.status} ${detail}`);
  }
  return res.json();
}

/**
 * Re-trigger IC analysis for one or more EVALUATING alphas.
 *
 * Mirrors the bulk-status pattern: the server queues a background job that
 * re-runs the IS backtest per alpha and feeds the parsed metrics back through
 * the worldview's classification path. ``no_config`` enumerates alphas whose
 * strategy_name was not found in ``config/research/`` so the caller can show
 * a partial-success message.
 *
 * @param {string[]} alpha_ids - alpha ids (NB: ids, not name slugs) to re-run
 * @param {string} worldview_id - active worldview the alphas should re-classify under
 * @returns {Promise<{job_id: string, queued: number}>} no_config is available
 *   by polling GET /api/alphas/backfill/{job_id} once the job completes.
 */
export async function reanalyzeAlphas(alpha_ids, worldview_id) {
  const res = await rivusFetch(`${BASE}/api/alphas/reanalyze`, {
    method: "POST",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify({ alpha_ids, worldview_id }),
  });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(
      `Failed to re-analyze alphas: ${res.status} ${detail}`
    );
  }
  return res.json();
}

export async function fetchBacktestsV2(source) {
  const path = `/api/backtests${source ? `?source=${encodeURIComponent(source)}` : ""}`;
  const res = await rivusFetch(`${BASE}${path}`, {
    headers: getAuthHeaders(),
    ...pollFetchOptions(path),
  });
  if (!res.ok) throw new Error("Failed to fetch backtests");
  return res.json();
}

export async function fetchMLModels(limit = 50) {
  const path = limit != null ? `/api/ml/models?limit=${limit}` : "/api/ml/models";
  const res = await rivusFetch(`${BASE}${path}`, {
    headers: getAuthHeaders(),
    ...pollFetchOptions(path),
  });
  if (!res.ok) throw new Error(`Failed to fetch ML models: ${res.status}`);
  return res.json();
}

export async function launchMLTrain(payload) {
  const res = await rivusFetch(`${BASE}/api/ml/train`, { method: "POST",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    rivusPriority: "foreground",
  });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to launch ML training: ${res.status} ${detail}`);
  }
  return res.json();
}

export async function fetchMLJob(jobId) {
  const res = await rivusFetch(`${BASE}/api/ml/jobs/${encodeURIComponent(jobId)}`, {
    headers: getAuthHeaders(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`Failed to fetch ML job: ${res.status}`);
  return res.json();
}

export async function fetchMLJobs(options = {}) {
  const path = "/api/ml/jobs";
  const res = await rivusFetch(`${BASE}${path}`, {
    headers: getAuthHeaders(),
    cache: "no-store",
    ...pollFetchOptions(path, options),
    rivusLogoutOnUnauthorized: options.logoutOnUnauthorized ?? true,
  });
  if (!res.ok) throw new Error(`fetchMLJobs: ${res.status}`);
  return res.json();
}

export async function fetchMLTrainingReadiness(worldview_id) {
  const qs = worldview_id
    ? `?worldview_id=${encodeURIComponent(worldview_id)}`
    : "";
  const res = await rivusFetch(`${BASE}/api/ml/training-readiness${qs}`, {
    headers: getAuthHeaders(),
    rivusPriority: "foreground",
    rivusTimeoutMs: 90000,
  });
  if (!res.ok) throw new Error(`fetchMLTrainingReadiness: ${res.status}`);
  return res.json();
}

export function researchStreamUrl(campaignName, seq = 0) {
  const token = getStorageItem("rivus_jwt") || "";
  return (
    `${BASE}/api/research/campaigns/${encodeURIComponent(campaignName)}/stream` +
    `?token=${encodeURIComponent(token)}&seq=${encodeURIComponent(seq)}`
  );
}

export async function launchAutoresearch(params) {
  const res = await rivusFetch(`${BASE}/api/research/autoresearch`, { method: "POST",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify(params), });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to launch autoresearch: ${res.status} ${detail}`);
  }
  return res.json();
}

// Resume an interrupted / failed alpha-mining campaign. Backed by
// POST /api/research/campaigns/{jobId}/resume, which flips the in-memory
// status back to running and respawns the worker from the persisted
// session_dir. Returns { job_id, status, resumed_from }.
export async function resumeCampaign(jobId) {
  return campaignJson(`/api/research/campaigns/${encodeURIComponent(jobId)}/resume`, {
    method: "POST",
    errorLabel: "Failed to resume campaign (HTTP {status})",
  });
}

// Stop a running alpha-mining campaign. Backed by
// POST /api/research/campaigns/{jobId}/stop. Returns { job_id, status }.
export async function stopCampaign(jobId) {
  return campaignJson(`/api/research/campaigns/${encodeURIComponent(jobId)}/stop`, {
    method: "POST",
    errorLabel: "Failed to stop campaign (HTTP {status})",
  });
}

// Delete an alpha-mining campaign record. Backed by
// DELETE /api/research/campaigns/{jobId}. Returns { job_id, deleted }.
export async function deleteCampaign(jobId) {
  return campaignJson(`/api/research/campaigns/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
    errorLabel: "Failed to delete campaign (HTTP {status})",
  });
}

export async function fetchAutoresearchJob(jobId, options = {}) {
  const res = await rivusFetch(
    `${BASE}/api/research/autoresearch/${encodeURIComponent(jobId)}`,
    {
      headers: getAuthHeaders(),
      rivusPriority: options.priority ?? "normal",
      rivusTimeoutMs: options.timeoutMs,
    }
  );
  if (!res.ok) {
    const err = new Error(`Failed to fetch autoresearch job: ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export async function startLiveStrategy(strategyId, mode) {
  const qs = mode ? `?mode=${encodeURIComponent(mode)}` : "";
  const res = await rivusFetch(
    `${BASE}/api/live/strategies/${encodeURIComponent(strategyId)}/start${qs}`, { headers: getAuthHeaders(), method: "POST" });
  if (!res.ok) {
    const detail = await res.text();
    const err = new Error(`Failed to start engine: ${res.status} ${detail}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export async function stopLiveStrategy(strategyId, mode) {
  const qs = mode ? `?mode=${encodeURIComponent(mode)}` : "";
  const res = await rivusFetch(
    `${BASE}/api/live/strategies/${encodeURIComponent(strategyId)}/stop${qs}`, { headers: getAuthHeaders(), method: "POST" });
  if (!res.ok) {
    const detail = await res.text();
    const err = new Error(`Failed to stop engine: ${res.status} ${detail}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

// `sourceMode` disambiguates duplicate stems: when paper/<x>.json and
// live/<x>.json both exist, the backend returns 409 unless we tell it which
// copy to operate on (the *source* mode, before the move). The body's `mode`
// field is the *target* mode. See server.set_strategy_mode for the contract.
export async function setStrategyMode(strategyId, targetMode, sourceMode) {
  const qs = sourceMode ? `?mode=${encodeURIComponent(sourceMode)}` : "";
  const resp = await rivusFetch(
    `${BASE}/api/strategies/${encodeURIComponent(strategyId)}/mode${qs}`, { method: "PATCH",
      headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify({ mode: targetMode }), });
  if (!resp.ok) {
    const detail = await resp.text();
    throw new Error(`Failed to set strategy mode: ${resp.status} ${detail}`);
  }
  return resp.json();
}

export async function archiveStrategy(strategyId, archived, mode) {
  const qs = mode ? `?mode=${encodeURIComponent(mode)}` : "";
  const resp = await rivusFetch(
    `${BASE}/api/strategies/${encodeURIComponent(strategyId)}${qs}`, { method: "PATCH",
      headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify({ archived }), });
  if (!resp.ok) {
    const detail = await resp.text();
    throw new Error(`Failed to archive strategy: ${resp.status} ${detail}`);
  }
  return resp.json();
}

// ---------------------------------------------------------------------------
// Worldview manager — /api/worldviews
// ---------------------------------------------------------------------------

// Module-level cache so repeated calls (e.g. WorldviewChip + AlphaPoolView
// onChange) resolve from memory without issuing redundant network requests.
let _worldviewsCache = null;
let _worldviewsInFlight = null;

export async function fetchWorldviews() {
  if (_worldviewsCache) return _worldviewsCache;
  if (_worldviewsInFlight) return _worldviewsInFlight;
  const path = "/api/worldviews";
  _worldviewsInFlight = rivusFetch(`${BASE}${path}`, {
    headers: getAuthHeaders(),
    ...pollFetchOptions(path, { timeoutMs: 8_000 }),
  })
    .then(async (res) => {
      if (!res.ok) throw new Error(`Failed to fetch worldviews: ${res.status}`);
      const body = await res.json();
      _worldviewsCache = body.worldviews ?? [];
      _worldviewsInFlight = null;
      return _worldviewsCache;
    })
    .catch((err) => {
      _worldviewsInFlight = null;
      throw err;
    });
  return _worldviewsInFlight;
}

export function invalidateWorldviewsCache() {
  _worldviewsCache = null;
  _worldviewsInFlight = null;
}

export async function createWorldview(data) {
  const res = await rivusFetch(`${BASE}/api/worldviews`, { method: "POST",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify(data), });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to create worldview: ${res.status} ${detail}`);
  }
  invalidateWorldviewsCache();
  return res.json();
}

export async function updateWorldview(id, data) {
  const res = await rivusFetch(`${BASE}/api/worldviews/${encodeURIComponent(id)}`, { method: "PUT",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify(data), });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to update worldview: ${res.status} ${detail}`);
  }
  invalidateWorldviewsCache();
  return res.json();
}

export async function deleteWorldview(id) {
  const res = await rivusFetch(`${BASE}/api/worldviews/${encodeURIComponent(id)}`, { headers: getAuthHeaders(), method: "DELETE", });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to delete worldview: ${res.status} ${detail}`);
  }
  invalidateWorldviewsCache();
  return res.json();
}

export async function fetchWorldviewDetail(id) {
  const res = await rivusFetch(`${BASE}/api/worldviews/${encodeURIComponent(id)}`, { headers: getAuthHeaders() });
  if (!res.ok) throw new Error(`Failed to fetch worldview detail: ${res.status}`);
  return res.json();
}

/**
 * Per-instrument quote + technicals for a worldview universe (spec 015).
 *
 * The Product API may not expose this feed yet. A 404 is treated as
 * "source unavailable" so the UI can render an explicit empty state
 * instead of inventing prices / MACD / KDJ / RSI.
 *
 * Successful payloads are either an array or `{ instruments | quotes: [...] }`.
 */
export async function fetchWorldviewInstrumentMetrics(id) {
  const res = await rivusFetch(
    `${BASE}/api/worldviews/${encodeURIComponent(id)}/instrument-metrics`,
    { headers: getAuthHeaders() },
  );
  if (res.status === 404) {
    return { instruments: [], available: false };
  }
  if (!res.ok) {
    throw new Error(`Failed to fetch instrument metrics: ${res.status}`);
  }
  const data = await res.json();
  const list = Array.isArray(data)
    ? data
    : Array.isArray(data?.instruments)
      ? data.instruments
      : Array.isArray(data?.quotes)
        ? data.quotes
        : [];
  return { instruments: list, available: true };
}

export async function patchWorldviewCriteria(id, criteria) {
  const res = await rivusFetch(`${BASE}/api/worldviews/${encodeURIComponent(id)}/criteria`, { method: "PATCH",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify(criteria), });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`Failed to patch worldview criteria: ${res.status} ${detail}`);
  }
  invalidateWorldviewsCache();
  return res.json();
}

// ---------------------------------------------------------------------------
// Robinhood connection — /api/robinhood
// ---------------------------------------------------------------------------

export async function getRobinhoodStatus() {
  const res = await rivusFetch(`${BASE}/api/robinhood/status`, { headers: getAuthHeaders() });
  if (!res.ok) throw new Error(`Failed to fetch: ${res.status}`);
  return res.json();
}

export async function connectRobinhood(mfaCode = "") {
  const res = await rivusFetch(`${BASE}/api/robinhood/connect`, { method: "POST",
    headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify({ mfa_code: mfaCode }), });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || `Connect failed: ${res.status}`);
  return data;
}

// Polling endpoint used by RobinhoodConnectionCard while it sits in the
// "mfa" phase. Returns one of {status: "connected" | "waiting" | "idle" |
// "error"}. Used to detect the on-device push-prompt approval flow without
// the user having to enter a numeric code (RV-bug-8dd757b2).
export async function getRobinhoodMfaStatus() {
  const res = await rivusFetch(`${BASE}/api/robinhood/mfa_status`, { headers: getAuthHeaders() });
  if (!res.ok) throw new Error(`Failed to fetch: ${res.status}`);
  return res.json();
}

// ``stride`` is the row-sampling stride applied server-side when emitting
// the line-series columns. 1 = hourly, 24 = daily, 168 = weekly (default).
// Different strides cache independently both client- and server-side.
export async function fetchAlphaTimeseries(slug, stride = 168, worldviewId = null) {
  let url = `${BASE}/api/alphas/${encodeURIComponent(slug)}/timeseries?stride=${stride}`;
  if (worldviewId) url += `&worldview_id=${encodeURIComponent(worldviewId)}`;
  const res = await rivusFetch(url, {
    headers: getAuthHeaders(),
    rivusPriority: "background",
  });
  if (!res.ok) {
    const detail = await parseApiErrorBody(
      res,
      `Failed to fetch timeseries for ${slug}`,
    );
    throw new Error(detail);
  }
  return res.json();
}

// ---------------------------------------------------------------------------
// Alpha Correlation vs Pool — /api/alphas/{alpha_id}/correlations
// ---------------------------------------------------------------------------

/**
 * Fetch pairwise Spearman correlations for an alpha against the accepted pool.
 *
 * Correlations are computed over ALL accepted pool alphas that have signal
 * data; the top `limit` by absolute correlation are returned. `limit` is a
 * result cap on the ranked output, not a bound on how many alphas are scored.
 *
 * @param {string} alphaId - The target alpha id.
 * @param {string} worldviewId - The worldview scope.
 * @param {number} [limit=20] - Max number of ranked rows to return (top by |corr|).
 * @returns {Promise<{correlations: Array<{alpha_id:string,name:string,family:string,correlation:number}>, skip_count:number}>}
 */
export async function fetchAlphaCorrelations(alphaId, worldviewId, limit = 20) {
  const params = new URLSearchParams({
    worldview_id: worldviewId,
    limit: String(limit),
  });
  const url = `${BASE}/api/alphas/${encodeURIComponent(alphaId)}/correlations?${params}`;
  const res = await rivusFetch(url, {
    headers: getAuthHeaders(),
    rivusPriority: "background",
  });
  if (!res.ok) {
    const detail = await parseApiErrorBody(
      res,
      `Failed to fetch correlations for ${alphaId}`,
    );
    throw new Error(detail);
  }
  return res.json();
}

// ---------------------------------------------------------------------------
// MCP tool discovery — /api/mcp/tools
// ---------------------------------------------------------------------------

/**
 * Fetch available MCP tools, optionally filtered by page key.
 * Each tool: { name, description, page, prompt }
 * @param {string|null} page - Filter by page key (alpha | ml | strategies | production) or null for all.
 */
export async function fetchMcpTools(page = null) {
  const url = page
    ? `${BASE}/api/mcp/tools?page=${encodeURIComponent(page)}`
    : `${BASE}/api/mcp/tools`;
  const res = await rivusFetch(url, { headers: getAuthHeaders() });
  if (!res.ok) throw new Error(`Failed to fetch MCP tools: ${res.status}`);
  return res.json();
}

// ---------------------------------------------------------------------------
// Auth — logout + engine status
// ---------------------------------------------------------------------------

/**
 * Best-effort server-side logout. Always call before clearing localStorage
 * so the server can eventually blacklist the token once revocation is wired.
 * Swallows all errors — client clears the JWT regardless.
 */
export async function logoutUser() {
  try {
    await rivusFetch(`${BASE}/auth/logout`, {
      method: "POST",
      headers: getAuthHeaders(),
    });
  } catch {
    // network error — client proceeds with local logout regardless
  }
}

/**
 * Return the list of currently running paper/live engine entries.
 * Resolves to [] on any error so callers can treat absence as "no engines".
 */
export async function fetchLiveEnginePnl(engineId) {
  const res = await rivusFetch(
    `${BASE}/api/live/${encodeURIComponent(engineId)}/pnl`, { headers: getAuthHeaders() });
  if (!res.ok) return null;
  return res.json();
}

/**
 * Fetch recent log lines from a running paper/live engine.
 * Returns { logs: string[] } — empty array when no logs available.
 */
export async function fetchLiveEngineLogs(engineId, tail = 100) {
  const res = await rivusFetch(
    `${BASE}/api/live/${encodeURIComponent(engineId)}/logs?tail=${tail}`,
    { headers: getAuthHeaders(), signal: AbortSignal.timeout(8000) },
  );
  if (!res.ok) throw new Error(`Failed to fetch engine logs: ${res.status}`);
  return res.json();
}

export async function fetchLiveStrategies() {
  try {
    const path = "/api/live/strategies";
    const res = await rivusFetch(`${BASE}${path}`, {
      headers: getAuthHeaders(),
      ...pollFetchOptions(path),
    });
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data) ? data : (data.strategies ?? []);
  } catch {
    return [];
  }
}

// ---------------------------------------------------------------------------
// ML Research Campaign API helpers — real /api/research/ml-campaign endpoints
// ---------------------------------------------------------------------------

const ML_RESEARCH_CAMPAIGN_PATH = "/api/research/ml-campaign";
const ML_RESEARCH_CAMPAIGNS_PATH = "/api/research/ml-campaigns";

export async function startMlResearchCampaign(payload) {
  return campaignJson(ML_RESEARCH_CAMPAIGN_PATH, {
    method: "POST",
    body: payload,
    errorLabel: "startMlResearchCampaign failed",
  });
}

export async function fetchMlCampaign(campaignId) {
  return campaignJson(`${ML_RESEARCH_CAMPAIGN_PATH}/${encodeURIComponent(campaignId)}`, {
    errorLabel: "fetchMlCampaign: {status}",
  });
}

export async function fetchMlCampaigns(worldviewId = null) {
  const qs = worldviewId ? `?worldview_id=${encodeURIComponent(worldviewId)}` : "";
  return campaignJson(`${ML_RESEARCH_CAMPAIGNS_PATH}${qs}`, {
    errorLabel: "fetchMlCampaigns: {status}",
  });
}

export async function terminateMlResearchCampaign(campaignId) {
  return campaignJson(`${ML_RESEARCH_CAMPAIGN_PATH}/${encodeURIComponent(campaignId)}`, {
    method: "DELETE",
    errorLabel: "terminateMlResearchCampaign failed",
  });
}

export async function fetchMlResearchRegistry(worldviewId) {
  const qs = worldviewId
    ? `?worldview_id=${encodeURIComponent(worldviewId)}`
    : "";
  const res = await rivusFetch(`${BASE}/api/ml/research-registry${qs}`, {
    headers: getAuthHeaders(),
  });
  if (!res.ok) return { hypotheses: [] };
  return res.json();
}
