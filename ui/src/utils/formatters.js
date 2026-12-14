// Shared number / percent formatters used across strategy views.

// Format a number to 2 decimal places. Returns "—" for null/undefined/non-finite.
export function fmtNum(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
  return Number(v).toFixed(2);
}

// Percent formatter with sign — accepts a decimal fraction (0.0123 -> "+1.23%").
export function fmtPct(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
  const pct = Number(v) * 100;
  const sign = pct > 0 ? "+" : "";
  return `${sign}${pct.toFixed(2)}%`;
}

// String-tolerant numeric coercion — strips a leading "+" and trailing "%" so
// values already rendered as display strings (e.g. "N/A", "+1.2%") can be
// re-parsed for sorting/formatting. NaN for anything non-numeric.
export function parseNumericLike(v) {
  if (v == null || v === "N/A" || v === "") return NaN;
  if (typeof v === "number") return v;
  const s = String(v).trim().replace("+", "").replace("%", "");
  const n = parseFloat(s);
  return Number.isNaN(n) ? NaN : n;
}

// Like fmtNum but string-tolerant (parseNumericLike) with a configurable digit count.
export function fmtLike(v, digits = 2) {
  const n = parseNumericLike(v);
  if (!Number.isFinite(n)) return "—";
  return n.toFixed(digits);
}

// Percent formatter for values that are already percentages (not fractions).
export function fmtPctLike(v, digits = 1) {
  const n = parseNumericLike(v);
  if (!Number.isFinite(n)) return "—";
  return `${n.toFixed(digits)}%`;
}

// Signed percent formatter for values that are already percentages (not fractions).
export function fmtSignedPctLike(v, digits = 2) {
  const n = parseNumericLike(v);
  if (!Number.isFinite(n)) return "—";
  return `${n > 0 ? "+" : ""}${n.toFixed(digits)}%`;
}
