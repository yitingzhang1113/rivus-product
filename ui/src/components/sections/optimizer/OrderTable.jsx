import React from "react";
import DataTable from "../../molecules/DataTable";

/**
 * OrderTable — proposed orders with checkboxes for selection.
 *
 * @param {{
 *   orders: Array<{
 *     id: string,
 *     symbol: string,
 *     side: 'buy'|'sell',
 *     qty?: string|number,
 *     notional?: string,
 *     est_slippage_bps?: number,
 *     reason?: string,
 *   }>,
 *   selected?: Set<string>,
 *   onToggle?: (id: string) => void,
 *   onSelectAll?: () => void,
 *   sortKey?: string,
 *   sortDir?: 'asc'|'desc',
 *   onSort?: (key: string) => void,
 * }} props
 */

function fmtSide(side) {
  if (side === "buy") return <span style={{ color: "var(--accent)" }}>buy</span>;
  if (side === "sell") return <span style={{ color: "var(--red)" }}>sell</span>;
  return <span style={{ color: "var(--ink-dim)" }}>{side}</span>;
}

const COLUMNS = [
  { key: "symbol", label: "Sym", mono: true, width: 80 },
  {
    key: "side",
    label: "Side",
    width: 60,
    render: (row) => fmtSide(row.side),
  },
  { key: "qty", label: "Qty", align: "right", width: 90, mono: true },
  {
    key: "notional",
    label: "Notional",
    align: "right",
    width: 110,
    mono: true,
  },
  {
    key: "est_slippage_bps",
    label: "Slip (bps)",
    align: "right",
    width: 90,
    mono: true,
    render: (row) =>
      row.est_slippage_bps != null
        ? row.est_slippage_bps.toFixed(1)
        : "—",
  },
  {
    key: "reason",
    label: "Reason",
    render: (row) => (
      <span style={{ color: "var(--ink-dim)", fontFamily: "var(--mono)" }}>
        {row.reason}
      </span>
    ),
  },
];

function OrderTable({
  orders = [],
  selected,
  onToggle,
  onSelectAll,
  sortKey,
  sortDir = "asc",
  onSort,
}) {
  return (
    <DataTable
      columns={COLUMNS}
      rows={orders}
      keyFn={(o) => o.id}
      selectable
      selected={selected}
      onSelect={(id) => onToggle && onToggle(id)}
      onSelectAll={onSelectAll}
      sortKey={sortKey}
      sortDir={sortDir}
      onSort={onSort}
      emptyMessage="no proposed orders"
    />
  );
}

export { OrderTable };
export default OrderTable;
