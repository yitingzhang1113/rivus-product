import React, { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { fetchWorldviews } from "./api";
import { URL_PARAM } from "./viewUrlParams";

/**
 * WorldviewChip — global primitive used in every page header to display the
 * active "worldview" (universe + horizon + benchmark comparability bundle).
 *
 * Clicking the chip opens a lazy-loaded popover with worldview details.
 * A `mismatch` prop applies red styling when the context worldview differs
 * from the active page worldview (e.g., mixing 1d crypto with 1h stocks).
 *
 * @param {{
 *   worldview_id?: string,
 *   name?: string,
 *   mismatch?: boolean,
 *   noExpand?: boolean,
 * }} props
 */

// Per-id cache for individual worldview detail payloads.
// The list cache is managed by api.js#fetchWorldviews (shared, authed).
const worldviewCache = new Map();

// Empty defaults: the popover renders an explicit empty-state when the
// backend has not provided values for a given field. No synthetic numbers
// or hardcoded universes leak into the UI.
const EMPTY_DETAILS = {
  universe: null,
  horizon: null,
  bar_freq: null,
  ic_definition: null,
  eval_window: null,
  benchmark: null,
  costs: null,
  is_period: null,
  oos_period: null,
};

const DEFAULT_SUBTITLE =
  "Universe + horizon + benchmark bundle. All metrics below are computed under these rules.";

const EMPTY_FOOTER = {
  campaigns: null,
  models: null,
  strategies: null,
};

// Maps worldview horizon to a ~1-year equivalent bar count for the eval_window
// popover row. Unknown horizons fall back to "252 bars".
const EVAL_WINDOW_MAP = {
  "1d": "252 bars (1y)",
  "4h": "504 bars",
  "1h": "720 bars",
};

// Format a single worldview record (as returned by /api/worldviews) into the
// shape the popover expects. We surface real fields (universe, horizon,
// benchmark, fees) and derive bar_freq / ic_definition / eval_window from the
// horizon so the popover does not show "—" for those rows when a horizon is
// configured.
function payloadFromWorldview(wv) {
  if (!wv || typeof wv !== "object") return null;
  const universeArr = Array.isArray(wv.universe) ? wv.universe : [];
  const universeText = universeArr.length
    ? `${universeArr.length} instrument${universeArr.length === 1 ? "" : "s"}`
    : null;
  const taker = wv.fee_taker_bps;
  const maker = wv.fee_maker_bps;
  const costs =
    Number.isFinite(taker) && Number.isFinite(maker)
      ? `${taker} bps taker · ${maker} bps maker`
      : null;
  const horizon = wv.horizon ?? null;
  const eval_window = horizon ? (EVAL_WINDOW_MAP[horizon] ?? "252 bars") : null;
  const isPeriod = Array.isArray(wv.is_period) && wv.is_period.length === 2
    ? `${wv.is_period[0]} → ${wv.is_period[1]}`
    : null;
  const oosPeriod = Array.isArray(wv.oos_period) && wv.oos_period.length === 2
    ? `${wv.oos_period[0]} → ${wv.oos_period[1]}`
    : null;
  return {
    id: wv.id ?? null,
    name: wv.name ?? null,
    universe: universeText,
    horizon,
    bar_freq: horizon,
    ic_definition: horizon ? `Rank IC, ${horizon} fwd return` : null,
    eval_window,
    benchmark: wv.benchmark ?? null,
    costs,
    is_period: isPeriod,
    oos_period: oosPeriod,
    // Footer counts come from a separate aggregate endpoint; until that
    // endpoint exists the popover renders an explicit empty-state.
    campaigns: null,
    models: null,
    strategies: null,
  };
}

async function fetchWorldview(worldviewId) {
  if (!worldviewId) return null;
  if (worldviewCache.has(worldviewId)) return worldviewCache.get(worldviewId);
  // Use the shared authed fetchWorldviews() so user-owned worldviews are visible.
  const list = await fetchWorldviews();
  // Seed per-id cache from the full list so subsequent lookups are free.
  for (const wv of list) {
    if (wv && wv.id) worldviewCache.set(wv.id, payloadFromWorldview(wv));
  }
  const match = findWorldviewByIdOrName(list, worldviewId);
  const payload = match ? payloadFromWorldview(match) : null;
  if (payload) worldviewCache.set(worldviewId, payload);
  return payload;
}

function detailsFromPayload(payload) {
  if (!payload) return EMPTY_DETAILS;
  return {
    universe: payload.universe ?? null,
    horizon: payload.horizon ?? null,
    bar_freq: payload.bar_freq ?? null,
    ic_definition: payload.ic_definition ?? null,
    eval_window: payload.eval_window ?? null,
    benchmark: payload.benchmark ?? null,
    costs: payload.costs ?? null,
    is_period: payload.is_period ?? null,
    oos_period: payload.oos_period ?? null,
  };
}

function footerFromPayload(payload) {
  if (!payload) return EMPTY_FOOTER;
  return {
    campaigns: payload.campaigns ?? null,
    models: payload.models ?? null,
    strategies: payload.strategies ?? null,
  };
}

/**
 * Find a worldview entry in `list` by its `id` or `name`.
 * Returns the first match or undefined.
 *
 * @param {Array<{id?: string, name?: string}>} list
 * @param {string} key  — a worldview id or name
 */
function findWorldviewByIdOrName(list, key) {
  return list.find((wv) => wv.id === key || wv.name === key);
}

function worldviewOption(wv) {
  if (typeof wv === "string") return { id: wv, label: wv };
  if (!wv || typeof wv !== "object") return null;
  const id = wv.id || wv.name;
  if (!id) return null;
  return { id, label: wv.name || wv.id };
}

function WorldviewChip({
  worldview_id,
  name,
  mismatch = false,
  noExpand = false,
  compact = false,
  onChange,
  worldviews,
}) {
  const [open, setOpen] = useState(false);
  // The active worldview lives in the router's query string as worldview_id.
  // useSearchParams keeps it on the same side of the `#` as every other route
  // param; raw window.history writes would land it before the `#` and split
  // the URL across two query strings.
  const [searchParams, setSearchParams] = useSearchParams();
  // Always-fresh pointer to the current worldview_id param. The URL-precedence
  // guards below run inside effects whose deps deliberately exclude
  // `searchParams` (to avoid feedback loops), so reading the closure-captured
  // `searchParams` directly would see a stale snapshot.
  const searchParamsRef = useRef(searchParams);
  searchParamsRef.current = searchParams;
  const [activeWorldviewId, setActiveWorldviewId] = useState(
    () => searchParams.get(URL_PARAM.WORLDVIEW_ID) || worldview_id || null
  );
  // The active display label; seeded from props/cache and resolved from the id.
  const [activeName, setActiveName] = useState(() => {
    if (name) return name;
    const initialId = searchParams.get(URL_PARAM.WORLDVIEW_ID) || worldview_id;
    // Seed synchronously from per-id cache so there's no one-frame "—" flash.
    if (initialId && worldviewCache.has(initialId)) {
      const cached = worldviewCache.get(initialId);
      if (cached) return cached.name || cached.id;
    }
    if (initialId) return initialId;
    return null;
  });
  // Tracks the worldview_id WE last pushed into the URL (see the write-TO-url
  // effect below). The sync-FROM-url effect uses this to tell a genuine
  // external change (browser back/forward, a deep link, another chip
  // instance) apart from the URL simply catching up to a pick we just made
  // ourselves — react-router's setSearchParams isn't synchronous with local
  // useState, so on the very next render `searchParams` can still reflect
  // the pre-pick value. Without this guard that stale read looked like an
  // external revert and stomped the just-picked activeWorldviewId back to
  // the old one before the URL ever caught up, making every worldview-chip
  // switch look like a no-op.
  const lastWrittenIdRef = useRef(activeWorldviewId);
  useEffect(() => {
    const fromUrl = searchParams.get(URL_PARAM.WORLDVIEW_ID);
    if (fromUrl) {
      if (fromUrl !== lastWrittenIdRef.current) {
        lastWrittenIdRef.current = fromUrl;
        setActiveWorldviewId(fromUrl);
      }
      return;
    }
    if (worldview_id && worldview_id !== activeWorldviewId) {
      setActiveWorldviewId(worldview_id);
    }
    // activeWorldviewId deliberately omitted: this effect exists to pick up
    // a genuine external URL change, not to re-affirm the URL against our
    // own in-flight pick (see lastWrittenIdRef comment above).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams, worldview_id]);
  // Keep the canonical worldview_id query param in sync whenever the active
  // worldview changes (e.g. a user pick in WorldviewSwitcher below).
  // Merge into existing params (never clobber a sibling view's params) and
  // replace history so worldview switches don't pile up back-stack entries.
  // The identity guard (`return prev` when already correct) makes the common
  // mount case — where active id was seeded *from* the URL — a true no-op so
  // we never trigger a spurious router update or a StrictMode write loop.
  useEffect(() => {
    lastWrittenIdRef.current = activeWorldviewId;
    setSearchParams(
      (prev) => {
        if (prev.get(URL_PARAM.WORLDVIEW_ID) === (activeWorldviewId || null)) return prev;
        const next = new URLSearchParams(prev);
        if (activeWorldviewId) next.set(URL_PARAM.WORLDVIEW_ID, activeWorldviewId);
        else next.delete(URL_PARAM.WORLDVIEW_ID);
        return next;
      },
      { replace: true },
    );
  }, [activeWorldviewId, setSearchParams]);
  // If parent re-renders with a different `name` prop and no URL override is
  // present, follow the parent's value.
  useEffect(() => {
    const fromUrl = searchParamsRef.current.get(URL_PARAM.WORLDVIEW_ID);
    if (!fromUrl && name && name !== activeName) {
      setActiveName(name);
    }
    // One-way prop sync — depending on activeName would create a feedback loop.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name]);
  // Worldview list: prefer the explicit `worldviews` prop, otherwise fetch
  // the canonical list from /api/worldviews. No hardcoded fallback.
  const [fetchedList, setFetchedList] = useState(null);
  const [listError, setListError] = useState(null);
  useEffect(() => {
    if (Array.isArray(worldviews) && worldviews.length > 0) return undefined;
    if (fetchedList) return undefined;
    let cancelled = false;
    fetchWorldviews()
      .then((list) => {
        if (cancelled) return;
        // Seed per-id cache so the next render's useState initializer resolves
        // synchronously (no "—" flash when this component remounts with a warm cache).
        // Unconditional overwrite so a fresh list fetch after cache invalidation
        // (e.g., createWorldview) replaces stale per-id payloads.
        for (const wv of list) {
          if (wv && wv.id) worldviewCache.set(wv.id, payloadFromWorldview(wv));
        }
        setFetchedList(list);
        // Default to the first worldview when no explicit name/id given.
        // The "active" flag has been removed from the schema (ADR-015).
        if (!activeName && !activeWorldviewId && !worldview_id) {
          const active = list[0];
          if (active) {
            setActiveWorldviewId(active.id || active.name || null);
            setActiveName(active.name || active.id);
          }
        }
      })
      .catch((err) => {
        if (!cancelled) setListError(err);
      });
    return () => {
      cancelled = true;
    };
    // We only want this effect to run when the list source changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [worldviews, fetchedList]);
  // Resolve activeWorldviewId → activeName so callers that pass an id (not a
  // name) still see the correct label without needing a redundant name= prop.
  useEffect(() => {
    const sourceId = activeWorldviewId || worldview_id;
    if (!sourceId) return;
    const wvList = Array.isArray(fetchedList) ? fetchedList : [];
    // Only resolve once the list is actually loaded; skip early to avoid
    // clearing a correctly-resolved name while the fetch is in-flight.
    if (wvList.length === 0) return;
    const found = findWorldviewByIdOrName(wvList, sourceId);
    // Fall back to the raw id so the chip never shows a stale name from a
    // previous worldview_id when the new one isn't in the list yet.
    setActiveName(found ? found.name || found.id : sourceId);
  }, [activeWorldviewId, worldview_id, fetchedList]);
  const list = useMemo(() => {
    if (Array.isArray(worldviews) && worldviews.length > 0) {
      return worldviews.map(worldviewOption).filter(Boolean);
    }
    if (Array.isArray(fetchedList)) {
      return fetchedList.map(worldviewOption).filter(Boolean);
    }
    return [];
  }, [worldviews, fetchedList]);
  const [payload, setPayload] = useState(() =>
    worldview_id && worldviewCache.has(worldview_id)
      ? worldviewCache.get(worldview_id)
      : null
  );
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const wrapperRef = useRef(null);
  const [dropPos, setDropPos] = useState(null);

  // Compute fixed position when opening so the popover escapes overflow:hidden ancestors.
  useEffect(() => {
    if (!open || noExpand || !wrapperRef.current) return;
    const rect = wrapperRef.current.getBoundingClientRect();
    setDropPos({ top: rect.bottom + 6, left: rect.left });
  }, [open, noExpand]);

  // Close popover on outside click or Escape key.
  useEffect(() => {
    if (!open) return undefined;
    function onDocClick(e) {
      if (wrapperRef.current && !wrapperRef.current.contains(e.target)) {
        setOpen(false);
      }
    }
    function onKeyDown(e) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  // Lazy fetch on open. Prefer the active id; otherwise look up by displayed
  // name in the cached list.
  useEffect(() => {
    if (!open) return undefined;
    const lookupId = activeWorldviewId || worldview_id || activeName;
    if (!lookupId) return undefined;
    if (worldviewCache.has(lookupId)) {
      setPayload(worldviewCache.get(lookupId));
      return undefined;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchWorldview(lookupId)
      .then((data) => {
        if (!cancelled) setPayload(data);
      })
      .catch((err) => {
        if (!cancelled) setError(err);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, worldview_id, activeName]);

  const chipBorderColor = mismatch
    ? "var(--danger, #cc3333)"
    : open
    ? "var(--accent, #00c805)"
    : "var(--border, #2a2a2a)";
  const chipBackground = mismatch
    ? "color-mix(in srgb, var(--warn) 8%, transparent)"
    : open
    ? "color-mix(in srgb, var(--accent) 6%, transparent)"
    : "var(--bg)";
  const dotColor = mismatch ? "var(--danger, #cc3333)" : "var(--accent, #00c805)";

  const handleClick = () => {
    if (noExpand) return;
    setOpen((prev) => !prev);
  };

  const details = detailsFromPayload(payload);
  const footer = footerFromPayload(payload);
  const subtitle = payload?.subtitle ?? DEFAULT_SUBTITLE;
  const showPlaceholder = loading && !payload;

  return (
    <div
      ref={wrapperRef}
      style={{ position: "relative", display: "inline-block", maxWidth: compact ? "100%" : undefined }}
    >
      <button
        type="button"
        onClick={handleClick}
        disabled={noExpand}
        aria-expanded={open}
        aria-label={`worldview ${activeName}`}
        style={{
          display: "inline-flex",
          alignItems: "center",
          flexWrap: compact ? "wrap" : "nowrap",
          gap: 8,
          padding: "4px 10px",
          minHeight: 26,
          height: compact ? "auto" : 26,
          maxWidth: compact ? "100%" : undefined,
          borderRadius: 999,
          border: `1px solid ${chipBorderColor}`,
          background: chipBackground,
          color: "var(--text, #f0f0f0)",
          fontFamily: "var(--mono)",
          fontSize: 11,
          letterSpacing: "0.02em",
          cursor: noExpand ? "default" : "pointer",
          transition:
            "background 100ms ease, border-color 100ms ease, color 100ms ease",
          whiteSpace: compact ? "normal" : "nowrap",
          overflowWrap: compact ? "anywhere" : undefined,
          wordBreak: compact ? "break-word" : undefined,
          userSelect: "none",
        }}
      >
        <span
          aria-hidden="true"
          style={{
            width: 6,
            height: 6,
            borderRadius: "50%",
            background: dotColor,
            boxShadow: mismatch
              ? "0 0 4px color-mix(in srgb, var(--down) 55%, transparent)"
              : "0 0 4px color-mix(in srgb, var(--accent) 45%, transparent)",
            flexShrink: 0,
          }}
        />
        <span
          style={{
            color: "var(--muted, #888888)",
            fontSize: 10,
            letterSpacing: "0.06em",
            textTransform: "lowercase",
          }}
        >
          worldview
        </span>
        <span
          style={{
            color: "var(--text, #f0f0f0)",
            fontWeight: 600,
            fontSize: 11,
            minWidth: compact ? 0 : undefined,
            overflowWrap: compact ? "anywhere" : undefined,
            wordBreak: compact ? "break-word" : undefined,
          }}
        >
          {activeName || "—"}
        </span>
        {!noExpand && (
          <span
            aria-hidden="true"
            style={{
              color: "var(--muted, #888888)",
              fontSize: 9,
              marginLeft: 2,
              transform: open ? "rotate(180deg)" : "none",
              transition: "transform 120ms ease",
              display: "inline-block",
              lineHeight: 1,
            }}
          >
            ▾
          </span>
        )}
      </button>

      {open && !noExpand && dropPos && (
        <div
          role="dialog"
          aria-label="worldview detail"
          style={{
            position: "fixed",
            top: dropPos.top,
            left: dropPos.left,
            width: 360,
            zIndex: 1000,
            background: "var(--bg)",
            border: "1px solid var(--stroke-dim)",
            borderRadius: 6,
            padding: 12,
            boxShadow: "0 6px 18px rgba(0,0,0,0.5)",
            fontFamily: "var(--mono)",
            color: "var(--text, #f0f0f0)",
          }}
        >
          <PopoverHeader name={activeName} onClose={() => setOpen(false)} />
          <div
            style={{
              fontSize: 10.5,
              color: "var(--muted, #888888)",
              lineHeight: 1.5,
              marginTop: 6,
              marginBottom: 10,
            }}
          >
            {subtitle}
          </div>

          {error ? (
            <div
              style={{
                fontSize: 10.5,
                color: "var(--danger, #cc3333)",
                padding: "6px 0 10px",
              }}
            >
              failed to load worldview details
            </div>
          ) : null}
          {listError && !error ? (
            <div
              style={{
                fontSize: 10.5,
                color: "var(--danger, #cc3333)",
                padding: "6px 0 10px",
              }}
            >
              failed to load worldview list
            </div>
          ) : null}

          <PopoverTable details={details} placeholder={showPlaceholder} />

          <WorldviewSwitcher
            list={list}
            active={activeName}
            onPick={(wv) => {
              setActiveWorldviewId(wv.id);
              setActiveName(wv.label);
              if (onChange) onChange(wv.id);
              setOpen(false);
            }}
          />

          <PopoverFooter footer={footer} placeholder={showPlaceholder} />
        </div>
      )}
    </div>
  );
}

function PopoverHeader({ name, onClose }) {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: 8,
        fontSize: 11,
      }}
    >
      <span style={{ color: "var(--muted, #888888)" }}>worldview</span>
      <span style={{ color: "var(--muted, #888888)" }}>·</span>
      <span
        style={{
          color: "var(--text, #f0f0f0)",
          fontWeight: 600,
          flex: 1,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
        }}
      >
        {name}
      </span>
      <button
        type="button"
        style={{
          background: "transparent",
          border: "1px solid var(--stroke-dim)",
          color: "var(--muted, #888888)",
          fontFamily: "var(--mono)",
          fontSize: 10,
          padding: "2px 8px",
          borderRadius: 4,
          cursor: "pointer",
          letterSpacing: "0.04em",
        }}
        onClick={(e) => {
          e.stopPropagation();
          // Edit hook is intentional placeholder — wired by parent later.
        }}
      >
        edit
      </button>
      <button
        type="button"
        aria-label="close"
        onClick={(e) => {
          e.stopPropagation();
          onClose();
        }}
        style={{
          background: "transparent",
          border: "1px solid var(--stroke-dim)",
          color: "var(--muted, #888888)",
          fontFamily: "var(--mono)",
          fontSize: 11,
          width: 22,
          height: 22,
          borderRadius: 4,
          cursor: "pointer",
          lineHeight: 1,
          padding: 0,
        }}
      >
        ×
      </button>
    </div>
  );
}

function PopoverTable({ details, placeholder }) {
  const rows = [
    ["universe", details.universe],
    ["horizon", details.horizon],
    ["bar freq", details.bar_freq],
    ["IC definition", details.ic_definition],
    ["eval window", details.eval_window],
    ["benchmark", details.benchmark],
    ["costs", details.costs],
    ["IS period", details.is_period],
    ["OOS period", details.oos_period],
  ];
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "110px 1fr",
        rowGap: 6,
        columnGap: 10,
        padding: "8px 0",
        borderTop: "1px solid var(--stroke-ghost)",
        borderBottom: "1px solid var(--stroke-ghost)",
        fontSize: 10.5,
      }}
    >
      {rows.map(([label, value]) => {
        const hasValue = value != null && value !== "";
        return (
          <React.Fragment key={label}>
            <div
              style={{
                color: "var(--muted, #888888)",
                letterSpacing: "0.02em",
              }}
            >
              {label}
            </div>
            <div
              style={{
                color: placeholder || !hasValue
                  ? "var(--muted, #888888)"
                  : "var(--text, #f0f0f0)",
                fontVariantNumeric: "tabular-nums",
                opacity: placeholder || !hasValue ? 0.5 : 1,
              }}
            >
              {placeholder ? "— loading —" : hasValue ? value : "—"}
            </div>
          </React.Fragment>
        );
      })}
    </div>
  );
}

function PopoverFooter({ footer, placeholder }) {
  if (placeholder) {
    return (
      <div
        style={{
          marginTop: 10,
          fontSize: 10,
          color: "var(--muted, #888888)",
          opacity: 0.5,
        }}
      >
        — loading usage —
      </div>
    );
  }
  // When the backend hasn't reported usage counts, render an explicit
  // empty-state instead of zeros that look like real data.
  const allMissing =
    footer.campaigns == null &&
    footer.models == null &&
    footer.strategies == null;
  if (allMissing) {
    return (
      <div
        style={{
          marginTop: 10,
          fontSize: 10,
          color: "var(--muted, #888888)",
          opacity: 0.5,
          letterSpacing: "0.02em",
        }}
      >
        — usage counts unavailable —
      </div>
    );
  }
  return (
    <div
      style={{
        marginTop: 10,
        fontSize: 10,
        color: "var(--muted, #888888)",
        letterSpacing: "0.02em",
      }}
    >
      <span style={{ color: "var(--accent, #00c805)" }}>
        {footer.campaigns ?? "—"}
      </span>{" "}
      campaigns ·{" "}
      <span style={{ color: "var(--accent, #00c805)" }}>
        {footer.models ?? "—"}
      </span>{" "}
      models ·{" "}
      <span style={{ color: "var(--accent, #00c805)" }}>
        {footer.strategies ?? "—"}
      </span>{" "}
      strategies on this worldview
    </div>
  );
}

function WorldviewSwitcher({ list, active, onPick }) {
  return (
    <div
      role="listbox"
      aria-label="switch worldview"
      style={{
        marginTop: 10,
        borderTop: "1px solid var(--stroke-ghost)",
        paddingTop: 8,
      }}
    >
      <div
        style={{
          fontSize: 9.5,
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          color: "var(--muted, #888888)",
          marginBottom: 4,
        }}
      >
        switch worldview
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 1,
          maxHeight: 240,
          overflowY: "auto",
        }}
      >
        {list.length === 0 ? (
          <div
            style={{
              fontSize: 10.5,
              color: "var(--muted, #888888)",
              opacity: 0.6,
              padding: "5px 8px",
            }}
          >
            — no worldviews registered —
          </div>
        ) : (
          list.map((wv) => {
            const isActive = wv.label === active;
            return (
              <button
                key={wv.id}
                type="button"
                role="option"
                aria-selected={isActive}
                onClick={() => onPick(wv)}
                style={{
                  background: isActive ? "color-mix(in srgb, var(--accent) 6%, transparent)" : "transparent",
                  border: "none",
                  color: isActive
                    ? "var(--accent, #00c805)"
                    : "var(--text, #f0f0f0)",
                  fontFamily: "var(--mono)",
                  fontSize: 11,
                  padding: "5px 8px",
                  textAlign: "left",
                  cursor: "pointer",
                  borderRadius: 3,
                }}
                onMouseEnter={(e) => {
                  if (!isActive)
                    e.currentTarget.style.background =
                      "color-mix(in srgb, var(--ink) 4%, transparent)";
                }}
                onMouseLeave={(e) => {
                  if (!isActive)
                    e.currentTarget.style.background = "transparent";
                }}
              >
                {isActive ? "● " : "  "}
                {wv.label}
              </button>
            );
          })
        )}
      </div>
    </div>
  );
}

export default WorldviewChip;
export { WorldviewChip };
