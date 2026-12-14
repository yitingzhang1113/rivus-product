import React from "react";

/**
 * Tabs — underline tab bar. Controlled: pass `tabs`, `value`, and `onChange`.
 *
 * @param {{
 *   tabs?: Array<string | {id: string, label: string, count?: number, ariaLabel?: string}>,
 *   value?: string,
 *   onChange?: (id: string) => void,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function Tabs({ tabs = [], value, onChange, className = "", style, ...rest }) {
  return (
    <div className={`tabs ${className}`.trim()} style={style} role="tablist" {...rest}>
      {tabs.map((t) => {
        const id = typeof t === "string" ? t : t.id;
        const label = typeof t === "string" ? t : t.label;
        const count = typeof t === "string" ? undefined : t.count;
        const ariaLabel = typeof t === "string" ? undefined : t.ariaLabel;
        return (
          <button
            key={id}
            type="button"
            role="tab"
            aria-label={ariaLabel}
            aria-selected={id === value}
            className={`tab ${id === value ? "active" : ""}`.trim()}
            onClick={() => onChange && onChange(id)}
          >
            {label}
            {count != null && <span className="tab-count">{count}</span>}
          </button>
        );
      })}
    </div>
  );
}

export { Tabs };
export default Tabs;
