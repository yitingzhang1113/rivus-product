import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  fetchWorldviews,
  createWorldview,
  updateWorldview,
  deleteWorldview,
  patchWorldviewCriteria,
  fetchInstrumentCatalog,
  fetchWorldviewInstrumentMetrics,
} from "./api";
import { Button, Card, Kicker, Input, Select, Checkbox } from "./components/atoms";
import Tag from "./components/atoms/Tag";
import InstrumentPicker from "./components/sections/ml/InstrumentPicker";
import {
  LoadingState,
  ErrorState,
  EmptyState,
  ConfirmDialog,
  DataTable,
} from "./components/molecules";

const HORIZON_OPTIONS = ["1h", "4h", "1d"];
const BENCHMARK_OPTIONS = ["equal-weight", "btc-weight"];

// Sentinel editingId for the create-mode form (vs a real worldview id for
// edit mode). Compared in several render branches, so name it once.
const NEW_WORLDVIEW_ID = "new";

const CONTRACT_SUBTYPE_OPTIONS = [
  "threshold_above",
  "threshold_below",
  "direction",
  "ath",
  "price-ladder",
];

const GAME_TYPE_OPTIONS = ["regular", "playoff", "playin"];
const TEAM_MATCH_OPTIONS = ["either", "home", "away"];
const VALID_ALPHA_CRITERIA_OPS = new Set(["abs_gte", "abs_gt", "gte", "gt", "lt", "lte"]);

const CATEGORIES = ["Crypto", "NBA", "Described Events"];
const DEFAULT_ALPHA_CRITERIA = {
  accepted: {
    rules: [
      { field: "peak_ic", op: "gte", value: 0.03 },
      { field: "peak_ir", op: "gte", value: 0.1 },
      { field: "residual_ic", op: "gte", value: 0.03 },
    ],
  },
};
const PREDICTION_ALPHA_CRITERIA = {
  accepted: {
    rules: [
      { field: "peak_ic", op: "gte", value: 0.03 },
      { field: "peak_ir", op: "gte", value: 0.1 },
      { field: "residual_ic", op: "gte", value: 0.03 },
    ],
  },
};
const DEFAULT_IS_PERIOD = ["2021-06-01", "2024-09-30"];
const DEFAULT_OOS_START = "2024-10-01";
const DEFAULT_TRAINING_START = "2021-06-01";
const DEFAULT_TRAINING_END = "2024-09-24";

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

function criteriaText(criteria) {
  return JSON.stringify(criteria, null, 2);
}

function isCriteriaTextFor(text, criteria) {
  try {
    return JSON.stringify(JSON.parse(text)) === JSON.stringify(criteria);
  } catch {
    return false;
  }
}

// A reference_instruments entry is either a bare canonical symbol string or a
// { instrument_id, frequencies } object (the persisted / MCP shape). Extract the
// canonical id either way so the picker can key on it.
function refInstrumentId(entry) {
  if (typeof entry === "string") return entry;
  if (entry && typeof entry === "object" && typeof entry.instrument_id === "string") {
    return entry.instrument_id;
  }
  return null;
}

// Build the picker label for a catalog row: canonical id plus its available
// frequencies and overall date range (AC2: "sees available canonical symbols
// with available frequencies/date ranges").
function catalogRowLabel(row) {
  const freqs = Array.isArray(row.frequencies) ? row.frequencies : [];
  const names = freqs
    .map((f) => (typeof f === "string" ? f : f && f.frequency))
    .filter(Boolean);
  const starts = freqs.map((f) => f && f.start).filter(Boolean);
  const ends = freqs.map((f) => f && f.end).filter(Boolean);
  const parts = [row.instrument_id];
  if (names.length) parts.push(names.join("/"));
  if (starts.length) {
    const earliest = starts.slice().sort()[0];
    const latest = ends.length ? ends.slice().sort().slice(-1)[0] : "now";
    parts.push(`${earliest}→${latest}`);
  }
  return parts.join(" · ");
}

// Catalog-backed instrument selector: an asset-class filter, a searchable
// multi-select picker over canonical symbols, and removable chips for any
// already-selected ids the catalog does not recognize (e.g. legacy
// source-prefixed ids on an existing worldview) so editing never silently
// drops them.
function CatalogPickerField({
  label,
  title,
  testid,
  catalog,
  catalogLoading,
  catalogError,
  assetClass,
  onAssetClass,
  selected,
  onToggle,
  onSelectAll,
  onRemove,
}) {
  const assetClasses = useMemo(
    () => Array.from(new Set(catalog.map((r) => r.asset_class).filter(Boolean))).sort(),
    [catalog]
  );
  const rows = useMemo(
    () => (assetClass ? catalog.filter((r) => r.asset_class === assetClass) : catalog),
    [catalog, assetClass]
  );
  const instruments = useMemo(
    () => rows.map((r) => ({ symbol: r.instrument_id, label: catalogRowLabel(r) })),
    [rows]
  );
  const knownIds = useMemo(() => new Set(catalog.map((r) => r.instrument_id)), [catalog]);
  const unknownSelected = selected.filter((id) => !knownIds.has(id));
  const selectedSet = new Set(selected);

  return (
    <FieldLabel label={label} style={{ gridColumn: "1 / -1" }}>
      <div style={{ display: "flex", flexDirection: "column", gap: 8 }} data-testid={testid}>
        <Select
          value={assetClass}
          onChange={(e) => onAssetClass(e.target.value)}
          size="sm"
          aria-label={`${title} asset class`}
        >
          <option value="">All asset classes</option>
          {assetClasses.map((ac) => (
            <option key={ac} value={ac}>
              {ac}
            </option>
          ))}
        </Select>
        {catalogLoading && (
          <div className="muted mono" style={{ fontSize: 10.5 }}>
            Loading instrument catalog…
          </div>
        )}
        {catalogError && (
          <div className="mono" style={{ fontSize: 10.5, color: "var(--down)" }}>
            Failed to load instrument catalog: {catalogError}
          </div>
        )}
        {unknownSelected.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div className="mono" style={{ fontSize: 10.5, color: "var(--warn)" }}>
              Not in catalog — remove and re-pick to save:
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {unknownSelected.map((id) => (
                <Tag key={id} color="red" onRemove={() => onRemove(id)}>
                  {id}
                </Tag>
              ))}
            </div>
          </div>
        )}
        <InstrumentPicker
          instruments={instruments}
          selected={selectedSet}
          onToggle={onToggle}
          onSelectAll={onSelectAll}
          title={title}
        />
      </div>
    </FieldLabel>
  );
}

