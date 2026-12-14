import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button, Card, Kicker } from "./atoms";
import { AlphaPicker, InstrumentPicker } from "./sections/ml";
import {
  canonStatus,
  formatNum,
  getValIc,
} from "./mlTrainingHelpers";
import { fetchMLTrainingReadiness } from "../api";

// E2E-tested model backends the launch API accepts. Mirrors
// E2E_TESTED_MODEL_BACKENDS in flow_framework/v3/ml/models/model_backend.py —
// the server rejects anything else with a 400. Duplicated here because the
// frontend cannot import the Python enum; the server stays the source of truth.
const MODEL_BACKENDS = [
  { value: "lightgbm", label: "LightGBM" },
  { value: "xgboost", label: "XGBoost" },
  { value: "tra", label: "TRA" },
  { value: "double_ensemble", label: "DoubleEnsemble" },
];

// MLTrainingForm — drawer with 6 bands for configuring a new (or forked)
// ML training run. Extracted from MLTrainingView.jsx (formerly NewMLRunComposer).
//
// ``computeWorkerConfigured`` is intentionally fail-closed. When the parent
// passes an explicit boolean it is the authority; otherwise the form promotes
// itself to launch-ready only after the readiness endpoint confirms worker and
// worker-auth configuration.
function MLTrainingForm({
  onClose,
  mode = "new",
  source = null,
  worldviews,
  alphaPool,
  alphaPoolLoading,
  availableInstruments,
  onSubmit,
  submitting,
  launchError,
  computeWorkerConfigured,
}) {
  const isFork = mode === "fork" && source;

  const [name, setName] = useState(
    isFork ? `${source.job_id}-fork` : "ml_csm_v6",
  );
  const [worldviewId, setWorldviewId] = useState(
    source?.worldview_id || (worldviews[0]?.id ?? ""),
  );
  const [target, setTarget] = useState(source?.label_type || "fwd_ret_48h");
  const [arch, setArch] = useState(source?.arch || "lgbm");
  // No silent default: the caller must consciously pick a model backend. Blank
  // until chosen (fork inherits the source's explicit prior choice, if any).
  const [modelBackend, setModelBackend] = useState(source?.model_backend || "");
  const [selectedAlphas, setSelectedAlphas] = useState(() => {
    const ids = Array.isArray(source?.alpha_signal_ids)
      ? source.alpha_signal_ids
      : [];
    return new Set(ids);
  });
  const [showHyper, setShowHyper] = useState(false);
  const [splits, setSplits] = useState(
    isFork && source
      ? {
          // train_start/train_end come from the job API dict; val/oos splits are
          // computed by the worker and not stored in the job record — they default
          // to empty so the user can fill them in after forking.
          trainStart: source.train_start || "",
          trainEnd: source.train_end || "",
          valStart: source.val_start || "",
          valEnd: source.val_end || "",
          oosStart: source.oos_start || "",
          oosEnd: source.oos_end || "",
        }
      : {
          trainStart: "",
          trainEnd: "",
          valStart: "",
          valEnd: "",
          oosStart: "",
          oosEnd: "",
        },
  );
  const [readinessInstruments, setReadinessInstruments] = useState([]);
  const [readinessLaunchReady, setReadinessLaunchReady] = useState(false);
  // Track whether the user has manually edited dates so we don't overwrite
  // their changes when the worldview selection changes.
  const datesManuallyEdited = useRef(false);
  // Track whether the user has explicitly narrowed the instrument selection
  // (a toggle/select-all/deselect-all interaction in this session, or a fork
  // that inherited an explicit universe from its source job). When they have
  // not, `handleSubmit` omits `universe` from the launch payload entirely
  // rather than submitting whatever default selection happens to be
  // displayed — the server falls back to the worldview's full declared
  // universe when `universe` is falsy, which is the only submission that
  // cannot 400 regardless of which readiness disposition a declared symbol
  // lands in (RV-ml-readiness-equity-fix-e327, ADR-133).
  const instrumentsManuallyEdited = useRef(
    isFork && Array.isArray(source?.universe) && source.universe.length > 0,
  );
  const [hyper, setHyper] = useState({
    num_leaves: 127,
    learning_rate: 0.05,
    num_iterations: 500,
    early_stop_rounds: 50,
    l2_reg: 0.1,
    seed: 42,
  });

  const instrList = useMemo(() => {
    const sourceList = readinessInstruments.length > 0
      ? readinessInstruments
      : availableInstruments;
    return Array.isArray(sourceList) ? sourceList : [];
  }, [availableInstruments, readinessInstruments]);
  const [selectedInstruments, setSelectedInstruments] = useState(() =>
    new Set(
      isFork && Array.isArray(source?.universe) && source.universe.length > 0
        ? source.universe
        : instrList.map((i) => i.id),
    ),
  );

  useEffect(() => {
    if (!Array.isArray(availableInstruments) || availableInstruments.length === 0) return;
    setReadinessInstruments((prev) => (prev.length > 0 ? prev : availableInstruments));
  }, [availableInstruments]);

  useEffect(() => {
    if (isFork) return;
    if (instrList.length === 0) return;
    setSelectedInstruments((prev) => {
      const ids = instrList.map((i) => i.id).filter(Boolean);
      if (prev.size === 0) return new Set(ids);
      const visible = new Set(ids);
      const next = new Set([...prev].filter((id) => visible.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [instrList, isFork]);

  // When the alpha pool finishes loading, default to selecting all if the
  // user has not explicitly picked any (i.e. not a fork from a saved set).
  useEffect(() => {
    if (isFork) return;
    if (!Array.isArray(alphaPool) || alphaPool.length === 0) return;
    setSelectedAlphas((prev) => {
      if (prev.size > 0) return prev;
      return new Set(alphaPool.map((a) => a.id || a.slug || a.name));
    });
  }, [alphaPool, isFork]);

  // Worldviews are fetched asynchronously by the parent (~27s on first paint
  // with a cold cache). The initial ``useState(... worldviews[0]?.id ?? "")``
  // call therefore captures an empty list and locks ``worldviewId`` to ""
  // forever — triggering the "Worldview required" blocker even after the
  // worldview list arrives. This effect backfills the default once the list
  // becomes non-empty, but only when the user has not picked a worldview yet
  // (worldviewId === "") so a deliberate selection is never overwritten.
  //
  // Fork mode is handled at mount via ``source?.worldview_id`` in the
  // initial state, so we do not need to re-apply it here — the effect only
  // runs when ``worldviewId`` is empty, which never happens in fork mode
  // unless the fork source itself lacked a worldview_id.
  useEffect(() => {
    if (worldviewId) return;
    if (!Array.isArray(worldviews) || worldviews.length === 0) return;
    const firstId = worldviews[0]?.id;
    if (firstId) setWorldviewId(firstId);
  }, [worldviews, worldviewId]);

  // When worldviewId changes (and is non-empty), fetch readiness for that
  // worldview and pre-populate non-launch metadata. Training dates themselves
  // are resolved by the server from the worldview at launch time.
  // Skip in fork mode — the fork source already has explicit dates.
  useEffect(() => {
    if (isFork) return;
    if (!worldviewId) return;

    // A manual-edit flag earned on a previous worldview's instrument set
    // must not survive a worldview switch — otherwise a narrower selection
    // from worldview A gets submitted as worldview B's `universe`, which
    // almost always 400s against B's declared universe.
    instrumentsManuallyEdited.current = false;
    let cancelled = false;
    setReadinessLaunchReady(false);
    fetchMLTrainingReadiness(worldviewId)
      .then((data) => {
        if (cancelled) return;
        const s = data?.suggested;
        const fetchedInstruments = Array.isArray(data?.instruments)
          ? data.instruments
          : [];
        if (fetchedInstruments.length > 0) {
          setReadinessInstruments(fetchedInstruments);
        }
        setReadinessLaunchReady(
          data?.compute_worker_configured === true &&
            data?.worker_auth_configured === true,
        );
        // Seed the default selection from the FULL readiness instrument list
        // (all `covered` instruments), not `suggested.universe` (capped at
        // 10, server.py's compute_candidates[:10]). The production caller
        // always renders with availableInstruments=[], so this effect is the
        // only seeding path that ever runs — seeding from the truncated
        // suggested slice made the picker display "10 of N selected" while
        // `instrumentsManuallyEdited` stayed false, so handleSubmit omitted
        // `universe` and silently trained on the full N-instrument declared
        // universe: a display/submission mismatch (RV-ml-readiness-equity-
        // fix-e327 review). Seeding from the full list keeps what's
        // displayed and what gets submitted (or omitted-and-defaulted)
        // consistent.
        if (fetchedInstruments.length > 0) {
          setSelectedInstruments((prev) => {
            if (prev.size > 0) return prev;
            return new Set(fetchedInstruments.map((i) => i.id).filter(Boolean));
          });
        }
        if (!s) return;
        if (datesManuallyEdited.current) return;
        setSplits((prev) => ({
          ...prev,
          trainStart: s.worldview_train_start || prev.trainStart,
          trainEnd: s.worldview_train_end || prev.trainEnd,
          valStart: s.validation_start || prev.valStart,
          valEnd: s.validation_end || prev.valEnd,
          oosStart: s.oos_start || prev.oosStart,
          oosEnd: s.oos_end || prev.oosEnd,
        }));
      })
      .catch(() => {
        // Readiness fetch failed — leave dates as-is; user can set manually.
        setReadinessLaunchReady(false);
      });
    return () => {
      cancelled = true;
    };
  }, [worldviewId, isFork]);

  // ESC closes
  useEffect(() => {
    function onKey(e) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  function toggleAlpha(id) {
    setSelectedAlphas((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  }

  function selectAlphas(ids) {
    setSelectedAlphas((prev) => {
      const next = new Set(prev);
      ids.forEach((id) => {
        if (id) next.add(id);
      });
      return next;
    });
  }

  function deselectAlphas(ids) {
    setSelectedAlphas((prev) => {
      const next = new Set(prev);
      ids.forEach((id) => next.delete(id));
      return next;
    });
  }

  function toggleInstrument(id) {
    instrumentsManuallyEdited.current = true;
    setSelectedInstruments((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function toggleVisibleInstruments(ids) {
    instrumentsManuallyEdited.current = true;
    setSelectedInstruments((prev) => {
      const allSelected = ids.length > 0 && ids.every((id) => prev.has(id));
      if (allSelected) {
        const next = new Set(prev);
        ids.forEach((id) => next.delete(id));
        return next;
      }
      return new Set([...prev, ...ids]);
    });
  }

  const visibleInstruments = useMemo(
    () =>
      instrList
        .map((instr) => ({
          ...instr,
          symbol: instr.id,
          label: instr.id,
        }))
        .filter((instr) => instr.symbol),
    [instrList],
  );
  const visibleInstrumentIds = useMemo(
    () => visibleInstruments.map((instr) => instr.id).filter(Boolean),
    [visibleInstruments],
  );
  const selectedVisibleInstruments = useMemo(
    () => new Set(visibleInstrumentIds.filter((id) => selectedInstruments.has(id))),
    [selectedInstruments, visibleInstrumentIds],
  );

  const blockers = [];
  if (!name.trim()) blockers.push("Run name required");
  if (selectedAlphas.size === 0) blockers.push("Pick at least one alpha feature");
  if (!worldviewId) blockers.push("Worldview required");
  if (!modelBackend) blockers.push("Model backend required");
  if (instrList.length > 0 && selectedVisibleInstruments.size === 0) blockers.push("Select at least one instrument");
  if (splits.trainStart && splits.trainEnd && splits.trainStart >= splits.trainEnd) {
    blockers.push("Train start must precede train end");
  }
  if (splits.valStart && splits.valEnd && splits.valStart >= splits.valEnd) {
    blockers.push("Val start must precede val end");
  }
  // Compute-worker preflight gate (spec AC 4). Unknown readiness blocks launch;
  // the handleSubmit early-return below treats this like any other blocker, so
  // a gated Launch never fires onSubmit (no "Failed to launch" toast).
  const workerLaunchReady =
    computeWorkerConfigured === true ||
    (computeWorkerConfigured === undefined && readinessLaunchReady === true);
  if (!workerLaunchReady) {
    blockers.push(
      "Compute worker not configured — contact admin to set COMPUTE_WORKER_URL.",
    );
  }

  const handleSubmit = useCallback(() => {
    if (blockers.length > 0 || submitting) return;
    const payload = {
      name,
      label_type: target,
      label_params: {},
      alpha_signal_ids: Array.from(selectedAlphas),
      feature_source: "alpha_pool",
      model_backend: modelBackend,
      arch,
      arch_params: hyper,
      arch_auto: false,
      lookback_bars: 60,
      worldview_id: worldviewId,
    };
    // Omit `universe` entirely unless the user explicitly narrowed the
    // instrument selection: the server falls back to the worldview's full
    // declared universe when `universe` is falsy, which is the only
    // submission that cannot 400 regardless of which readiness disposition a
    // declared symbol lands in (RV-ml-readiness-equity-fix-e327, ADR-133). A
    // narrower slice — the top-10 `suggested.universe` or a `covered`-only
    // subset — matches neither of `launch_ml_train`'s two accepted spellings
    // once any declared symbol lands outside `covered`.
    if (instrumentsManuallyEdited.current) {
      payload.universe = Array.from(selectedVisibleInstruments);
    }
    onSubmit(payload);
  }, [
    blockers.length,
    submitting,
    name,
    target,
    arch,
    modelBackend,
    hyper,
    splits,
    selectedAlphas,
    selectedVisibleInstruments,
    worldviewId,
    onSubmit,
  ]);

  const archCards = [
    { id: "lgbm", label: "LightGBM", desc: "fast, tabular" },
    { id: "xgb", label: "XGBoost", desc: "robust, tabular" },
    { id: "linear", label: "Linear", desc: "baseline" },
    { id: "ensem", label: "Ensemble", desc: "all of above" },
  ];

  const targetOptions = [
    {
      id: "fwd_ret_24h",
      label: "fwd return · 24h",
      desc: "24h forward return · predicts next-day price direction (good for high-frequency rebalancing)",
    },
    {
      id: "fwd_ret_48h",
      label: "fwd return · 48h",
      desc: "48h forward return · 2-day horizon · default balance of signal decay and holding cost",
    },
    {
      id: "fwd_ret_168h",
      label: "fwd return · 168h",
      desc: "168h forward return · 7-day horizon · lower turnover, captures medium-term momentum",
    },
    { id: "sign", label: "sign (classification)" },
  ];

  const visibleAlphas = useMemo(
    () =>
      (Array.isArray(alphaPool) ? alphaPool : [])
        .map((a) => {
          const id = a.id || a.slug || a.name;
          if (!id) return null;
          return {
            ...a,
            id,
            name: a.name || a.slug || id,
            family: a.family || a.strategy || "",
            oos_sharpe: a.oos_sharpe ?? a.ir,
          };
        })
        .filter(Boolean),
    [alphaPool],
  );
  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside
        className="drawer"
        role="dialog"
        aria-label="New training run"
        data-testid="ml-composer-drawer"
        style={{ width: "min(980px, 92vw)" }}
      >
        <header className="drawer-header">
          <div className="grow">
            <Kicker>
              {isFork ? "Fork · ML Training Run" : "New · ML Training Run"}
            </Kicker>
            <h2 style={{ fontSize: 20, fontWeight: 600, marginTop: 6 }}>
              {isFork ? "Fork & re-configure" : "Configure a new training run"}
            </h2>
            <div className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>
              {isFork
                ? "All settings copied from the source. Change what you need; everything else inherits."
                : "Pick a worldview, target and alpha features. The run is queued and starts when a worker is free."}
            </div>
            {isFork && (
              <div
                className="row gap-8"
                style={{
                  marginTop: 10,
                  padding: "8px 12px",
                  background: "var(--accent-soft)",
                  borderRadius: "var(--r-sm)",
                  border: "1px solid color-mix(in srgb, var(--accent) 30%, transparent)",
                }}
              >
                <span
                  className="mono"
                  style={{ fontSize: 11, color: "var(--accent)", fontWeight: 600 }}
                >
                  ⑂ FORKED FROM
                </span>
                <span className="mono" style={{ fontSize: 12 }}>
                  {source.job_id}
                </span>
                <span className="muted mono" style={{ fontSize: 11 }}>
                  · {canonStatus(source.status)} · IC{" "}
                  {formatNum(getValIc(source), 3)}
                </span>
                <span
                  className="muted mono"
                  style={{ fontSize: 11, marginLeft: "auto" }}
                >
                  config copied — edit to diverge
                </span>
              </div>
            )}
          </div>
          <button
            type="button"
            className="drawer-close"
            onClick={onClose}
            aria-label="Close"
          >
            ✕
          </button>
        </header>
        <div className="drawer-body">
          {/* 1 · Identity */}
          <div className="band">
            <div className="band-head">
              <Kicker>1 · Identity</Kicker>
            </div>
            <div className="band-body">
              <div className="form-grid">
                <div className="form-label">Name</div>
                <input
                  className="input"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  style={{ width: "100%" }}
                />
                <div className="form-label">Worldview</div>
                <select
                  className="select"
                  value={worldviewId}
                  onChange={(e) => setWorldviewId(e.target.value)}
                >
                  {worldviews.length === 0 && <option value="">—</option>}
                  {worldviews.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.id}
                      {w.name ? ` · ${w.name}` : ""}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </div>

          {/* 2 · Target */}
          <div className="band">
            <div className="band-head">
              <Kicker>2 · Target</Kicker>
            </div>
            <div className="band-body">
              <div className="row gap-8" style={{ flexWrap: "wrap" }}>
                {targetOptions.map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    className={`btn ${target === t.id ? "btn-primary" : ""}`}
                    onClick={() => setTarget(t.id)}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
              <div className="muted mt-12" style={{ fontSize: 12 }}>
                {targetOptions.find((t) => t.id === target)?.desc}
              </div>
            </div>
          </div>

          {/* 3 · Architecture */}
          <div className="band">
            <div className="band-head">
              <Kicker>3 · Model Architecture</Kicker>
            </div>
            <div className="band-body">
              {/*
                Two controls live in this band, and only ONE governs training:
                - `modelBackend` (this select) → sent as `model_backend`, the
                  field the server actually consumes to pick the model. Required.
                - `arch` (the cards below) → sent as `arch`, a legacy
                  display/metadata field the server stores but does not use for
                  model selection. Kept for backward-compat with existing job
                  records; do not confuse it with the real backend choice.
              */}
              <div className="form-grid" style={{ marginBottom: 12 }}>
                <div className="form-label">Model backend</div>
                <select
                  className="select"
                  data-testid="model-backend-select"
                  value={modelBackend}
                  onChange={(e) => setModelBackend(e.target.value)}
                >
                  <option value="">— select a model —</option>
                  {MODEL_BACKENDS.map((b) => (
                    <option key={b.value} value={b.value}>
                      {b.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="muted" style={{ fontSize: 12, marginBottom: 12 }}>
                Required — the model architecture that gets trained. No default;
                choose one explicitly.
              </div>
              <div className="row gap-8">
                {archCards.map((a) => (
                  <button
                    key={a.id}
                    type="button"
                    className="wv-card"
                    onClick={() => setArch(a.id)}
                    style={{
                      flex: 1,
                      textAlign: "left",
                      padding: 14,
                      cursor: "pointer",
                      borderColor:
                        arch === a.id ? "var(--accent)" : "var(--line)",
                      background:
                        arch === a.id ? "var(--accent-soft)" : "var(--bg-1)",
                    }}
                  >
                    <div
                      className="mono"
                      style={{
                        fontSize: 13,
                        fontWeight: 600,
                        color: arch === a.id ? "var(--accent)" : "var(--ink)",
                      }}
                    >
                      {a.label}
                    </div>
                    <div
                      className="muted"
                      style={{ fontSize: 11, marginTop: 2 }}
                    >
                      {a.desc}
                    </div>
                  </button>
                ))}
              </div>
            </div>
          </div>

          {/* 4 · Alpha Features */}
          <div className="band">
            <div className="band-head">
              <Kicker>4 · Alpha Features</Kicker>
              <span
                className="muted mono"
                style={{ fontSize: 11, marginLeft: "auto" }}
              >
                {selectedAlphas.size} of {visibleAlphas.length} selected
              </span>
            </div>
            <div className="band-body" style={{ padding: 0 }}>
              {alphaPoolLoading && (
                <div
                  className="muted mono"
                  style={{ padding: 16, fontSize: 12 }}
                >
                  Loading alpha pool…
                </div>
              )}
              {!alphaPoolLoading && visibleAlphas.length === 0 && (
                <div
                  className="muted mono"
                  style={{ padding: 16, fontSize: 12 }}
                >
                  No accepted alphas in this pool — promote alphas in the Alpha
                  Pool view first.
                </div>
              )}
              {!alphaPoolLoading && visibleAlphas.length > 0 && (
                <div style={{ padding: 14 }}>
                  <AlphaPicker
                    alphas={visibleAlphas}
                    selected={selectedAlphas}
                    onToggle={toggleAlpha}
                    onSelectAll={selectAlphas}
                    onDeselectAll={deselectAlphas}
                    title="ACCEPTED ALPHAS"
                  />
                </div>
              )}
            </div>
          </div>

          {/* 5 · Universe (instrument selector) */}
          {instrList.length > 0 && (
            <div className="band">
              <div className="band-head">
                <Kicker>5 · Universe</Kicker>
                <span className="muted mono" style={{ fontSize: 11, marginLeft: "auto" }}>
                  {selectedVisibleInstruments.size} of {visibleInstrumentIds.length} selected
                </span>
                <button
                  type="button"
                  onClick={() => {
                    instrumentsManuallyEdited.current = true;
                    setSelectedInstruments(
                      selectedVisibleInstruments.size === visibleInstrumentIds.length
                        ? new Set()
                        : new Set(visibleInstrumentIds),
                    );
                  }}
                  style={{
                    background: "none", border: "none", cursor: "pointer",
                    fontFamily: "var(--mono)", fontSize: 10, color: "var(--ink-fade)",
                    marginLeft: 8,
                  }}
                >
                  {selectedVisibleInstruments.size === visibleInstrumentIds.length ? "deselect all" : "select all"}
                </button>
              </div>
              <div className="band-body" style={{ padding: 14 }}>
                <InstrumentPicker
                  instruments={visibleInstruments}
                  selected={selectedVisibleInstruments}
                  onToggle={toggleInstrument}
                  onSelectAll={toggleVisibleInstruments}
                  title="WORLDVIEW UNIVERSE"
                  maxHeight={260}
                />
              </div>
            </div>
          )}

          {/* 6 · Splits */}
          <div className="band">
            <div className="band-head">
              <Kicker>6 · Splits</Kicker>
            </div>
            <div className="band-body">
              <div className="grid-3">
                <div>
                  <div className="form-label">Train</div>
                  <div className="row gap-8 mt-8">
                    <input
                      className="input"
                      data-testid="train-start-input"
                      value={splits.trainStart}
                      onChange={(e) => {
                        datesManuallyEdited.current = true;
                        setSplits((p) => ({ ...p, trainStart: e.target.value }));
                      }}
                    />
                    <span className="muted">→</span>
                    <input
                      className="input"
                      data-testid="train-end-input"
                      value={splits.trainEnd}
                      onChange={(e) => {
                        datesManuallyEdited.current = true;
                        setSplits((p) => ({ ...p, trainEnd: e.target.value }));
                      }}
                    />
                  </div>
                </div>
                <div>
                  <div className="form-label">Validation</div>
                  <div className="row gap-8 mt-8">
                    <input
                      className="input"
                      data-testid="validation-start-input"
                      value={splits.valStart}
                      onChange={(e) => {
                        datesManuallyEdited.current = true;
                        setSplits((p) => ({ ...p, valStart: e.target.value }));
                      }}
                    />
                    <span className="muted">→</span>
                    <input
                      className="input"
                      data-testid="validation-end-input"
                      value={splits.valEnd}
                      onChange={(e) => {
                        datesManuallyEdited.current = true;
                        setSplits((p) => ({ ...p, valEnd: e.target.value }));
                      }}
                    />
                  </div>
                </div>
                <div>
                  <div className="form-label">Out-of-sample</div>
                  <div className="row gap-8 mt-8">
                    <input
                      className="input"
                      data-testid="oos-start-input"
                      value={splits.oosStart}
                      onChange={(e) => {
                        datesManuallyEdited.current = true;
                        setSplits((p) => ({ ...p, oosStart: e.target.value }));
                      }}
                    />
                    <span className="muted">→</span>
                    <input
                      className="input"
                      data-testid="oos-end-input"
                      value={splits.oosEnd}
                      onChange={(e) => {
                        datesManuallyEdited.current = true;
                        setSplits((p) => ({ ...p, oosEnd: e.target.value }));
                      }}
                    />
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* 7 · Hyperparams (collapsible) */}
          <div className="band">
            <div
              className="band-head"
              style={{ cursor: "pointer" }}
              onClick={() => setShowHyper((s) => !s)}
            >
              <Kicker>7 · Hyperparameters</Kicker>
              <span
                className="muted mono"
                style={{ fontSize: 11, marginLeft: "auto" }}
              >
                {showHyper ? "−" : "+"} defaults from arch
              </span>
            </div>
            {showHyper && (
              <div className="band-body">
                <div className="form-grid">
                  {Object.entries(hyper).map(([k, v]) => (
                    <React.Fragment key={k}>
                      <div className="form-label">{k.replace(/_/g, " ")}</div>
                      <input
                        className="input"
                        value={v}
                        onChange={(e) =>
                          setHyper((p) => ({ ...p, [k]: e.target.value }))
                        }
                      />
                    </React.Fragment>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Validation strip */}
          {blockers.length > 0 ? (
            <Card
              style={{ borderLeft: "3px solid var(--down)", marginBottom: 14 }}
            >
              <div className="row gap-8" style={{ color: "var(--down)" }}>
                <span className="mono" style={{ fontWeight: 600 }}>
                  {blockers.length} blocker{blockers.length > 1 ? "s" : ""}
                </span>
                <span className="muted">·</span>
                <span>{blockers.join(" · ")}</span>
              </div>
            </Card>
          ) : (
            <Card
              style={{ borderLeft: "3px solid var(--up)", marginBottom: 14 }}
            >
              <div className="row gap-8" style={{ color: "var(--up)" }}>
                <span className="mono" style={{ fontWeight: 600 }}>
                  Ready
                </span>
                <span className="muted">·</span>
                <span>
                  {selectedAlphas.size} alpha features · {modelBackend} ·
                  target {target}
                </span>
              </div>
            </Card>
          )}

          {launchError && (
            <Card
              style={{ borderLeft: "3px solid var(--down)", marginBottom: 14 }}
            >
              <div className="mono" style={{ color: "var(--down)", fontSize: 12 }}>
                {launchError}
              </div>
            </Card>
          )}

          <div className="row gap-8" style={{ justifyContent: "flex-end" }}>
            <Button variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button
              variant="primary"
              disabled={blockers.length > 0 || submitting}
              aria-disabled={blockers.length > 0 || submitting ? "true" : "false"}
              onClick={handleSubmit}
            >
              {submitting
                ? "Queuing…"
                : isFork
                  ? "Queue forked run"
                  : "Queue training run"}
            </Button>
          </div>
        </div>
      </aside>
    </>
  );
}


export default MLTrainingForm;
