import React, { useCallback, useMemo, useRef, useState } from "react";
import {
  Group as PanelGroup,
  Panel,
  Separator as PanelResizeHandle,
} from "react-resizable-panels";
import { getStorageItem, setStorageItem } from "../../safeStorage";

const DEFAULT_COLLAPSED_SIZE = 48;
const DEFAULT_MIN_SIZE = 176;
const DEFAULT_MAX_SIZE = 400;
const DEFAULT_SIZE = 220;
const DEFAULT_MAIN_MIN_SIZE = 320;

function readStoredNumber(key, fallback, min, max) {
  const value = Number(getStorageItem(key));
  if (!Number.isFinite(value) || value < min || value > max) return fallback;
  return value;
}

function ResizableSidebarLayout({
  children,
  className = "",
  collapsedSize = DEFAULT_COLLAPSED_SIZE,
  defaultSize = DEFAULT_SIZE,
  maxSize = DEFAULT_MAX_SIZE,
  minSize = DEFAULT_MIN_SIZE,
  mainMinSize = DEFAULT_MAIN_MIN_SIZE,
  sidebar,
  storageKey,
}) {
  if (!storageKey) {
    throw new Error("ResizableSidebarLayout requires a storageKey.");
  }

  const panelRef = useRef(null);
  const widthStorageKey = `${storageKey}:width`;
  const collapsedStorageKey = `${storageKey}:collapsed`;
  const [collapsed, setCollapsed] = useState(
    () => getStorageItem(collapsedStorageKey) === "1",
  );
  const [initialSize] = useState(() =>
    readStoredNumber(widthStorageKey, defaultSize, minSize, maxSize),
  );
  const lastExpandedSizeRef = useRef(initialSize);

  const toggleCollapsed = useCallback(() => {
    setCollapsed((current) => {
      const next = !current;
      setStorageItem(collapsedStorageKey, next ? "1" : "0");
      if (next) {
        panelRef.current?.collapse();
      } else {
        const restoreSize = lastExpandedSizeRef.current;
        panelRef.current?.expand();
        requestAnimationFrame(() => {
          panelRef.current?.resize(restoreSize);
        });
      }
      return next;
    });
  }, [collapsedStorageKey]);

  const sidebarContent = useMemo(
    () =>
      typeof sidebar === "function"
        ? sidebar({ collapsed, toggleCollapsed })
        : sidebar,
    [collapsed, sidebar, toggleCollapsed],
  );

  const layoutClassName = ["resizable-sidebar-layout", className]
    .filter(Boolean)
    .join(" ");

  return (
    <PanelGroup
      className={layoutClassName}
      id={`${storageKey}-group`}
      orientation="horizontal"
      resizeTargetMinimumSize={{ coarse: 36, fine: 18 }}
    >
      <Panel
        className="resizable-sidebar-panel"
        collapsedSize={collapsedSize}
        collapsible
        defaultSize={collapsed ? collapsedSize : initialSize}
        groupResizeBehavior="preserve-pixel-size"
        id={`${storageKey}-sidebar`}
        maxSize={maxSize}
        minSize={minSize}
        onResize={(size) => {
          const nextCollapsed = size.inPixels <= collapsedSize + 1;
          setCollapsed(nextCollapsed);
          setStorageItem(collapsedStorageKey, nextCollapsed ? "1" : "0");
          if (!nextCollapsed && size.inPixels >= minSize) {
            const nextSize = Math.round(size.inPixels);
            lastExpandedSizeRef.current = nextSize;
            setStorageItem(widthStorageKey, String(nextSize));
          }
        }}
        panelRef={panelRef}
      >
        {sidebarContent}
      </Panel>
      <PanelResizeHandle
        aria-label="Resize main sidebar"
        className="sidebar-resize-handle"
        id={`${storageKey}-resize-handle`}
      />
      <Panel
        className="resizable-main-panel"
        id={`${storageKey}-main`}
        minSize={mainMinSize}
      >
        {children}
      </Panel>
    </PanelGroup>
  );
}

export default ResizableSidebarLayout;
