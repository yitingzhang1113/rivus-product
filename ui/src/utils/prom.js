/**
 * Tiny Prometheus text-format parser for the Observe tab.
 *
 * The text exposition format is a series of newline-separated records:
 *
 *   # HELP <name> <help text>
 *   # TYPE <name> <type>
 *   <name>{label="val",...} <value>
 *
 * We skip HELP/TYPE comments and any other ``#``-prefixed lines, then
 * match each data line with two regexes (one for the metric name and
 * optional labels, one for the label key/value pairs). Values that are
 * ``NaN``, ``+Inf``, or ``-Inf`` are converted to ``Number.NaN`` /
 * ``Number.POSITIVE_INFINITY`` / ``Number.NEGATIVE_INFINITY`` via
 * ``Number()`` directly — JavaScript already does the right thing for
 * those tokens.
 *
 * Histogram buckets surface as parsed lines too (the metric name is
 * ``<base>_bucket`` and the labels include ``le="<upper bound>"``).
 *
 * Out of scope: histograms with native compact encoding (proto only),
 * summary quantiles (Rivus uses Histograms exclusively), exemplars.
 */

const METRIC_LINE_RE =
  /^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|NaN|\+?Inf|-Inf)(?:\s+\d+)?$/;
const LABEL_RE = /([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"/g;

/**
 * Parse a Prometheus exposition text payload.
 *
 * @param {string} text raw response body from ``GET /metrics``
 * @returns {{ samples: Array<{name: string, labels: Object, value: number}> }}
 */
export function parsePromText(text) {
  if (typeof text !== "string" || text.length === 0) {
    return { samples: [] };
  }
  const samples = [];
  for (const rawLine of text.split("\n")) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const match = METRIC_LINE_RE.exec(line);
    if (!match) continue;
    const [, name, labelBlock, rawValue] = match;
    const labels = labelBlock ? parseLabels(labelBlock) : {};
    const value = parsePromValue(rawValue);
    samples.push({ name, labels, value });
  }
  return { samples };
}

/**
 * Convert a Prometheus numeric token to a JavaScript number.
 *
 * Prometheus uses the literal tokens ``NaN``, ``+Inf``, ``Inf``,
 * ``-Inf`` for special values. ``Number("+Inf")`` returns ``NaN`` in
 * JavaScript, so we map them explicitly before falling back to
 * ``Number()`` for ordinary decimal / scientific values.
 */
function parsePromValue(raw) {
  if (raw === "NaN") return Number.NaN;
  if (raw === "+Inf" || raw === "Inf") return Number.POSITIVE_INFINITY;
  if (raw === "-Inf") return Number.NEGATIVE_INFINITY;
  return Number(raw);
}

function parseLabels(labelBlock) {
  // labelBlock looks like ``{a="b",c="d"}`` — trim the braces, then run
  // the global label regex.
  const inner = labelBlock.slice(1, -1);
  const out = {};
  let match;
  // Reset lastIndex defensively — the regex has the /g flag so
  // re-using it across calls would otherwise keep state across calls.
  LABEL_RE.lastIndex = 0;
  while ((match = LABEL_RE.exec(inner)) !== null) {
    const [, key, value] = match;
    // Un-escape the two characters Prometheus escapes: backslash and
    // double-quote. Newlines are also escaped (``\n``) but Rivus
    // metrics never carry them in labels.
    out[key] = value.replace(/\\(.)/g, "$1");
  }
  return out;
}

/**
 * Sum the values of every sample whose ``name`` matches.
 *
 * Handy for counters split across label permutations.
 *
 * @param {Array<{name: string, value: number}>} samples
 * @param {string} name
 * @returns {number}
 */
export function sumByName(samples, name) {
  if (!Array.isArray(samples)) return 0;
  let total = 0;
  for (const s of samples) {
    if (s.name !== name) continue;
    if (!Number.isFinite(s.value)) continue;
    total += s.value;
  }
  return total;
}

/**
 * Find every sample whose ``name`` matches AND whose ``labels`` contain
 * the given filter pairs.
 *
 * @param {Array<{name:string, labels:Object, value:number}>} samples
 * @param {string} name
 * @param {Object} labelFilter
 * @returns {Array<{name:string, labels:Object, value:number}>}
 */
export function pickByLabels(samples, name, labelFilter = {}) {
  if (!Array.isArray(samples)) return [];
  return samples.filter((s) => {
    if (s.name !== name) return false;
    for (const [k, v] of Object.entries(labelFilter)) {
      if (s.labels[k] !== v) return false;
    }
    return true;
  });
}

/**
 * Compute the classic Prometheus histogram_quantile from a set of
 * ``<base>_bucket{le="..."}`` samples.
 *
 * Walks the buckets in ascending ``le`` order, finds the first bucket
 * whose cumulative count exceeds ``quantile * total`` and returns its
 * upper bound. Returns ``null`` when no buckets are available or the
 * total count is zero.
 *
 * @param {Array<{labels:Object, value:number}>} bucketSamples
 * @param {number} quantile 0..1
 * @returns {number|null}
 */
export function histogramQuantile(bucketSamples, quantile) {
  if (!Array.isArray(bucketSamples) || bucketSamples.length === 0) return null;
  if (!Number.isFinite(quantile) || quantile <= 0 || quantile > 1) return null;
  // Aggregate across all label permutations — only ``le`` matters for the
  // quantile, so we sum every same-``le`` bucket across label combinations
  // (e.g. ``{method, path, status}``) before walking the buckets.
  const byLe = new Map();
  for (const s of bucketSamples) {
    const le = parseLe(s && s.labels && s.labels.le);
    if (le === null) continue;
    if (!Number.isFinite(s.value) && s.value !== Number.POSITIVE_INFINITY) continue;
    byLe.set(le, (byLe.get(le) ?? 0) + s.value);
  }
  const buckets = Array.from(byLe.entries())
    .map(([le, value]) => ({ le, value }))
    .sort((a, b) => a.le - b.le);
  if (buckets.length === 0) return null;
  const total = buckets[buckets.length - 1].value;
  if (!Number.isFinite(total) || total <= 0) return null;
  const target = quantile * total;
  for (const b of buckets) {
    if (b.value >= target) {
      return b.le;
    }
  }
  return buckets[buckets.length - 1].le;
}

function parseLe(le) {
  if (le === undefined || le === null) return null;
  if (le === "+Inf" || le === "Inf") return Number.POSITIVE_INFINITY;
  const n = Number(le);
  return Number.isFinite(n) ? n : null;
}