function emptyForm() {
  return {
    name: "",
    universe: [],
    reference_instruments: [],
    horizon: "1h",
    benchmark: "equal-weight",
    fee_taker_bps: 8,
    fee_maker_bps: 2,
    prediction_universes: [],
    is_start: DEFAULT_IS_PERIOD[0],
    is_end: DEFAULT_IS_PERIOD[1],
    oos_start: DEFAULT_OOS_START,
    oos_end: todayIso(),
    training_start: DEFAULT_TRAINING_START,
    training_end: DEFAULT_TRAINING_END,
    alpha_criteria_text: criteriaText(DEFAULT_ALPHA_CRITERIA),
  };
}

function formFromWorldview(wv) {
  const isPeriod = Array.isArray(wv.is_period) ? wv.is_period : [];
  const oosPeriod = Array.isArray(wv.oos_period) ? wv.oos_period : [];
  const alphaCriteria =
    wv.alpha_criteria && typeof wv.alpha_criteria === "object"
      ? wv.alpha_criteria
      : DEFAULT_ALPHA_CRITERIA;
  return {
    name: wv.name ?? "",
    universe: Array.isArray(wv.universe) ? wv.universe.filter((s) => typeof s === "string") : [],
    reference_instruments: Array.isArray(wv.reference_instruments)
      ? wv.reference_instruments.map(refInstrumentId).filter((id) => id !== null)
      : [],
    horizon: wv.horizon ?? "1h",
    benchmark: wv.benchmark ?? "equal-weight",
    fee_taker_bps: wv.fee_taker_bps ?? 8,
    fee_maker_bps: wv.fee_maker_bps ?? 2,
    prediction_universes: Array.isArray(wv.prediction_universes) ? wv.prediction_universes : [],
    is_start: isPeriod[0] ?? DEFAULT_IS_PERIOD[0],
    is_end: isPeriod[1] ?? DEFAULT_IS_PERIOD[1],
    oos_start: oosPeriod[0] ?? DEFAULT_OOS_START,
    oos_end: oosPeriod[1] ?? todayIso(),
    training_start: wv.training_start ?? DEFAULT_TRAINING_START,
    training_end: wv.training_end ?? DEFAULT_TRAINING_END,
    alpha_criteria_text: criteriaText(alphaCriteria),
  };
}

function isRollingForm(form) {
  return Array.isArray(form.prediction_universes) && form.prediction_universes.length > 0;
}

function parseAlphaCriteria(text) {
  const parsed = JSON.parse(text);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("Alpha criteria must be a JSON object");
  }
  if (!parsed.accepted || !Array.isArray(parsed.accepted.rules)) {
    throw new Error("Alpha criteria must include accepted.rules");
  }
  for (const sectionKey of ["accepted", "full_alpha", "alpha_pool"]) {
    const section = parsed[sectionKey];
    if (section == null) continue;
    if (!section || typeof section !== "object" || !Array.isArray(section.rules)) {
      throw new Error(`Alpha criteria ${sectionKey}.rules must be a list`);
    }
    for (const rule of section.rules) {
      if (!rule || typeof rule !== "object") {
        throw new Error("Alpha criteria rules must be JSON objects");
      }
      if (!rule.field || !rule.op || rule.value == null) {
        throw new Error("Alpha criteria rules require field, op, and value");
      }
      if (!VALID_ALPHA_CRITERIA_OPS.has(rule.op)) {
        throw new Error(`Unknown alpha criteria op: ${rule.op}`);
      }
    }
  }
  return parsed;
}

function buildPayload(form) {
  const rolling = isRollingForm(form);
  const alphaCriteria = parseAlphaCriteria(form.alpha_criteria_text);
  return {
    name: form.name.trim(),
    universe: rolling ? [] : [...form.universe],
    reference_instruments: rolling ? [] : [...form.reference_instruments],
    horizon: form.horizon,
    benchmark: form.benchmark,
    fee_taker_bps: Number(form.fee_taker_bps),
    fee_maker_bps: Number(form.fee_maker_bps),
    prediction_universes: form.prediction_universes,
    is_period: [form.is_start, form.is_end],
    oos_period: [form.oos_start, form.oos_end],
    training_start: form.training_start,
    training_end: form.training_end,
    alpha_criteria: alphaCriteria,
  };
}

function categoryForFilter(filt) {
  if (!filt || typeof filt !== "object") return "Crypto";
  const ac = filt.asset_class;
  if (ac === "nba") return "NBA";
  if (ac === "ai_events" || ac === "described_events") return "Described Events";
  return "Crypto";
}

function filterSummary(filt) {
  if (!filt || typeof filt !== "object") return "";
  const cat = categoryForFilter(filt);
  if (cat === "Crypto") {
    const parts = [filt.underlying || "?", filt.contract_subtype || "any"];
    if (filt.max_contracts != null) parts.push(`max ${filt.max_contracts}`);
    return parts.join(" / ");
  }
  if (cat === "NBA") {
    const types = Array.isArray(filt.game_types) ? filt.game_types.join(", ") : "playoff";
    return `NBA ${types}`;
  }
  if (cat === "Described Events") {
    return filt.criteria ? String(filt.criteria).slice(0, 40) : "Described Events";
  }
  return "";
}

function validateFilter(filt) {
  const cat = categoryForFilter(filt);
  if (cat === "Crypto") {
    if (!filt.underlying || !String(filt.underlying).trim()) return "Underlying is required";
  }
  if (cat === "NBA") {
    if (!Array.isArray(filt.game_types) || filt.game_types.length === 0)
      return "At least one game type must be selected";
  }
  if (cat === "Described Events") {
    if (!filt.criteria || !String(filt.criteria).trim()) return "Criteria is required";
  }
  return null;
}

function validateForm(form) {
  if (!form.name.trim()) return "Name is required";
  const rolling = isRollingForm(form);
  if (!rolling && (!Array.isArray(form.universe) || form.universe.length === 0))
    return "Universe must list at least one instrument (or add a Rolling Universe filter)";
  if (rolling) {
    for (const filt of form.prediction_universes) {
      const err = validateFilter(filt);
      if (err) return err;
    }
  }
  if (Number.isNaN(Number(form.fee_taker_bps))) return "Fee taker bps must be a number";
  if (Number.isNaN(Number(form.fee_maker_bps))) return "Fee maker bps must be a number";
  const dateFields = [
    ["IS start", form.is_start],
    ["IS end", form.is_end],
    ["OOS start", form.oos_start],
    ["OOS end", form.oos_end],
    ["Training start", form.training_start],
    ["Training end", form.training_end],
  ];
  for (const [label, value] of dateFields) {
    if (!value) return `${label} is required`;
    if (Number.isNaN(Date.parse(`${value}T00:00:00Z`))) return `${label} must be an ISO date`;
  }
  if (form.is_start > form.is_end) return "IS start must be on or before IS end";
  if (form.oos_start > form.oos_end) return "OOS start must be on or before OOS end";
  if (form.training_start > form.training_end)
    return "Training start must be on or before Training end";
  try {
    parseAlphaCriteria(form.alpha_criteria_text);
  } catch (err) {
    return err.message;
  }
  return null;
}

