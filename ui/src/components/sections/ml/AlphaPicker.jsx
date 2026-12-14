import React, { useMemo, useState } from "react";
import DataTable from "../../molecules/DataTable";
import Input from "../../atoms/Input";
import Kicker from "../../atoms/Kicker";
import Button from "../../atoms/Button";

/**
 * AlphaPicker — searchable, selectable table of alpha pool entries.
 *
 * @param {{
 *   alphas?: Array<{
 *     id: string,
 *     name: string,
 *     family?: string,
 *     ic?: number,
 *     oos_sharpe?: number,
 *   }>,
 *   selected?: Set<string>,
 *   onToggle?: (id: string) => void,
 *   onSelectAll?: (ids: string[]) => void,
 *   onDeselectAll?: (ids: string[]) => void,
 *   title?: string,
 * }} props
 */

const COLUMNS = [
  { key: "name", label: "Alpha", mono: true },
  {
    key: "family",
    label: "Family",
    width: 120,
    render: (row) => (
      <span style={{ color: "var(--ink-fade)", fontFamily: "var(--mono)" }}>
        {row.family || "—"}
      </span>
    ),
  },
  {
    key: "ic",
    label: "IC",
    align: "right",
    width: 70,
    mono: true,
    render: (row) =>
      row.ic != null ? row.ic.toFixed(3) : "—",
  },
  {
    key: "oos_sharpe",
    label: "OOS Sh",
    align: "right",
    width: 80,
    mono: true,
    render: (row) =>
      row.oos_sharpe != null ? row.oos_sharpe.toFixed(2) : "—",
  },
];

function AlphaPicker({
  alphas = [],
  selected,
  onToggle,
  onSelectAll,
  onDeselectAll,
  title = "ALPHA POOL",
}) {
  const [query, setQuery] = useState("");
  const sel = selected instanceof Set ? selected : new Set();

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return alphas;
    return alphas.filter(
      (a) =>
        (a.name || "").toLowerCase().includes(q) ||
        (a.family || "").toLowerCase().includes(q),
    );
  }, [alphas, query]);

  // Select-all toggle wired to the table-header checkbox.
  // If every visible row is already checked → deselect them all,
  // otherwise add the missing ones. Falls back to per-id onToggle when
  // bulk callbacks aren't wired (legacy callers).
  const handleHeaderToggle = () => {
    const ids = filtered.map((a) => a.id).filter(Boolean);
    if (ids.length === 0) return;
    const allChecked = ids.every((id) => sel.has(id));
    if (allChecked) {
      if (onDeselectAll) onDeselectAll(ids);
      else if (onToggle) ids.forEach((id) => onToggle(id));
    } else {
      const missing = ids.filter((id) => !sel.has(id));
      if (onSelectAll) onSelectAll(missing);
      else if (onToggle) missing.forEach((id) => onToggle(id));
    }
  };

  const handleSelectAllButton = () => {
    const ids = filtered.map((a) => a.id).filter(Boolean);
    if (ids.length === 0) return;
    const missing = ids.filter((id) => !sel.has(id));
    if (missing.length === 0) return;
    if (onSelectAll) onSelectAll(missing);
    else if (onToggle) missing.forEach((id) => onToggle(id));
  };

  const handleDeselectAllButton = () => {
    const ids = filtered.map((a) => a.id).filter(Boolean);
    if (ids.length === 0) return;
    const present = ids.filter((id) => sel.has(id));
    if (present.length === 0) return;
    if (onDeselectAll) onDeselectAll(present);
    else if (onToggle) present.forEach((id) => onToggle(id));
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <Kicker>
        {title} · {sel.size} / {alphas.length}
      </Kicker>
      <Input
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="search alphas"
        size="sm"
        mono
        style={{ width: "100%" }}
      />
      <div style={{ display: "flex", gap: 6 }}>
        <Button
          variant="ghost"
          size="sm"
          onClick={handleSelectAllButton}
          data-testid="alpha-picker-select-all"
        >
          Select all
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={handleDeselectAllButton}
          data-testid="alpha-picker-deselect-all"
        >
          Deselect all
        </Button>
      </div>
      <div style={{ maxHeight: 340, overflow: "auto" }}>
        <DataTable
          columns={COLUMNS}
          rows={filtered}
          keyFn={(a) => a.id}
          selectable
          selected={sel}
          onSelect={(id) => onToggle && onToggle(id)}
          onSelectAll={handleHeaderToggle}
          emptyMessage="no alphas"
        />
      </div>
    </div>
  );
}

export { AlphaPicker };
export default AlphaPicker;
