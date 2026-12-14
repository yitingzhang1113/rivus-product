import React, { useState, useRef, useEffect, useMemo } from "react";
import Checkbox from "../atoms/Checkbox";
import { getStorageItem, setStorageItem } from "../../safeStorage";

/**
 * Load persisted column preferences for a given tableId.
 *
 * Returns `{ hiddenCols: string[], colWidths: { [key]: number } }`. Any error
 * (missing key, invalid JSON, no localStorage) falls back to empty defaults so
 * callers never need to guard.
 *
 * @param {string | undefined} tableId
 * @returns {{ hiddenCols: string[], colWidths: Record<string, number> }}
 */
function loadPrefs(tableId) {
  if (!tableId) return { hiddenCols: [], colWidths: {} };
  try {
    const raw = getStorageItem(`rivus_tbl_${tableId}`);
    if (!raw) return { hiddenCols: [], colWidths: {} };
    const parsed = JSON.parse(raw);
    return {
      hiddenCols: Array.isArray(parsed?.hiddenCols) ? parsed.hiddenCols : [],
      colWidths:
        parsed && typeof parsed.colWidths === "object" && parsed.colWidths !== null
          ? parsed.colWidths
          : {},
    };
  } catch {
    return { hiddenCols: [], colWidths: {} };
  }
}

/**
 * Persist column preferences for a given tableId. No-op when tableId is unset
 * or localStorage is unavailable.
 *
 * @param {string | undefined} tableId
 * @param {Iterable<string>} hiddenCols
 * @param {Record<string, number>} colWidths
 */
function savePrefs(tableId, hiddenCols, colWidths) {
  if (!tableId) return;
  setStorageItem(
    `rivus_tbl_${tableId}`,
    JSON.stringify({ hiddenCols: [...hiddenCols], colWidths })
  );
}

/**
 * DataTable — sortable, selectable data table with optional column width
 * resizing, column visibility toggling, and localStorage persistence.
 *
 * Pure presentational. Caller owns sort state and selection set. When `tableId`
 * is provided, user-tweaked column widths and hidden columns are saved to
 * `localStorage` under `rivus_tbl_<tableId>` and rehydrated on mount.
 *
 * @param {{
 *   columns: Array<{
 *     key: string,
 *     label: string,
 *     render?: (row: any, idx: number) => React.ReactNode,
 *     align?: 'left' | 'right' | 'center',
 *     mono?: boolean,
 *     width?: string | number,
 *     sortable?: boolean,
 *   }>,
 *   rows: Array<any>,
 *   keyFn: (row: any) => string | number,
 *   selectable?: boolean,
 *   selected?: Set<string|number>,
 *   onSelect?: (key: string|number, shiftHeld: boolean) => void,
 *   onSelectAll?: () => void,
 *   sortKey?: string,
 *   sortDir?: 'asc' | 'desc',
 *   onSort?: (key: string) => void,
 *   emptyMessage?: string,
 *   onRowClick?: (row: any) => void,
 *   className?: string,
 *   style?: React.CSSProperties,
 *   tableId?: string,
 * }} props
 */
