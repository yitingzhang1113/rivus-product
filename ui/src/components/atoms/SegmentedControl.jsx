import React from "react";

/**
 * SegmentedControl — bordered inline group of mutually-exclusive options.
 *
 * @param {{
 *   options?: Array<string | {value: string, label: string}>,
 *   value?: string,
 *   onChange?: (value: string) => void,
 *   className?: string,
 *   style?: React.CSSProperties,
 * }} props
 */
function SegmentedControl({ options = [], value, onChange, className = "", style, ...rest }) {
  return (
    <div className={`seg ${className}`.trim()} style={style} role="group" {...rest}>
      {options.map((o) => {
        const val = typeof o === "string" ? o : o.value;
        const label = typeof o === "string" ? o : o.label;
        return (
          <button
            key={val}
            type="button"
            aria-pressed={val === value}
            className={val === value ? "active" : ""}
            onClick={() => onChange && onChange(val)}
          >
            {label}
          </button>
        );
      })}
    </div>
  );
}

export { SegmentedControl };
export default SegmentedControl;