function emptyFilterForCategory(cat) {
  if (cat === "NBA") {
    return {
      asset_class: "nba",
      game_types: ["playoff"],
      teams: [],
      team_match: "either",
      min_games_played: null,
      wins_team: null,
      min_wins: null,
      max_wins: null,
      require_polymarket_prices: true,
      require_bars: true,
    };
  }
  if (cat === "Described Events") {
    return {
      asset_class: "described_events",
      criteria: "",
      exclude_keywords: [],
      min_ai_score: 0.7,
      max_contracts: null,
    };
  }
  return {
    asset_class: "polymarket_crypto",
    underlying: "",
    contract_subtype: "threshold_above",
    max_contracts: null,
    min_expiry_days_from_backtest_start: 0,
    min_duration_minutes: null,
    max_duration_minutes: null,
  };
}

function formatRollingUniverseLabel(filt) {
  if (!filt || typeof filt !== "object") return null;
  const cat = categoryForFilter(filt);
  const summary = filterSummary(filt);
  return `${cat}: ${summary}`;
}

function normalizeWorldview(wv) {
  const universeList = Array.isArray(wv.universe)
    ? wv.universe
    : typeof wv.universe === "string"
    ? wv.universe.split(/[,\n]/).map((s) => s.trim()).filter(Boolean)
    : [];
  const predictionUniverses = Array.isArray(wv.prediction_universes)
    ? wv.prediction_universes
    : [];
  const alphaCriteria =
    wv.alpha_criteria && typeof wv.alpha_criteria === "object"
      ? wv.alpha_criteria
      : DEFAULT_ALPHA_CRITERIA;
  const isRolling = predictionUniverses.length > 0;
  const rollingFilter = isRolling ? predictionUniverses[0] : null;
  const rollingLabel = formatRollingUniverseLabel(rollingFilter);
  return {
    ...wv,
    universeList,
    prediction_universes: predictionUniverses,
    isRolling,
    rollingFilter,
    rollingLabel,
    summary: isRolling
      ? predictionUniverses.map((f) => formatRollingUniverseLabel(f)).filter(Boolean).join("; ") || "Rolling universe"
      : universeList.length === 0
      ? "—"
      : universeList.length <= 3
      ? universeList.join(", ")
      : `${universeList.slice(0, 3).join(", ")} +${universeList.length - 3} more`,
    live: typeof wv.live === "number" ? wv.live : 0,
    alphas: typeof wv.alphas === "number" ? wv.alphas : null,
    benchmark: wv.benchmark || "equal-weight",
    horizon: wv.horizon || "—",
    fee_taker_bps: wv.fee_taker_bps ?? 0,
    fee_maker_bps: wv.fee_maker_bps ?? 0,
    alpha_criteria: alphaCriteria,
    active: Boolean(wv.active),
  };
}

