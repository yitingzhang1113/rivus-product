import React, { createContext, useContext, useEffect, useState } from "react";

// Internal context that propagates the currently-active view id from a
// <ViewCache> root down to each <ViewCache.Panel> child. We use context so
// callers can render <ViewCache.Panel> nested arbitrarily deep without having
// to manually forward props through intermediate wrappers.
const ViewCacheContext = createContext(null);

/**
 * ViewCache — keep multiple sibling views mounted at once and toggle which
 * one is visible based on `activeId`.
 *
 * The motivation is preserving expensive view state (scroll positions, fetched
 * data, in-flight subscriptions, form input) across sidebar navigation. The
 * pre-refactor App.jsx unmounted whichever view was inactive, which forced
 * Alphas / ML Models / Strategies to re-fetch their tables and job lists on
 * every sidebar click — a multi-second cost the user paid for no benefit.
 * With ViewCache every panel stays mounted; only the visibility toggles when
 * activeId changes.
 *
 * Active panels are full-height flex containers so cached app views can resolve
 * percentage heights against the shell. Inactive panels use `display: none` AND
 * get the HTML `hidden` attribute, so they cost nothing visually and
 * accessibility tooling skips them.
 *
 * Usage:
 *   <ViewCache activeId={activeView}>
 *     <ViewCache.Panel id="overview"><DashboardView /></ViewCache.Panel>
 *     <ViewCache.Panel id="alpha-pool"><AlphaPoolView /></ViewCache.Panel>
 *   </ViewCache>
 */
export function ViewCache({ activeId, children, className, style }) {
  return (
    <ViewCacheContext.Provider value={activeId}>
      <div
        className={className}
        style={style}
        data-view-cache="root"
        data-active-view={activeId ?? ""}
      >
        {children}
      </div>
    </ViewCacheContext.Provider>
  );
}

function Panel({ id, children, className, style }) {
  const activeId = useContext(ViewCacheContext);
  if (activeId === null) {
    throw new Error("ViewCache.Panel must be rendered inside <ViewCache>.");
  }
  const active = id === activeId;
  const [hasMounted, setHasMounted] = useState(active);

  useEffect(() => {
    if (active) {
      setHasMounted(true);
    }
  }, [active]);

  // Keep the active panel as a real flex item. Chat and other shell views use
  // percentage heights, which need every ancestor in the chain to have a
  // definite height. `display: none` is set via inline style (rather than
  // relying solely on the `hidden` attribute) so the toggle wins reliably
  // across browsers / user-agent stylesheets.
  const wrapperStyle = active
    ? {
        display: "flex",
        flexDirection: "column",
        flex: "1 1 auto",
        minHeight: 0,
        minWidth: 0,
        width: "100%",
        ...style,
      }
    : { display: "none" };
  return (
    <div
      data-view-panel={id}
      data-view-active={active ? "true" : "false"}
      hidden={!active}
      className={active ? className : undefined}
      style={wrapperStyle}
    >
      {hasMounted ? children : null}
    </div>
  );
}

ViewCache.Panel = Panel;

export default ViewCache;