function DataTable({
  columns = [],
  rows = [],
  keyFn,
  selectable = false,
  selected,
  onSelect,
  onSelectAll,
  sortKey,
  sortDir = "asc",
  onSort,
  emptyMessage = "No data",
  onRowClick,
  className = "",
  style,
  tableId,
}) {
  const sel = selected instanceof Set ? selected : new Set();

  // ---------- Persistent state: hidden columns + per-column widths ----------
  // Lazy init from localStorage so the first paint matches the persisted UI.
  const [hiddenCols, setHiddenCols] = useState(() => loadPrefs(tableId).hiddenCols);
  const [colWidths, setColWidths] = useState(() => loadPrefs(tableId).colWidths);

  // Refs that stay in sync with state so document-level event handlers
  // (mousemove/mouseup during resize) never read stale closures.
  const hiddenColsRef = useRef(hiddenCols);
  const colWidthsRef = useRef(colWidths);
  useEffect(() => {
    hiddenColsRef.current = hiddenCols;
  }, [hiddenCols]);
  useEffect(() => {
    colWidthsRef.current = colWidths;
  }, [colWidths]);

  // If `tableId` changes after mount (e.g. parent swaps the table), reload
  // prefs for the new id so we don't carry over another table's state.
  const lastTableIdRef = useRef(tableId);
  useEffect(() => {
    if (lastTableIdRef.current === tableId) return;
    lastTableIdRef.current = tableId;
    const prefs = loadPrefs(tableId);
    setHiddenCols(prefs.hiddenCols);
    setColWidths(prefs.colWidths);
  }, [tableId]);

  // ---------- Visible columns ----------
  const hiddenSet = useMemo(() => new Set(hiddenCols), [hiddenCols]);
  const visibleColumns = useMemo(
    () => columns.filter((c) => !hiddenSet.has(c.key)),
    [columns, hiddenSet]
  );
  const allSelected =
    selectable && rows.length > 0 && rows.every((r) => sel.has(keyFn(r)));

  // ---------- Column visibility picker ----------
  const [pickerOpen, setPickerOpen] = useState(false);
  const pickerRef = useRef(null);
  useEffect(() => {
    if (!pickerOpen) return undefined;
    function onDocClick(e) {
      if (pickerRef.current && !pickerRef.current.contains(e.target)) {
        setPickerOpen(false);
      }
    }
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [pickerOpen]);

  function toggleColumnVisibility(key) {
    setHiddenCols((prev) => {
      const isHidden = prev.includes(key);
      let next;
      if (isHidden) {
        next = prev.filter((k) => k !== key);
      } else {
        // Prevent hiding the last visible column.
        const remainingVisible = columns.filter(
          (c) => c.key !== key && !prev.includes(c.key)
        ).length;
        if (remainingVisible < 1) return prev;
        next = [...prev, key];
      }
      savePrefs(tableId, next, colWidthsRef.current);
      return next;
    });
  }

  // ---------- Resize logic ----------
  // We attach mousemove/mouseup to `document` while a drag is active. The
  // mouseup handler is responsible for persisting widths once per drag, which
  // avoids hammering localStorage on every pixel.
  const resizeStateRef = useRef(null);

  function onResizeStart(e, colKey, thEl) {
    e.preventDefault();
    e.stopPropagation();
    const startWidth =
      colWidthsRef.current[colKey] || thEl.getBoundingClientRect().width;
    resizeStateRef.current = {
      colKey,
      startX: e.clientX,
      startWidth,
    };

    function onMove(ev) {
      const st = resizeStateRef.current;
      if (!st) return;
      const delta = ev.clientX - st.startX;
      const next = Math.max(40, Math.round(st.startWidth + delta));
      setColWidths((prev) => {
        if (prev[st.colKey] === next) return prev;
        return { ...prev, [st.colKey]: next };
      });
    }

    function onUp() {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      resizeStateRef.current = null;
      savePrefs(tableId, hiddenColsRef.current, colWidthsRef.current);
    }

    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  }

  // ---------- Styling ----------
  const hasCustomWidths = Object.keys(colWidths).length > 0;
  const tableStyle = {
    width: "100%",
    borderCollapse: "collapse",
    fontFamily: "var(--sans)",
    fontSize: 12,
    tableLayout: hasCustomWidths ? "fixed" : "auto",
    ...style,
  };

  const thBase = {
    borderBottom: "1px dashed var(--stroke-ghost)",
    fontFamily: "var(--mono)",
    fontSize: 9.5,
    textTransform: "uppercase",
    letterSpacing: "0.08em",
    color: "var(--ink-fade)",
    fontWeight: 500,
    padding: "6px 8px",
    whiteSpace: "nowrap",
    background: "transparent",
    position: "relative",
  };

  const tdBase = {
    borderBottom: "1px dotted var(--stroke-ghost)",
    padding: "6px 8px",
    fontSize: 12,
    color: "var(--ink)",
  };

  const pickerButtonStyle = {
    background: "transparent",
    border: "1px solid var(--stroke-ghost)",
    color: "var(--ink-fade)",
    fontFamily: "var(--mono)",
    fontSize: 10,
    padding: "2px 6px",
    borderRadius: 3,
    cursor: "pointer",
  };

  const pickerDropdownStyle = {
    position: "absolute",
    right: 0,
    top: "100%",
    marginTop: 2,
    background: "var(--bg-2)",
    border: "1px solid var(--stroke-ghost)",
    borderRadius: 4,
    padding: "6px 0",
    minWidth: 140,
    zIndex: 200,
    boxShadow: "0 4px 12px rgba(0,0,0,0.2)",
  };

  function alignToTextAlign(align) {
    return align === "right" ? "right" : align === "center" ? "center" : "left";
  }

  // ---------- Render helpers ----------
  function renderHeaderCell(col) {
    const isSortable = !!(onSort && col.sortable !== false && col.key);
    const isActive = sortKey === col.key;
    const arrow = !isActive ? "" : sortDir === "asc" ? " ▲" : " ▼";
    const widthPx = colWidths[col.key];
    const cellStyle = {
      ...thBase,
      textAlign: alignToTextAlign(col.align),
      cursor: isSortable ? "pointer" : "default",
      color: isActive ? "var(--ink-dim)" : thBase.color,
      userSelect: "none",
      ...(widthPx ? { width: `${widthPx}px`, minWidth: `${widthPx}px` } : {}),
    };

    const resizeHandleStyle = {
      position: "absolute",
      top: 0,
      right: 0,
      width: 5,
      height: "100%",
      cursor: "col-resize",
      userSelect: "none",
      // Slightly visible on hover for discoverability without being noisy.
      background: "transparent",
    };

    return (
      <th
        key={col.key}
        style={cellStyle}
        onClick={isSortable ? () => onSort(col.key) : undefined}
      >
        {col.label}
        {arrow}
        <span
          aria-hidden="true"
          style={resizeHandleStyle}
          onMouseDown={(e) => onResizeStart(e, col.key, e.currentTarget.parentElement)}
          onClick={(e) => e.stopPropagation()}
        />
      </th>
    );
  }

  function renderCell(col, row, rowIdx) {
    const cellStyle = {
      ...tdBase,
      textAlign: alignToTextAlign(col.align),
      fontFamily: col.mono ? "var(--mono)" : "var(--sans)",
      whiteSpace: col.nowrap ? "nowrap" : undefined,
      overflow: "hidden",
      textOverflow: "ellipsis",
    };
    const content = col.render ? col.render(row, rowIdx) : row[col.key];
    return (
      <td key={col.key} style={cellStyle}>
        {content}
      </td>
    );
  }

  // ---------- Resolve <col> widths ----------
  // Priority: user-resized width (colWidths) > column-defined width > auto.
  function resolveColWidth(col) {
    const stored = colWidths[col.key];
    if (typeof stored === "number" && stored > 0) return `${stored}px`;
    if (col.width != null) {
      return typeof col.width === "number" ? `${col.width}px` : col.width;
    }
    return undefined; // let the browser auto-size
  }

  const wrapperStyle = {
    position: "relative",
    overflowX: "auto",
  };

  return (
    <div style={wrapperStyle}>
      {/* Column visibility picker — top-right floating control. Only meaningful
          when there's more than one column to toggle. */}
      {columns.length > 1 && (
        <div
          ref={pickerRef}
          style={{
            position: "absolute",
            top: 4,
            right: 4,
            zIndex: 10,
          }}
        >
          <button
            type="button"
            aria-label="Toggle column visibility"
            aria-haspopup="true"
            aria-expanded={pickerOpen}
            style={pickerButtonStyle}
            onClick={(e) => {
              e.stopPropagation();
              setPickerOpen((v) => !v);
            }}
          >
            {"⊞"}
          </button>
          {pickerOpen && (
            <div role="menu" style={pickerDropdownStyle}>
              {columns.map((col) => {
                const isHidden = hiddenSet.has(col.key);
                const isLastVisible = !isHidden && visibleColumns.length === 1;
                return (
                  <label
                    key={col.key}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 8,
                      padding: "4px 10px",
                      fontFamily: "var(--mono)",
                      fontSize: 11,
                      color: "var(--ink-dim)",
                      cursor: isLastVisible ? "not-allowed" : "pointer",
                      opacity: isLastVisible ? 0.5 : 1,
                      userSelect: "none",
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={!isHidden}
                      disabled={isLastVisible}
                      onChange={() => toggleColumnVisibility(col.key)}
                      style={{ cursor: isLastVisible ? "not-allowed" : "pointer" }}
                    />
                    <span>{col.label}</span>
                  </label>
                );
              })}
            </div>
          )}
        </div>
      )}

      <table className={className} style={tableStyle}>
        <colgroup>
          {selectable && <col style={{ width: 28 }} />}
          {visibleColumns.map((col) => (
            <col key={col.key} style={{ width: resolveColWidth(col) }} />
          ))}
        </colgroup>
        <thead>
          <tr>
            {selectable && (
              <th style={{ ...thBase, width: 28 }}>
                <Checkbox
                  checked={allSelected}
                  onChange={() => {
                    if (onSelectAll) onSelectAll();
                  }}
                />
              </th>
            )}
            {visibleColumns.map((col) => renderHeaderCell(col))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr>
              <td
                colSpan={visibleColumns.length + (selectable ? 1 : 0)}
                style={{
                  ...tdBase,
                  textAlign: "center",
                  color: "var(--ink-fade)",
                  padding: "20px 8px",
                }}
              >
                {emptyMessage}
              </td>
            </tr>
          )}
          {rows.map((row, idx) => {
            const k = keyFn(row);
            const isSelected = sel.has(k);
            const trStyle = {
              cursor: onRowClick ? "pointer" : "default",
              background: isSelected ? "rgba(59,214,166,0.04)" : "transparent",
              borderLeft: isSelected ? "2px solid var(--accent)" : "2px solid transparent",
              transition: "background 100ms",
            };
            return (
              <tr
                key={k}
                style={trStyle}
                tabIndex={onRowClick ? 0 : undefined}
                onClick={onRowClick ? () => onRowClick(row) : undefined}
                onKeyDown={
                  onRowClick
                    ? (e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          onRowClick(row);
                        }
                      }
                    : undefined
                }
                onMouseEnter={(e) => {
                  if (!isSelected) e.currentTarget.style.background = "var(--bg-3)";
                }}
                onMouseLeave={(e) => {
                  if (!isSelected) e.currentTarget.style.background = "transparent";
                }}
              >
                {selectable && (
                  <td style={{ ...tdBase, width: 28 }} onClick={(e) => e.stopPropagation()}>
                    <Checkbox
                      checked={isSelected}
                      onChange={(e) => {
                        const native = e?.nativeEvent;
                        const shiftHeld = !!(native && native.shiftKey);
                        if (onSelect) onSelect(k, shiftHeld);
                      }}
                    />
                  </td>
                )}
                {visibleColumns.map((col) => renderCell(col, row, idx))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export { DataTable, loadPrefs, savePrefs };
export default DataTable;