export default function WorldviewsView() {
  const [worldviews, setWorldviews] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [editingId, setEditingId] = useState(null);
  const [form, setForm] = useState(emptyForm());
  const [formError, setFormError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);
  const [detailScrollRequest, setDetailScrollRequest] = useState(0);
  const detailRef = useRef(null);

  async function reload({ showLoading = true } = {}) {
    if (showLoading) setLoading(true);
    setError(null);
    try {
      const list = await fetchWorldviews();
      setWorldviews(list);
    } catch (err) {
      setError(err);
    } finally {
      if (showLoading) setLoading(false);
    }
  }

  useEffect(() => {
    reload();
  }, []);

  function openCreate() {
    setEditingId(NEW_WORLDVIEW_ID);
    setForm(emptyForm());
    setFormError(null);
  }

  function openEdit(wv) {
    setEditingId(wv.id);
    setForm(formFromWorldview(wv));
    setFormError(null);
    setDetailScrollRequest((prev) => prev + 1);
  }

  function closeForm() {
    setEditingId(null);
    setFormError(null);
  }

  async function handleSave() {
    const validationError = validateForm(form);
    if (validationError) {
      setFormError(validationError);
      return;
    }
    setBusy(true);
    setFormError(null);
    try {
      const payload = buildPayload(form);
      if (editingId === NEW_WORLDVIEW_ID) {
        await createWorldview(payload);
      } else {
        await updateWorldview(editingId, payload);
      }
      await reload();
      closeForm();
    } catch (err) {
      setFormError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(id) {
    setBusy(true);
    try {
      await deleteWorldview(id);
      setConfirmDeleteId(null);
      if (selectedId === id) setSelectedId(null);
      await reload();
    } catch (err) {
      setError(err);
      setConfirmDeleteId(null);
    } finally {
      setBusy(false);
    }
  }

  const normalized = worldviews.map(normalizeWorldview);
  const selected =
    normalized.find((wv) => wv.id === selectedId) || normalized[0] || null;

  function selectWorldview(id) {
    setSelectedId(id);
    setDetailScrollRequest((prev) => prev + 1);
  }

  function drillIntoInstrument(worldviewId, instrumentId) {
    const params = new URLSearchParams();
    if (worldviewId) params.set("worldview_id", worldviewId);
    if (instrumentId) params.set("instrument", instrumentId);
    const search = params.toString();
    window.location.assign(search ? `/alpha-pool?${search}` : "/alpha-pool");
  }

  useEffect(() => {
    if (detailScrollRequest === 0 || !detailRef.current) return;
    const frame = window.requestAnimationFrame(() => {
      detailRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [detailScrollRequest, selected?.id, editingId]);

  return (
    <div className="view view-narrow" data-screen-label="Worldviews">
      <header className="page-head">
        <div className="page-head-l">
          <div className="page-eyebrow">Research Setup</div>
          <h1 className="page-title">Worldviews</h1>
          <p className="page-sub">
            Create, edit, and inspect worldview universes, horizons, benchmarks
            and fee models.
          </p>
        </div>
        <div className="page-head-r">
          <Button variant="primary" size="sm" onClick={openCreate}>
            + New worldview
          </Button>
        </div>
      </header>

      <div className="page-body">
        {loading ? (
          <LoadingState rows={3} cols={3} />
        ) : error ? (
          <ErrorState error={error} onRetry={reload} />
        ) : normalized.length === 0 && editingId !== NEW_WORLDVIEW_ID ? (
          <EmptyState
            message="No worldviews yet."
            action={{ label: "Create worldview", onClick: openCreate }}
          />
        ) : (
          <>
            {editingId === NEW_WORLDVIEW_ID && (
              <Card variant="ghost" padding="md">
                <WorldviewForm
                  title="New worldview"
                  form={form}
                  setForm={setForm}
                  formError={formError}
                  busy={busy}
                  onSave={handleSave}
                  onCancel={closeForm}
                  embedded
                  resetKey={NEW_WORLDVIEW_ID}
                />
              </Card>
            )}
            {normalized.length > 0 && (
              <div className="wv-grid">
                {normalized.map((wv) => {
                  const isActiveSelection = selected && selected.id === wv.id;
                  const cardClass = ["wv-card", wv.active ? "is-active" : ""]
                    .filter(Boolean)
                    .join(" ");
                  return (
                    <button
                      type="button"
                      key={wv.id}
                      className={cardClass}
                      onClick={() => selectWorldview(wv.id)}
                      aria-pressed={isActiveSelection}
                      aria-label={`Select worldview ${wv.name}`}
                      style={
                        isActiveSelection && !wv.active
                          ? { borderColor: "var(--accent)" }
                          : undefined
                      }
                    >
                      <div className="wv-card-head">
                        <span className="wv-card-eyebrow mono">{wv.id}</span>
                        {wv.active && (
                          <span className="chip accent">
                            <span className="chip-dot" aria-hidden="true" />
                            active
                          </span>
                        )}
                      </div>
                      <h3 className="wv-card-title">{wv.name}</h3>
                      <p className="wv-card-summary mono">{wv.summary}</p>
                      <div className="wv-card-stats">
                        <div>
                          <span className="kpi-label">Horizon</span>
                          <span className="mono">{wv.horizon}</span>
                        </div>
                        <div>
                          <span className="kpi-label">Alphas</span>
                          <span className="mono">
                            {wv.alphas == null ? "—" : wv.alphas}
                          </span>
                        </div>
                        <div>
                          <span className="kpi-label">Live</span>
                          <span className="mono">{wv.live}</span>
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}

            {selected && (
              <WorldviewDetail
                rootRef={detailRef}
                wv={selected}
                busy={busy}
                isEditing={editingId === selected.id}
                isConfirmingDelete={confirmDeleteId === selected.id}
                form={form}
                setForm={setForm}
                formError={formError}
                onEdit={() => openEdit(selected)}
                onCancelEdit={closeForm}
                onSave={handleSave}
                onAskDelete={() => setConfirmDeleteId(selected.id)}
                onCancelDelete={() => setConfirmDeleteId(null)}
                onConfirmDelete={() => handleDelete(selected.id)}
                onSelectInstrument={(instrumentId) =>
                  drillIntoInstrument(selected.id, instrumentId)
                }
              />
            )}
          </>
        )}
      </div>
    </div>
  );
}

function WorldviewDetail({
  rootRef,
  wv,
  busy,
  isEditing,
  isConfirmingDelete,
  form,
  setForm,
  formError,
  onEdit,
  onCancelEdit,
  onSave,
  onAskDelete,
  onCancelDelete,
  onConfirmDelete,
  onSelectInstrument,
}) {
  return (
    <div className="wv-detail" ref={rootRef}>
      <div className="wv-detail-head">
        <h2 className="card-title">{wv.id}</h2>
        <div className="wv-detail-actions">
          <Button size="sm" variant="ghost" onClick={onEdit} disabled={busy}>
            Edit
          </Button>
          <Button
            size="sm"
            variant="red-outline"
            onClick={onAskDelete}
            disabled={busy}
          >
            Delete
          </Button>
        </div>
      </div>

      {isEditing && (
        <Card variant="ghost" padding="md">
          <WorldviewForm
            title={`Edit ${wv.name}`}
            form={form}
            setForm={setForm}
            formError={formError}
            busy={busy}
            onSave={onSave}
            onCancel={onCancelEdit}
            embedded
            resetKey={wv.id}
          />
        </Card>
      )}

      {!isEditing && (
        <Card>
          <div className="card-head">
            <h4 className="card-title">Configuration</h4>
          </div>
          <div className="wv-config">
            <div>
              <div className="kpi-label">Horizon</div>
              <div className="wv-config-v mono">{wv.horizon}</div>
            </div>
            <div>
              <div className="kpi-label">Benchmark</div>
              <div className="wv-config-v mono">{wv.benchmark}</div>
            </div>
            <div>
              <div className="kpi-label">Fee taker</div>
              <div className="wv-config-v mono">{wv.fee_taker_bps} bps</div>
            </div>
            <div>
              <div className="kpi-label">Fee maker</div>
              <div className="wv-config-v mono">{wv.fee_maker_bps} bps</div>
            </div>
            {Array.isArray(wv.is_period) && wv.is_period.length === 2 && (
              <div>
                <div className="kpi-label">IS period</div>
                <div className="wv-config-v mono">{wv.is_period[0]} → {wv.is_period[1]}</div>
              </div>
            )}
            {Array.isArray(wv.oos_period) && wv.oos_period.length === 2 && (
              <div>
                <div className="kpi-label">OOS period</div>
                <div className="wv-config-v mono">{wv.oos_period[0]} → {wv.oos_period[1]}</div>
              </div>
            )}
            {wv.training_start && wv.training_end && (
              <div>
                <div className="kpi-label">Training</div>
                <div className="wv-config-v mono">{wv.training_start} → {wv.training_end}</div>
              </div>
            )}
          </div>
        </Card>
      )}

      <Card>
        <div className="card-head">
          <h4 className="card-title">Universe</h4>
          <span className="card-sub">
            {wv.isRolling
              ? `rolling (${wv.prediction_universes.length} filter${wv.prediction_universes.length === 1 ? "" : "s"})`
              : `${wv.universeList.length} instrument${
                  wv.universeList.length === 1 ? "" : "s"
                }`}
          </span>
        </div>
        {wv.isRolling ? (
          <RollingUniverseSummaryList filters={wv.prediction_universes} />
        ) : wv.universeList.length === 0 ? (
          <div className="muted mono" style={{ fontSize: 12 }}>
            No instruments configured.
          </div>
        ) : (
          <div className="wv-universe">
            {wv.universeList.map((s) => (
              <button
                key={s}
                type="button"
                className="tag wv-universe-instrument"
                onClick={() => onSelectInstrument?.(s)}
                aria-label={`Open ${s} in Alpha Pool`}
              >
                {s}
              </button>
            ))}
          </div>
        )}
      </Card>

      <UniverseMetricsPanel
        worldviewId={wv.id}
        instruments={wv.universeList}
        onSelectInstrument={onSelectInstrument}
      />

      <ConfirmDialog
        open={isConfirmingDelete}
        title={`Delete worldview ${wv.id}?`}
        impactSummary={
          <>
            This permanently removes worldview <code>{wv.id}</code> and its
            saved configuration.
          </>
        }
        destructiveLabel="Delete worldview"
        onConfirm={onConfirmDelete}
        onCancel={onCancelDelete}
      />
    </div>
  );
}

const METRIC_COLUMNS = [
  { key: "instrument", label: "Instrument", mono: true },
  { key: "price", label: "Price", mono: true, align: "right" },
  { key: "change", label: "% Change", mono: true, align: "right" },
  { key: "macd", label: "MACD", mono: true, align: "right" },
  { key: "kdj", label: "KDJ", mono: true, align: "right" },
  { key: "rsi", label: "RSI", mono: true, align: "right" },
];

function formatMetricValue(value) {
  if (value == null || value === "") return "—";
  if (typeof value === "number" && Number.isFinite(value)) {
    return Number.isInteger(value) ? String(value) : value.toFixed(2);
  }
  return String(value);
}

function metricField(row, ...keys) {
  for (const key of keys) {
    if (row && row[key] != null && row[key] !== "") return row[key];
  }
  return null;
}

function UniverseMetricsPanel({ worldviewId, instruments, onSelectInstrument }) {
  const [state, setState] = useState({
    loading: true,
    error: null,
    available: false,
    rows: [],
  });

  useEffect(() => {
    let cancelled = false;
    setState({ loading: true, error: null, available: false, rows: [] });
    fetchWorldviewInstrumentMetrics(worldviewId)
      .then((payload) => {
        if (cancelled) return;
        const list = Array.isArray(payload?.instruments) ? payload.instruments : [];
        setState({
          loading: false,
          error: null,
          available: Boolean(payload?.available) && list.length > 0,
          rows: list,
        });
      })
      .catch((err) => {
        if (cancelled) return;
        setState({
          loading: false,
          error: err,
          available: false,
          rows: [],
        });
      });
    return () => {
      cancelled = true;
    };
  }, [worldviewId]);

  const tableRows = state.rows.map((row, idx) => {
    const instrument =
      metricField(row, "instrument_id", "instrument", "symbol", "id") ??
      instruments[idx] ??
      `instrument-${idx}`;
    return {
      instrument,
      price: formatMetricValue(metricField(row, "price", "last", "last_price", "close")),
      change: formatMetricValue(
        metricField(row, "pct_change", "percent_change", "change_pct", "change")
      ),
      macd: formatMetricValue(metricField(row, "macd", "MACD")),
      kdj: formatMetricValue(metricField(row, "kdj", "KDJ")),
      rsi: formatMetricValue(metricField(row, "rsi", "RSI")),
    };
  });

  return (
    <Card data-testid="wv-instrument-metrics">
      <div className="card-head">
        <h4 className="card-title">Instrument metrics</h4>
        <span className="card-sub">Price, % change, MACD / KDJ / RSI</span>
      </div>
      {state.loading ? (
        <LoadingState rows={3} cols={1} />
      ) : state.error ? (
        <ErrorState error={state.error} />
      ) : !state.available ? (
        <EmptyState
          message="Live quotes and technicals are not available for this worldview. No synthetic prices or indicators are shown."
        />
      ) : (
        <DataTable
          columns={METRIC_COLUMNS}
          rows={tableRows}
          keyFn={(row) => row.instrument}
          onRowClick={(row) => onSelectInstrument?.(row.instrument)}
          emptyMessage="No instrument metrics returned."
        />
      )}
    </Card>
  );
}

function RollingUniverseSummaryList({ filters }) {
  if (!filters || filters.length === 0) {
    return (
      <div className="muted mono" style={{ fontSize: 12 }}>
        Rolling universe configured but no filters defined.
      </div>
    );
  }
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {filters.map((filt, idx) => {
        const cat = categoryForFilter(filt);
        const summary = filterSummary(filt);
        return (
          <div
            key={idx}
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              padding: "6px 10px",
              borderRadius: "var(--r-sm)",
              background: "var(--bg-1)",
            }}
          >
            <CategoryBadge category={cat} />
            <span className="mono" style={{ fontSize: 12 }}>{summary}</span>
          </div>
        );
      })}
    </div>
  );
}

function CategoryBadge({ category }) {
  const colorMap = {
    Crypto: "var(--accent)",
    NBA: "var(--info)",
    "Described Events": "var(--violet)",
  };
  const color = colorMap[category] || "var(--ink-3)";
  return (
    <span
      style={{
        display: "inline-block",
        padding: "2px 7px",
        borderRadius: "var(--r-pill)",
        background: `color-mix(in srgb, ${color} 12%, transparent)`,
        border: `1px solid color-mix(in srgb, ${color} 35%, transparent)`,
        color,
        fontFamily: "var(--mono)",
        fontSize: 10,
        fontWeight: 600,
        letterSpacing: "0.08em",
      }}
    >
      {category}
    </span>
  );
}

function WorldviewForm({
  title,
  form,
  setForm,
  formError,
  busy,
  onSave,
  onCancel,
  embedded = false,
  resetKey,
}) {
  const [mode, setMode] = useState(isRollingForm(form) ? "rolling" : "static");
  const [editingFilterIdx, setEditingFilterIdx] = useState(null);
  const [filterDraft, setFilterDraft] = useState(null);
  const [catalog, setCatalog] = useState([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState(null);
  const [universeAssetClass, setUniverseAssetClass] = useState("");
  const [refAssetClass, setRefAssetClass] = useState("");

  useEffect(() => {
    setMode(isRollingForm(form) ? "rolling" : "static");
    setEditingFilterIdx(null);
    setFilterDraft(null);
  }, [resetKey]);

  useEffect(() => {
    let cancelled = false;
    setCatalogLoading(true);
    setCatalogError(null);
    fetchInstrumentCatalog()
      .then((data) => {
        if (cancelled) return;
        setCatalog(Array.isArray(data?.instruments) ? data.instruments : []);
      })
      .catch((e) => {
        if (!cancelled) setCatalogError(e.message || String(e));
      })
      .finally(() => {
        if (!cancelled) setCatalogLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  function setField(name, value) {
    setForm((prev) => ({ ...prev, [name]: value }));
  }

  function toggleInstrument(field, symbol) {
    setForm((prev) => {
      const set = new Set(prev[field]);
      if (set.has(symbol)) set.delete(symbol);
      else set.add(symbol);
      return { ...prev, [field]: Array.from(set) };
    });
  }

  function selectAllInstruments(field, symbols) {
    setForm((prev) => {
      const set = new Set(prev[field]);
      const allIn = symbols.length > 0 && symbols.every((s) => set.has(s));
      symbols.forEach((s) => (allIn ? set.delete(s) : set.add(s)));
      return { ...prev, [field]: Array.from(set) };
    });
  }

  function removeInstrument(field, symbol) {
    setForm((prev) => ({
      ...prev,
      [field]: prev[field].filter((s) => s !== symbol),
    }));
  }

  function switchMode(newMode) {
    setMode(newMode);
    if (newMode === "static") {
      setForm((prev) => ({
        ...prev,
        prediction_universes: [],
        alpha_criteria_text: isCriteriaTextFor(
          prev.alpha_criteria_text,
          PREDICTION_ALPHA_CRITERIA
        )
          ? criteriaText(DEFAULT_ALPHA_CRITERIA)
          : prev.alpha_criteria_text,
      }));
      setEditingFilterIdx(null);
      setFilterDraft(null);
    } else {
      setForm((prev) => ({
        ...prev,
        alpha_criteria_text: isCriteriaTextFor(prev.alpha_criteria_text, DEFAULT_ALPHA_CRITERIA)
          ? criteriaText(PREDICTION_ALPHA_CRITERIA)
          : prev.alpha_criteria_text,
      }));
    }
  }

  function handleAddFilter() {
    const draft = emptyFilterForCategory("Crypto");
    setFilterDraft(draft);
    setEditingFilterIdx("new");
  }

  function handleEditFilter(idx) {
    setFilterDraft({ ...form.prediction_universes[idx] });
    setEditingFilterIdx(idx);
  }

  function handleRemoveFilter(idx) {
    setForm((prev) => {
      const next = prev.prediction_universes.filter((_, i) => i !== idx);
      return { ...prev, prediction_universes: next };
    });
    if (editingFilterIdx === idx) {
      setEditingFilterIdx(null);
      setFilterDraft(null);
    }
  }

  function handleSaveFilter() {
    if (!filterDraft) return;
    setForm((prev) => {
      const arr = [...prev.prediction_universes];
      if (editingFilterIdx === "new") {
        arr.push(filterDraft);
      } else {
        arr[editingFilterIdx] = filterDraft;
      }
      return { ...prev, prediction_universes: arr };
    });
    setEditingFilterIdx(null);
    setFilterDraft(null);
  }

  function handleCancelFilter() {
    setEditingFilterIdx(null);
    setFilterDraft(null);
  }

  const rolling = mode === "rolling";

  function handleSubmit(event) {
    event.preventDefault();
    onSave();
  }

  return (
    <form
      onSubmit={handleSubmit}
      aria-label={title}
      aria-describedby={formError ? "worldview-form-error" : undefined}
      style={{ display: "flex", flexDirection: "column", gap: 12 }}
    >
      {!embedded && (
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <Kicker>{title}</Kicker>
        </div>
      )}

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
          columnGap: 12,
          rowGap: 10,
        }}
      >
        <FieldLabel label="Name">
          <Input
            value={form.name}
            onChange={(e) => setField("name", e.target.value)}
            placeholder="crypto-top20-1d"
            mono
            style={{ width: "100%" }}
            autoFocus
          />
        </FieldLabel>

        <FieldLabel label="Horizon">
          <Select
            value={form.horizon}
            onChange={(e) => setField("horizon", e.target.value)}
            style={{ width: "100%" }}
          >
            {HORIZON_OPTIONS.map((h) => (
              <option key={h} value={h}>{h}</option>
            ))}
          </Select>
        </FieldLabel>

        <FieldLabel label="Benchmark">
          <Select
            value={form.benchmark}
            onChange={(e) => setField("benchmark", e.target.value)}
            style={{ width: "100%" }}
          >
            {BENCHMARK_OPTIONS.map((b) => (
              <option key={b} value={b}>{b}</option>
            ))}
          </Select>
        </FieldLabel>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
          <FieldLabel label="Fee taker (bps)">
            <Input
              type="number"
              min="0"
              value={form.fee_taker_bps}
              onChange={(e) => setField("fee_taker_bps", e.target.value)}
              mono
              style={{ width: "100%" }}
            />
          </FieldLabel>
          <FieldLabel label="Fee maker (bps)">
            <Input
              type="number"
              min="0"
              value={form.fee_maker_bps}
              onChange={(e) => setField("fee_maker_bps", e.target.value)}
              mono
              style={{ width: "100%" }}
            />
          </FieldLabel>
        </div>

        <div
          style={{
            gridColumn: "1 / -1",
            display: "grid",
            gridTemplateColumns: "repeat(3, minmax(0, 1fr))",
            gap: 8,
          }}
        >
          <FieldLabel label="IS start">
            <Input
              type="date"
              value={form.is_start}
              onChange={(e) => setField("is_start", e.target.value)}
              mono
              style={{ width: "100%" }}
            />
          </FieldLabel>
          <FieldLabel label="IS end">
            <Input
              type="date"
              value={form.is_end}
              onChange={(e) => setField("is_end", e.target.value)}
              mono
              style={{ width: "100%" }}
            />
          </FieldLabel>
          <FieldLabel label="Training start">
            <Input
              type="date"
              value={form.training_start}
              onChange={(e) => setField("training_start", e.target.value)}
              mono
              style={{ width: "100%" }}
            />
          </FieldLabel>
          <FieldLabel label="OOS start">
            <Input
              type="date"
              value={form.oos_start}
              onChange={(e) => setField("oos_start", e.target.value)}
              mono
              style={{ width: "100%" }}
            />
          </FieldLabel>
          <FieldLabel label="OOS end">
            <Input
              type="date"
              value={form.oos_end}
              onChange={(e) => setField("oos_end", e.target.value)}
              mono
              style={{ width: "100%" }}
            />
          </FieldLabel>
          <FieldLabel label="Training end">
            <Input
              type="date"
              value={form.training_end}
              onChange={(e) => setField("training_end", e.target.value)}
              mono
              style={{ width: "100%" }}
            />
          </FieldLabel>
        </div>

        <div style={{ gridColumn: "1 / -1", display: "flex", gap: 8, marginBottom: 4 }}>
          <Button
            size="sm"
            variant={mode === "static" ? "primary" : "default"}
            onClick={() => switchMode("static")}
            data-testid="mode-static"
          >
            Static
          </Button>
          <Button
            size="sm"
            variant={mode === "rolling" ? "primary" : "default"}
            onClick={() => switchMode("rolling")}
            data-testid="mode-rolling"
          >
            Rolling
          </Button>
        </div>

        {!rolling && (
          <CatalogPickerField
            label="Universe"
            title="UNIVERSE"
            testid="universe-picker"
            catalog={catalog}
            catalogLoading={catalogLoading}
            catalogError={catalogError}
            assetClass={universeAssetClass}
            onAssetClass={setUniverseAssetClass}
            selected={form.universe}
            onToggle={(s) => toggleInstrument("universe", s)}
            onSelectAll={(symbols) => selectAllInstruments("universe", symbols)}
            onRemove={(s) => removeInstrument("universe", s)}
          />
        )}

        {!rolling && (
          <CatalogPickerField
            label="Reference instruments (optional)"
            title="REFERENCE"
            testid="reference-picker"
            catalog={catalog}
            catalogLoading={catalogLoading}
            catalogError={catalogError}
            assetClass={refAssetClass}
            onAssetClass={setRefAssetClass}
            selected={form.reference_instruments}
            onToggle={(s) => toggleInstrument("reference_instruments", s)}
            onSelectAll={(symbols) => selectAllInstruments("reference_instruments", symbols)}
            onRemove={(s) => removeInstrument("reference_instruments", s)}
          />
        )}

        {rolling && (
          <div style={{ gridColumn: "1 / -1" }}>
            <div
              style={{
                borderTop: "1px dashed var(--stroke-ghost)",
                paddingTop: 12,
                marginTop: 4,
              }}
            >
              <Kicker>Rolling Universe (prediction markets)</Kicker>
              <div className="muted mono" style={{ fontSize: 10.5, marginTop: 4, marginBottom: 10 }}>
                Add filters below to build a rolling universe. Each filter resolves instruments at backtest time.
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {form.prediction_universes.map((filt, idx) => {
                  const cat = categoryForFilter(filt);
                  const summary = filterSummary(filt);
                  const isExpanded = editingFilterIdx === idx;
                  return (
                    <div key={idx}>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          padding: "6px 10px",
                          borderRadius: "var(--r-sm)",
                          background: "var(--bg-1)",
                          border: "1px solid var(--line)",
                        }}
                      >
                        <CategoryBadge category={cat} />
                        <span className="mono" style={{ fontSize: 12, flex: 1 }}>{summary}</span>
                        <Button size="sm" onClick={() => handleEditFilter(idx)} disabled={isExpanded}>
                          Edit
                        </Button>
                        <Button
                          size="sm"
                          variant="red-outline"
                          onClick={() => handleRemoveFilter(idx)}
                          aria-label={`Remove ${cat} filter ${idx + 1}`}
                          title={`Remove ${cat} filter`}
                        >
                          ✕
                        </Button>
                      </div>
                      {isExpanded && filterDraft && (
                        <FilterEditor
                          draft={filterDraft}
                          setDraft={setFilterDraft}
                          onSave={handleSaveFilter}
                          onCancel={handleCancelFilter}
                          saveLabel="Save"
                        />
                      )}
                    </div>
                  );
                })}

                {editingFilterIdx === "new" && filterDraft && (
                  <FilterEditor
                    draft={filterDraft}
                    setDraft={setFilterDraft}
                    onSave={handleSaveFilter}
                    onCancel={handleCancelFilter}
                    saveLabel="Add"
                  />
                )}

                {editingFilterIdx === null && (
                  <Button
                    size="sm"
                    onClick={handleAddFilter}
                    data-testid="add-filter"
                    style={{ alignSelf: "flex-start" }}
                  >
                    + Add filter
                  </Button>
                )}
              </div>
            </div>
          </div>
        )}

        <FieldLabel label="Alpha criteria" style={{ gridColumn: "1 / -1" }}>
          <textarea
            value={form.alpha_criteria_text}
            onChange={(e) => setField("alpha_criteria_text", e.target.value)}
            rows={7}
            style={{
              width: "100%",
              border: "1px solid var(--stroke-ghost)",
              borderRadius: 5,
              background: "var(--bg-2)",
              color: "var(--ink)",
              outline: "none",
              padding: "6px 10px",
              fontFamily: "var(--mono)",
              fontSize: 11,
              resize: "vertical",
              minHeight: 120,
            }}
          />
        </FieldLabel>
      </div>

      {formError && (
        <div
          id="worldview-form-error"
          role="alert"
          style={{ color: "var(--red)", fontSize: 12, fontFamily: "var(--mono)" }}
        >
          {formError}
        </div>
      )}

      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
        <Button size="sm" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
        <Button variant="primary" size="sm" type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </Button>
      </div>
    </form>
  );
}

function FilterEditor({ draft, setDraft, onSave, onCancel, saveLabel }) {
  const [category, setCategory] = useState(categoryForFilter(draft));

  function handleCategoryChange(cat) {
    setCategory(cat);
    setDraft(emptyFilterForCategory(cat));
  }

  function setDraftField(name, value) {
    setDraft((prev) => ({ ...prev, [name]: value }));
  }

  return (
    <div
      style={{
        padding: "12px 14px",
        borderRadius: "var(--r-sm)",
        background: "var(--bg-1)",
        border: "1px solid var(--line-2)",
        marginTop: 6,
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
        <span className="muted mono" style={{ fontSize: 10.5, marginRight: 4 }}>Category:</span>
        {CATEGORIES.map((cat) => (
          <Button
            key={cat}
            size="sm"
            variant={category === cat ? "primary" : "ghost"}
            onClick={() => handleCategoryChange(cat)}
            data-testid={`category-${cat.replace(" ", "-")}`}
          >
            {cat}
          </Button>
        ))}
      </div>

      {category === "Crypto" && (
        <CryptoFilterFields draft={draft} setDraftField={setDraftField} />
      )}
      {category === "NBA" && (
        <NbaFilterFields draft={draft} setDraftField={setDraftField} />
      )}
      {category === "Described Events" && (
        <AiEventsFilterFields draft={draft} setDraftField={setDraftField} />
      )}

      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
        <Button size="sm" onClick={onCancel}>Cancel</Button>
        <Button size="sm" variant="primary" onClick={onSave}>{saveLabel}</Button>
      </div>
    </div>
  );
}

function CryptoFilterFields({ draft, setDraftField }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 10 }}>
      <FieldLabel label="Underlying">
        <Input
          value={draft.underlying || ""}
          onChange={(e) => setDraftField("underlying", e.target.value)}
          placeholder="BTC"
          mono
          style={{ width: "100%" }}
          data-testid="crypto-underlying"
        />
      </FieldLabel>
      <FieldLabel label="Contract subtype">
        <Select
          value={draft.contract_subtype || "threshold_above"}
          onChange={(e) => setDraftField("contract_subtype", e.target.value)}
          style={{ width: "100%" }}
          data-testid="crypto-contract-subtype"
        >
          {CONTRACT_SUBTYPE_OPTIONS.map((opt) => (
            <option key={opt} value={opt}>{opt}</option>
          ))}
        </Select>
      </FieldLabel>
      <FieldLabel label="Max contracts (optional)">
        <Input
          type="number"
          min="1"
          value={draft.max_contracts == null ? "" : String(draft.max_contracts)}
          onChange={(e) =>
            setDraftField("max_contracts", e.target.value === "" ? null : Number(e.target.value))
          }
          placeholder="10"
          mono
          style={{ width: "100%" }}
        />
      </FieldLabel>
      <FieldLabel label="Min expiry days (optional)">
        <Input
          type="number"
          min="0"
          value={draft.min_expiry_days_from_backtest_start == null ? "" : String(draft.min_expiry_days_from_backtest_start)}
          onChange={(e) =>
            setDraftField(
              "min_expiry_days_from_backtest_start",
              e.target.value === "" ? 0 : Number(e.target.value)
            )
          }
          placeholder="0"
          mono
          style={{ width: "100%" }}
        />
      </FieldLabel>
      <FieldLabel label="Min duration min (optional)">
        <Input
          type="number"
          min="0"
          value={draft.min_duration_minutes == null ? "" : String(draft.min_duration_minutes)}
          onChange={(e) =>
            setDraftField("min_duration_minutes", e.target.value === "" ? null : Number(e.target.value))
          }
          placeholder="60"
          mono
          style={{ width: "100%" }}
        />
      </FieldLabel>
      <FieldLabel label="Max duration min (optional)">
        <Input
          type="number"
          min="0"
          value={draft.max_duration_minutes == null ? "" : String(draft.max_duration_minutes)}
          onChange={(e) =>
            setDraftField("max_duration_minutes", e.target.value === "" ? null : Number(e.target.value))
          }
          placeholder="10080"
          mono
          style={{ width: "100%" }}
        />
      </FieldLabel>
    </div>
  );
}

function NbaFilterFields({ draft, setDraftField }) {
  const gameTypes = Array.isArray(draft.game_types) ? draft.game_types : ["playoff"];

  function toggleGameType(gt) {
    const next = gameTypes.includes(gt)
      ? gameTypes.filter((t) => t !== gt)
      : [...gameTypes, gt];
    setDraftField("game_types", next);
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div>
        <div
          style={{
            fontFamily: "var(--mono)",
            fontSize: 9.5,
            letterSpacing: "0.18em",
            textTransform: "uppercase",
            color: "var(--ink-fade)",
            marginBottom: 6,
          }}
        >
          Game types (at least one required)
        </div>
        <div style={{ display: "flex", gap: 12 }}>
          {GAME_TYPE_OPTIONS.map((gt) => (
            <Checkbox
              key={gt}
              checked={gameTypes.includes(gt)}
              onChange={() => toggleGameType(gt)}
              label={gt}
              data-testid={`game-type-${gt}`}
            />
          ))}
        </div>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 10 }}>
        <FieldLabel label="Teams (comma-separated, optional)">
          <Input
            value={Array.isArray(draft.teams) ? draft.teams.join(", ") : (draft.teams || "")}
            onChange={(e) =>
              setDraftField(
                "teams",
                e.target.value
                  .split(",")
                  .map((t) => t.trim().toUpperCase())
                  .filter(Boolean)
              )
            }
            placeholder="LAL, BOS"
            mono
            style={{ width: "100%" }}
          />
        </FieldLabel>
        <FieldLabel label="Team match">
          <Select
            value={draft.team_match || "either"}
            onChange={(e) => setDraftField("team_match", e.target.value)}
            style={{ width: "100%" }}
          >
            {TEAM_MATCH_OPTIONS.map((opt) => (
              <option key={opt} value={opt}>{opt}</option>
            ))}
          </Select>
        </FieldLabel>
        <FieldLabel label="Min games played (optional)">
          <Input
            type="number"
            min="0"
            value={draft.min_games_played == null ? "" : String(draft.min_games_played)}
            onChange={(e) =>
              setDraftField(
                "min_games_played",
                e.target.value === "" ? null : Number(e.target.value)
              )
            }
            placeholder="e.g. 10"
            mono
            style={{ width: "100%" }}
            data-testid="nba-min-games-played"
          />
        </FieldLabel>
        <FieldLabel label="Wins team (optional)">
          <Input
            value={draft.wins_team || ""}
            onChange={(e) => setDraftField("wins_team", e.target.value.toUpperCase() || null)}
            placeholder="LAL"
            mono
            style={{ width: "100%" }}
          />
        </FieldLabel>
        <FieldLabel label="Min wins (optional)">
          <Input
            type="number"
            min="0"
            value={draft.min_wins == null ? "" : String(draft.min_wins)}
            onChange={(e) =>
              setDraftField("min_wins", e.target.value === "" ? null : Number(e.target.value))
            }
            mono
            style={{ width: "100%" }}
          />
        </FieldLabel>
        <FieldLabel label="Max wins (optional)">
          <Input
            type="number"
            min="0"
            value={draft.max_wins == null ? "" : String(draft.max_wins)}
            onChange={(e) =>
              setDraftField("max_wins", e.target.value === "" ? null : Number(e.target.value))
            }
            mono
            style={{ width: "100%" }}
          />
        </FieldLabel>
      </div>

      <div style={{ display: "flex", gap: 16 }}>
        <Checkbox
          checked={draft.require_polymarket_prices !== false}
          onChange={(e) => setDraftField("require_polymarket_prices", e.target.checked)}
          label="Require Polymarket prices"
        />
        <Checkbox
          checked={draft.require_bars !== false}
          onChange={(e) => setDraftField("require_bars", e.target.checked)}
          label="Require bars"
        />
      </div>
    </div>
  );
}

function AiEventsFilterFields({ draft, setDraftField }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <FieldLabel label="Criteria (required)">
        <textarea
          value={draft.criteria || ""}
          onChange={(e) => setDraftField("criteria", e.target.value)}
          rows={3}
          placeholder="e.g. Long-horizon political or financial events..."
          data-testid="ai-events-criteria"
          style={{
            width: "100%",
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 5,
            background: "var(--bg-2)",
            color: "var(--ink)",
            outline: "none",
            padding: "6px 10px",
            fontFamily: "var(--mono)",
            fontSize: 11,
            resize: "vertical",
          }}
        />
      </FieldLabel>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 10 }}>
        <FieldLabel label="Exclude keywords (comma-separated)">
          <Input
            value={Array.isArray(draft.exclude_keywords) ? draft.exclude_keywords.join(", ") : (draft.exclude_keywords || "")}
            onChange={(e) =>
              setDraftField(
                "exclude_keywords",
                e.target.value.split(",").map((t) => t.trim()).filter(Boolean)
              )
            }
            placeholder="politics, sports"
            mono
            style={{ width: "100%" }}
          />
        </FieldLabel>
        <FieldLabel label="Min match score (0-1)">
          <Input
            type="number"
            min="0"
            max="1"
            step="0.05"
            value={draft.min_ai_score == null ? "0.7" : String(draft.min_ai_score)}
            onChange={(e) =>
              setDraftField("min_ai_score", e.target.value === "" ? 0.7 : Number(e.target.value))
            }
            mono
            style={{ width: "100%" }}
          />
        </FieldLabel>
        <FieldLabel label="Max contracts (optional)">
          <Input
            type="number"
            min="1"
            value={draft.max_contracts == null ? "" : String(draft.max_contracts)}
            onChange={(e) =>
              setDraftField("max_contracts", e.target.value === "" ? null : Number(e.target.value))
            }
            mono
            style={{ width: "100%" }}
          />
        </FieldLabel>
      </div>
    </div>
  );
}

function FieldLabel({ label, style, children }) {
  return (
    <label style={{ display: "flex", flexDirection: "column", gap: 4, ...style }}>
      <span
        style={{
          fontFamily: "var(--mono)",
          fontSize: 9.5,
          letterSpacing: "0.18em",
          textTransform: "uppercase",
          color: "var(--ink-fade)",
        }}
      >
        {label}
      </span>
      {children}
    </label>
  );
}
