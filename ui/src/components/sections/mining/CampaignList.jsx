import React, { useState } from "react";
import DataTable from "../../molecules/DataTable";
import StatusPill from "../../atoms/StatusPill";
import Button from "../../atoms/Button";
import {
  CAMPAIGN_STATUS,
  TERMINAL_CAMPAIGN_STATUSES,
} from "../../../utils/statuses";

/**
 * CampaignList — table of mining campaigns with expandable inline detail
 * and row-level lifecycle actions (spec 019).
 */

const STATUS_LABELS = {
  in_progress: "In progress",
  complete: "Done",
  completed: "Done",
  failed: "Failed",
  queued: "Queued",
  stopped: "Stopped",
  interrupted: "Interrupted",
  cancelled: "Cancelled",
  canceled: "Cancelled",
  archived: "Archived",
};

function displayStatus(status) {
  const raw = String(status || "");
  return STATUS_LABELS[raw] || raw;
}

function isActiveCampaignStatus(status) {
  return (
    status === CAMPAIGN_STATUS.RUNNING || status === CAMPAIGN_STATUS.IN_PROGRESS
  );
}

function canResumeCampaign(status) {
  return (
    status === CAMPAIGN_STATUS.FAILED ||
    status === CAMPAIGN_STATUS.INTERRUPTED ||
    status === CAMPAIGN_STATUS.STOPPED
  );
}

function CampaignList({
  campaigns = [],
  onSelect,
  sortKey,
  sortDir = "desc",
  onSort,
  onResume,
  onStop,
  onDelete,
  lifecycleBusy = false,
}) {
  const [expandedId, setExpandedId] = useState(null);

  function toggleExpand(campaign, event) {
    event?.stopPropagation();
    setExpandedId((prev) => (prev === campaign.id ? null : campaign.id));
  }

  const columns = [
    {
      key: "expand",
      label: "",
      width: 36,
      sortable: false,
      render: (row) => {
        const open = expandedId === row.id;
        return (
          <button
            type="button"
            aria-expanded={open}
            aria-label={open ? `Collapse ${row.id}` : `Expand ${row.id}`}
            data-testid={`campaign-expand-${row.id}`}
            onClick={(event) => toggleExpand(row, event)}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                toggleExpand(row, event);
              }
            }}
            style={{
              width: 24,
              height: 24,
              display: "inline-flex",
              alignItems: "center",
              justifyContent: "center",
              color: "var(--ink-3)",
            }}
          >
            {open ? "▾" : "▸"}
          </button>
        );
      },
    },
    { key: "id", label: "ID", mono: true, width: 60 },
    {
      key: "status",
      label: "Status",
      width: 90,
      render: (row) => (
        <StatusPill status={row.status}>{displayStatus(row.status)}</StatusPill>
      ),
    },
    { key: "alphas", label: "α", align: "right", width: 50, mono: true },
    {
      key: "accepted",
      label: "Accepted",
      align: "right",
      width: 80,
      mono: true,
      render: (row) =>
        row.accepted != null ? (
          <span
            style={{
              color: row.accepted > 0 ? "var(--accent)" : "var(--ink-fade)",
            }}
          >
            {row.accepted}
          </span>
        ) : (
          "—"
        ),
    },
    {
      key: "hyp",
      label: "Hypothesis",
      render: (row) => (
        <span style={{ fontStyle: "italic", color: "var(--ink-dim)" }}>
          {row.hyp}
        </span>
      ),
    },
    { key: "worldview_id", label: "Worldview", mono: true, width: 140 },
    {
      key: "started",
      label: "Started",
      mono: true,
      width: 90,
      align: "right",
    },
    {
      key: "actions",
      label: "Actions",
      width: 168,
      sortable: false,
      render: (row) => {
        const showResume = typeof onResume === "function" && canResumeCampaign(row.status);
        const showStop = typeof onStop === "function" && isActiveCampaignStatus(row.status);
        const showDelete =
          typeof onDelete === "function" && TERMINAL_CAMPAIGN_STATUSES.has(row.status);
        if (!showResume && !showStop && !showDelete) {
          return <span style={{ color: "var(--ink-fade)" }}>—</span>;
        }
        return (
          <div
            data-testid={`campaign-row-actions-${row.id}`}
            style={{ display: "flex", gap: 4, flexWrap: "wrap" }}
            onClick={(event) => event.stopPropagation()}
          >
            {showResume && (
              <Button
                size="sm"
                variant="ghost"
                disabled={lifecycleBusy}
                onClick={() => onResume(row)}
              >
                Resume
              </Button>
            )}
            {showStop && (
              <Button
                size="sm"
                variant="ghost"
                disabled={lifecycleBusy}
                onClick={() => onStop(row)}
              >
                Stop
              </Button>
            )}
            {showDelete && (
              <Button
                size="sm"
                variant="red-outline"
                disabled={lifecycleBusy}
                onClick={() => onDelete(row)}
              >
                Delete
              </Button>
            )}
          </div>
        );
      },
    },
  ];

  const expanded = campaigns.find((campaign) => campaign.id === expandedId) || null;

  return (
    <div>
      <DataTable
        columns={columns}
        rows={campaigns}
        keyFn={(c) => c.id}
        sortKey={sortKey}
        sortDir={sortDir}
        onSort={onSort}
        onRowClick={onSelect}
        emptyMessage="no campaigns"
      />
      {expanded && (
        <div
          data-testid={`campaign-inline-detail-${expanded.id}`}
          style={{
            marginTop: 8,
            padding: "10px 12px",
            border: "1px solid var(--stroke-ghost)",
            borderRadius: 6,
            background: "var(--bg-2)",
            fontFamily: "var(--mono)",
            fontSize: 12,
            color: "var(--ink-2)",
            lineHeight: 1.45,
          }}
        >
          <div>
            <span style={{ color: "var(--ink-3)" }}>Hypothesis · </span>
            {expanded.hyp || "—"}
          </div>
          <div>
            <span style={{ color: "var(--ink-3)" }}>Counts · </span>
            {expanded.alphas ?? 0} alphas · {expanded.accepted ?? 0} accepted
            {expanded.frozen != null ? ` · ${expanded.frozen} frozen` : ""}
          </div>
          <div>
            <span style={{ color: "var(--ink-3)" }}>Universe · </span>
            {expanded.worldview_id || "—"}
          </div>
        </div>
      )}
    </div>
  );
}

export { CampaignList };
export default CampaignList;
