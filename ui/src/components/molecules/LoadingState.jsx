import React from "react";

/**
 * LoadingState — skeleton-grid placeholder rendered while data loads.
 *
 * Cells use the `skeleton-pulse` keyframe (defined in `index.css`) so the
 * shimmer is consistent across views. Widths cycle through 80/60/90/70 % to
 * read like a natural data table rather than a hard rectangle grid.
 *
 * @param {{
 *   rows?: number,
 *   cols?: number,
 *   rowGap?: number,
 *   colGap?: number,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
const WIDTH_CYCLE = ["80%", "60%", "90%", "70%"];

function LoadingState({
  rows = 4,
  cols = 3,
  rowGap = 10,
  colGap = 12,
  className = "",
  style,
}) {
  const gridStyle = {
    display: "grid",
    gridTemplateColumns: `repeat(${cols}, 1fr)`,
    rowGap,
    columnGap: colGap,
    width: "100%",
    ...style,
  };

  const cellStyle = {
    background: "var(--stroke-ghost)",
    borderRadius: 4,
    height: 14,
    animation: "skeleton-pulse 1.5s infinite",
  };

  const cells = [];
  for (let r = 0; r < rows; r += 1) {
    for (let c = 0; c < cols; c += 1) {
      const w = WIDTH_CYCLE[(r + c) % WIDTH_CYCLE.length];
      cells.push(
        <div
          key={`${r}-${c}`}
          aria-hidden="true"
          style={{ ...cellStyle, width: w }}
        />,
      );
    }
  }

  return (
    <div
      className={className}
      style={gridStyle}
      role="status"
      aria-label="loading"
    >
      {cells}
    </div>
  );
}

export { LoadingState };
export default LoadingState;
