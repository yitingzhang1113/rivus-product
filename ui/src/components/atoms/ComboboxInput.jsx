import React, { useMemo } from "react";
import {
  Button as AriaButton,
  ComboBox as AriaComboBox,
  Input as AriaInput,
  ListBox,
  ListBoxItem,
  Popover,
} from "react-aria-components";

const EMPTY_OPTIONS = [];

function optionText(option) {
  return `${option.label || ""} ${option.value || ""} ${option.provider || ""}`.trim();
}

function findSelectedKey(options, value) {
  return options.some((option) => option.value === value) ? value : null;
}

function filterOptions(options, value) {
  const query = value.trim().toLowerCase();
  if (!query) return options;
  if (options.some((option) => option.value.toLowerCase() === query)) return options;
  return options.filter((option) => option.textValue.toLowerCase().includes(query));
}

function ComboboxInput({
  value = "",
  onChange,
  options = EMPTY_OPTIONS,
  disabled = false,
  placeholder = "",
  "aria-label": ariaLabel,
  id,
  mono = false,
  style,
  ...rest
}) {
  const selectedKey = useMemo(() => findSelectedKey(options, value), [options, value]);
  const inputFont = mono
    ? { fontFamily: "var(--mono)", fontSize: 11 }
    : { fontFamily: "var(--sans)", fontSize: 12, fontWeight: 450 };

  const normalizedOptions = useMemo(
    () =>
      options.map((option) => ({
        ...option,
        id: option.value,
        textValue: optionText(option),
      })),
    [options],
  );
  const filteredOptions = useMemo(
    () => filterOptions(normalizedOptions, value),
    [normalizedOptions, value],
  );

  const emitChange = (nextValue) => {
    if (onChange) onChange(nextValue);
  };

  return (
    <AriaComboBox
      id={id}
      aria-label={ariaLabel}
      allowsCustomValue
      inputValue={value}
      isDisabled={disabled}
      items={filteredOptions}
      menuTrigger="focus"
      selectedKey={selectedKey}
      onInputChange={emitChange}
      onSelectionChange={(key) => {
        if (key === null) return;
        emitChange(String(key));
      }}
      style={{ position: "relative", width: "100%", ...style }}
      {...rest}
    >
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(0, 1fr) 30px",
          alignItems: "stretch",
          width: "100%",
          minHeight: 36,
          border: "1px solid var(--stroke-ghost)",
          borderRadius: 5,
          background: "var(--bg-2)",
          overflow: "hidden",
        }}
      >
        <AriaInput
          className="rivus-atom-combobox-input"
          placeholder={placeholder}
          style={{
            minWidth: 0,
            border: 0,
            outline: "none",
            background: "transparent",
            color: "var(--ink)",
            padding: "6px 10px",
            ...inputFont,
          }}
        />
        <AriaButton
          aria-label="Show model options"
          style={{
            border: 0,
            borderLeft: "1px solid var(--stroke-ghost)",
            background: "color-mix(in srgb, var(--bg-3) 74%, transparent)",
            color: "var(--ink-2)",
            cursor: disabled ? "not-allowed" : "pointer",
            fontSize: 12,
            lineHeight: 1,
          }}
        >
          v
        </AriaButton>
      </div>
      <Popover
        className="rivus-atom-combobox-popover"
        offset={4}
        style={{
          minWidth: "var(--trigger-width)",
          maxHeight: 260,
          overflow: "auto",
          border: "1px solid var(--stroke-dim)",
          borderRadius: 5,
          background: "var(--bg-2)",
          boxShadow: "0 14px 38px rgba(0, 0, 0, 0.42)",
          zIndex: 1000,
        }}
      >
        <ListBox
          className="rivus-atom-combobox-list"
          renderEmptyState={() => (
            <div
              style={{
                padding: "9px 10px",
                color: "var(--ink-3)",
                fontSize: 12,
              }}
            >
              No matching models
            </div>
          )}
          style={{
            outline: "none",
            padding: 4,
          }}
        >
          {(option) => (
            <ListBoxItem
              id={option.value}
              textValue={option.textValue}
              className="rivus-atom-combobox-option"
              style={({ isFocused, isSelected }) => ({
                display: "grid",
                gap: 2,
                padding: "7px 8px",
                borderRadius: 4,
                background: isFocused
                  ? "color-mix(in srgb, var(--accent) 16%, transparent)"
                  : isSelected
                    ? "color-mix(in srgb, var(--accent) 10%, transparent)"
                    : "transparent",
                color: "var(--ink)",
                cursor: "pointer",
                outline: "none",
              })}
            >
              <span style={{ fontSize: 12, fontWeight: 650 }}>{option.label}</span>
              <span style={{ color: "var(--ink-3)", fontFamily: "var(--mono)", fontSize: 11 }}>
                {option.value}
              </span>
            </ListBoxItem>
          )}
        </ListBox>
      </Popover>
    </AriaComboBox>
  );
}

export { ComboboxInput };
export default ComboboxInput;
