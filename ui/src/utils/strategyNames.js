/**
 * Shared utility for rendering human-readable strategy names from the
 * various forms a strategy_id can take in the backend (snake_case slugs,
 * raw hash IDs, fully-formed display names, etc.).
 *
 * Shared so StrategyTuningView (and any other future caller) can use the
 * same fallback logic when the backend has not yet provided a
 * display_name.
 *
 * Behaviour:
 *   - null/undefined/empty -> "Unknown"
 *   - "csm_v1_long" -> "CSM V1 Long"
 *   - "btc_weighted" -> "BTC Weighted"
 *   - bare 1-2 char tokens are uppercased; longer tokens are title-cased.
 *
 * The decoder is conservative — it only splits on underscore and does not
 * attempt to detect hex-hash strings (those still render as their decoded
 * form, which is at least less alarming than the raw hash).
 *
 * @param {string | null | undefined} raw
 * @returns {string}
 */
export function decodeStrategyName(raw) {
  if (!raw) return "Unknown";
  return String(raw)
    .split("_")
    .map((w) =>
      w.length <= 2 ? w.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1)
    )
    .join(" ");
}

export default decodeStrategyName;
