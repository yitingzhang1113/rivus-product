import React, { useEffect, useState } from "react";
import Button from "../atoms/Button";
import Card from "../atoms/Card";
import Input from "../atoms/Input";

/**
 * ConfirmDialog — modal for destructive actions.
 *
 * The destructive button stays disabled until the user types `requireTypeName`
 * (when provided). Cancel is always enabled. Pressing Escape calls `onCancel`.
 *
 * @param {{
 *   open: boolean,
 *   title: string,
 *   impactSummary?: React.ReactNode,
 *   severity?: 'default' | 'warn' | 'red',
 *   destructiveLabel?: string,
 *   requireTypeName?: string,
 *   onConfirm: () => void,
 *   onCancel: () => void,
 * }} props
 */
function ConfirmDialog({
  open,
  title,
  impactSummary,
  severity = "red",
  destructiveLabel = "Confirm",
  requireTypeName,
  onConfirm,
  onCancel,
}) {
  const [typed, setTyped] = useState("");

  useEffect(() => {
    if (!open) {
      setTyped("");
      return undefined;
    }
    const onKey = (e) => {
      if (e.key === "Escape" && onCancel) onCancel();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onCancel]);

  if (!open) return null;

  const overlayStyle = {
    position: "fixed",
    inset: 0,
    background: "rgba(0,0,0,0.7)",
    zIndex: 300,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    animation: "fade-in 0.18s ease-out",
  };

  const dialogStyle = {
    background: "var(--bg-2)",
    border: "1px solid var(--stroke-dim)",
    borderRadius: 8,
    padding: 24,
    maxWidth: 480,
    width: "90%",
    boxShadow: "var(--shadow-lg)",
  };

  const titleStyle = {
    fontFamily: "var(--sans)",
    fontSize: 16,
    fontWeight: 600,
    color: "var(--ink)",
    marginBottom: 8,
  };

  const requireMet = !requireTypeName || typed.trim() === requireTypeName;

  return (
    <div
      style={overlayStyle}
      onClick={(e) => {
        // Click outside the dialog cancels.
        if (e.target === e.currentTarget && onCancel) onCancel();
      }}
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <div style={dialogStyle}>
        <div style={titleStyle}>{title}</div>
        {impactSummary && (
          <Card
            variant={severity === "warn" ? "warn" : severity === "red" ? "red" : "default"}
            padding="md"
            style={{ marginBottom: 16, fontSize: 13, color: "var(--ink-dim)" }}
          >
            {impactSummary}
          </Card>
        )}
        {requireTypeName && (
          <div style={{ marginBottom: 16 }}>
            <Input
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              placeholder={`type ${requireTypeName} to confirm`}
              mono
              size="md"
              style={{ width: "100%" }}
            />
          </div>
        )}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <Button variant="ghost" size="sm" onClick={onCancel}>
            Cancel
          </Button>
          <Button
            variant="red-outline"
            size="sm"
            disabled={!requireMet}
            onClick={onConfirm}
          >
            {destructiveLabel}
          </Button>
        </div>
      </div>
    </div>
  );
}

export { ConfirmDialog };
export default ConfirmDialog;
