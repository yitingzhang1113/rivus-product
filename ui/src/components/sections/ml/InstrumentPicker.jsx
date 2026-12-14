import React, { useMemo, useState } from "react";
import Input from "../../atoms/Input";
import Checkbox from "../../atoms/Checkbox";
import Kicker from "../../atoms/Kicker";

/**
 * InstrumentPicker — searchable checklist of symbols.
 *
 * Caller owns the `selected` set and receives toggles via `onToggle`.
 *
 * @param {{
 *   instruments?: Array<{ symbol: string, label?: string }>,
 *   selected?: Set<string>,
 *   onToggle?: (symbol: string) => void,
 *   onSelectAll?: (symbols: string[]) => void,
 *   title?: string,
 *   maxHeight?: number,
 * }} props
 */

function InstrumentPicker({
  instruments = [],
  selected,
  onToggle,
  onSelectAll,
  title = "INSTRUMENTS",
  maxHeight = 320,
}) {
  const [query, setQuery] = useState("");
  const sel = selected instanceof Set ? selected : new Set();

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return instruments;
    return instruments.filter((it) =>
      (it.symbol || "").toLowerCase().includes(q),
    );
  }, [instruments, query]);

  const filteredSymbols = filtered.map((it) => it.symbol);
  const allSelected =
    filteredSymbols.length > 0 &&
    filteredSymbols.every((s) => sel.has(s));

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
        }}
      >
        <Kicker style={{ flex: 1 }}>
          {title} · {sel.size} / {instruments.length}
        </Kicker>
      </div>
      <Input
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="search symbols"
        size="sm"
        mono
        style={{ width: "100%" }}
      />
      {onSelectAll && (
        <Checkbox
          checked={allSelected}
          onChange={() => onSelectAll(filteredSymbols)}
          label={allSelected ? "deselect all" : "select all"}
        />
      )}
      <div
        style={{
          maxHeight,
          overflowY: "auto",
          display: "flex",
          flexDirection: "column",
          gap: 2,
          border: "1px solid var(--stroke-ghost)",
          borderRadius: 4,
          padding: 6,
        }}
      >
        {filtered.length === 0 && (
          <div
            style={{
              padding: "8px 4px",
              color: "var(--ink-fade)",
              fontFamily: "var(--mono)",
              fontSize: 11,
              textAlign: "center",
            }}
          >
            no matches
          </div>
        )}
        {filtered.map((it) => (
          <Checkbox
            key={it.symbol}
            checked={sel.has(it.symbol)}
            onChange={() => onToggle && onToggle(it.symbol)}
            label={
              <span style={{ fontFamily: "var(--mono)", fontSize: 11 }}>
                {it.label || it.symbol}
              </span>
            }
            style={{ padding: "3px 6px" }}
          />
        ))}
      </div>
    </div>
  );
}

export { InstrumentPicker };
export default InstrumentPicker;
