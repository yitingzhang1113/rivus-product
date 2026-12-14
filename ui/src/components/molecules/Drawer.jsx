import React, { useCallback, useEffect, useRef, useState } from "react";

/**
 * Drawer — right-slide panel with a darkening overlay.
 *
 * When `draggable` is true the overlay is omitted and the panel can be
 * repositioned by dragging its header. The panel floats at a fixed size
 * so users can still interact with the content underneath.
 *
 * @param {{
 *   open: boolean,
 *   onClose: () => void,
 *   width?: number,
 *   title?: React.ReactNode,
 *   children?: React.ReactNode,
 *   draggable?: boolean,
 * }} props
 */
function Drawer({ open, onClose, width = 560, title, children, draggable = false }) {
  // Close on Escape.
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape" && onClose) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  // Draggable state: offset from the default right-edge position.
  const [pos, setPos] = useState({ x: 0, y: 0 });
  const dragging = useRef(false);
  const dragStart = useRef({ mx: 0, my: 0, px: 0, py: 0 });

  const onHeaderMouseDown = useCallback(
    (e) => {
      if (!draggable) return;
      e.preventDefault();
      dragging.current = true;
      dragStart.current = { mx: e.clientX, my: e.clientY, px: pos.x, py: pos.y };
    },
    [draggable, pos]
  );

  useEffect(() => {
    if (!draggable) return;
    const onMove = (e) => {
      if (!dragging.current) return;
      const rawX = dragStart.current.px + (e.clientX - dragStart.current.mx);
      const rawY = dragStart.current.py + (e.clientY - dragStart.current.my);
      // Clamp so the header stays within the viewport (min 40px visible on each side).
      const panelWidth = Math.min(width, window.innerWidth * 0.95);
      const minX = -(window.innerWidth - panelWidth - 40);
      const maxX = window.innerWidth - 40;
      const minY = -20;
      const maxY = window.innerHeight - 60;
      setPos({
        x: Math.max(minX, Math.min(maxX, rawX)),
        y: Math.max(minY, Math.min(maxY, rawY)),
      });
    };
    const onUp = () => {
      dragging.current = false;
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
    return () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
    };
  }, [draggable]);

  // Reset position when the drawer closes.
  useEffect(() => {
    if (!open) setPos({ x: 0, y: 0 });
  }, [open]);

  if (!open) return null;

  const overlayStyle = {
    position: "fixed",
    inset: 0,
    background: "rgba(0,0,0,0.5)",
    zIndex: 200,
    animation: "fade-in 0.18s ease-out",
  };

  const panelStyle = draggable
    ? {
        position: "fixed",
        top: 20,
        right: 0,
        width,
        maxWidth: "95vw",
        height: "min(90vh, 700px)",
        background: "var(--bg-2)",
        border: "1px solid var(--stroke-ghost)",
        borderRadius: 6,
        zIndex: 201,
        display: "flex",
        flexDirection: "column",
        boxShadow: "var(--shadow-lg)",
        transform: `translate(${pos.x}px, ${pos.y}px)`,
      }
    : {
        position: "fixed",
        top: 0,
        right: 0,
        bottom: 0,
        width,
        maxWidth: "95vw",
        background: "var(--bg-2)",
        borderLeft: "1px solid var(--stroke-ghost)",
        zIndex: 201,
        display: "flex",
        flexDirection: "column",
        boxShadow: "var(--shadow-lg)",
        transition: "transform var(--duration-normal)",
        transform: "translateX(0)",
      };

  const headerStyle = {
    display: "flex",
    alignItems: "center",
    padding: "16px 20px",
    borderBottom: "1px solid var(--stroke-ghost)",
    flexShrink: 0,
    gap: 8,
    cursor: draggable ? "grab" : "default",
    userSelect: draggable ? "none" : undefined,
  };

  const titleStyle = {
    fontFamily: "var(--sans)",
    fontSize: 14,
    fontWeight: 600,
    color: "var(--ink)",
    flex: 1,
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
  };

  const closeBtnStyle = {
    background: "transparent",
    border: "1px solid var(--stroke-ghost)",
    color: "var(--ink-dim)",
    width: 28,
    height: 28,
    borderRadius: 4,
    cursor: "pointer",
    fontSize: 14,
    lineHeight: 1,
    padding: 0,
    fontFamily: "var(--sans)",
  };

  const bodyStyle = {
    padding: 20,
    overflowY: "auto",
    flex: 1,
    minHeight: 0,
  };

  return (
    <>
      {!draggable && (
        <div style={overlayStyle} onClick={onClose} aria-hidden="true" />
      )}
      <aside
        role="dialog"
        aria-label={typeof title === "string" ? title : "drawer"}
        style={panelStyle}
      >
        <div style={headerStyle} onMouseDown={onHeaderMouseDown}>
          <div style={titleStyle}>{title}</div>
          <button
            type="button"
            aria-label="close"
            onClick={onClose}
            style={closeBtnStyle}
          >
            ×
          </button>
        </div>
        <div style={bodyStyle}>{children}</div>
      </aside>
    </>
  );
}

export { Drawer };
export default Drawer;
