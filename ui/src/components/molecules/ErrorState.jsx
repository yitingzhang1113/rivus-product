import React from "react";
import Button from "../atoms/Button";
import Card from "../atoms/Card";
import { copyToClipboard } from "../../utils/clipboard";

/**
 * ErrorState — red-bordered card surfacing an error with retry/copy actions.
 *
 * Uses `navigator.clipboard.writeText` when available; silently falls back to
 * a no-op if the API is missing (older browsers / non-secure contexts).
 *
 * @param {{
 *   error: Error | string,
 *   onRetry?: () => void,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function ErrorState({ error, onRetry, className = "", style }) {
  const message =
    error instanceof Error
      ? error.message || String(error)
      : typeof error === "string"
      ? error
      : "Unknown error";

  const handleCopy = () => copyToClipboard(message);

  const wrapStyle = {
    display: "flex",
    flexDirection: "column",
    gap: 10,
    ...style,
  };

  const messageStyle = {
    fontFamily: "var(--mono)",
    fontSize: 12,
    color: "var(--red)",
    wordBreak: "break-word",
    whiteSpace: "pre-wrap",
  };

  return (
    <Card variant="red" padding="md" className={className} style={wrapStyle} role="alert">
      <div style={messageStyle}>{message}</div>
      <div style={{ display: "flex", gap: 6 }}>
        {onRetry && (
          <Button variant="ghost" size="sm" onClick={onRetry}>
            Retry
          </Button>
        )}
        <Button variant="ghost" size="sm" onClick={handleCopy}>
          Copy error
        </Button>
      </div>
    </Card>
  );
}

export { ErrorState };
export default ErrorState;
