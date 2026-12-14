import { describe, it, expect } from "vitest";
import {
  histogramQuantile,
  parsePromText,
  pickByLabels,
  sumByName,
} from "./prom.js";

const SAMPLE_BODY = `# HELP rivus_chat_messages_total Chat message lifecycle counts.
# TYPE rivus_chat_messages_total counter
rivus_chat_messages_total{status="received"} 12
rivus_chat_messages_total{status="ok"} 11
rivus_chat_messages_total{status="error"} 1

# HELP rivus_ws_connections_active Active connections by endpoint.
# TYPE rivus_ws_connections_active gauge
rivus_ws_connections_active{endpoint="chat"} 2
rivus_ws_connections_active{endpoint="pnl"} 0

# HELP rivus_chat_response_chars Chat response size distribution.
# TYPE rivus_chat_response_chars histogram
rivus_chat_response_chars_bucket{le="10"} 0
rivus_chat_response_chars_bucket{le="50"} 1
rivus_chat_response_chars_bucket{le="200"} 4
rivus_chat_response_chars_bucket{le="500"} 7
rivus_chat_response_chars_bucket{le="1000"} 10
rivus_chat_response_chars_bucket{le="+Inf"} 12
rivus_chat_response_chars_sum 4321
rivus_chat_response_chars_count 12

# HELP nan_value A metric that returned NaN
# TYPE nan_value gauge
nan_value NaN
plus_inf_value +Inf
neg_inf_value -Inf

# A naked comment line that is not HELP/TYPE
empty_label_metric{} 7
escaped_label{name="quote\\"inside"} 1
`;

describe("parsePromText", () => {
  it("parses simple counters with labels", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    const ok = samples.find(
      (s) =>
        s.name === "rivus_chat_messages_total" &&
        s.labels.status === "ok"
    );
    expect(ok).toBeDefined();
    expect(ok.value).toBe(11);
  });

  it("parses gauges and skips HELP/TYPE/blank lines", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    const chat = samples.find(
      (s) =>
        s.name === "rivus_ws_connections_active" &&
        s.labels.endpoint === "chat"
    );
    expect(chat).toBeDefined();
    expect(chat.value).toBe(2);
  });

  it("parses histogram bucket lines and sum/count", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    const buckets = samples.filter(
      (s) => s.name === "rivus_chat_response_chars_bucket"
    );
    expect(buckets.length).toBe(6);
    const sum = samples.find((s) => s.name === "rivus_chat_response_chars_sum");
    expect(sum).toBeDefined();
    expect(sum.value).toBe(4321);
    const count = samples.find(
      (s) => s.name === "rivus_chat_response_chars_count"
    );
    expect(count).toBeDefined();
    expect(count.value).toBe(12);
  });

  it("converts NaN / +Inf / -Inf to JS equivalents", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    const nan = samples.find((s) => s.name === "nan_value");
    expect(nan).toBeDefined();
    expect(Number.isNaN(nan.value)).toBe(true);
    const pInf = samples.find((s) => s.name === "plus_inf_value");
    expect(pInf.value).toBe(Number.POSITIVE_INFINITY);
    const nInf = samples.find((s) => s.name === "neg_inf_value");
    expect(nInf.value).toBe(Number.NEGATIVE_INFINITY);
  });

  it("returns an empty samples array for empty input", () => {
    expect(parsePromText("")).toEqual({ samples: [] });
    expect(parsePromText(null)).toEqual({ samples: [] });
  });

  it("parses empty-label braces and unescapes label values", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    const empty = samples.find((s) => s.name === "empty_label_metric");
    expect(empty.value).toBe(7);
    expect(empty.labels).toEqual({});

    const escaped = samples.find((s) => s.name === "escaped_label");
    expect(escaped.labels.name).toBe('quote"inside');
  });

  it("parses scientific notation with negative and positive exponents", () => {
    // The original character-class regex allowed ``+`` but not ``-`` as an
    // exponent sign, so ``1.5e-10`` was silently dropped. These cases pin the
    // fix in place.
    const body = [
      "neg_exp_metric 1.5e-10",
      "pos_exp_metric 2.3e+5",
      "neg_value_metric -4.2e-3",
    ].join("\n");
    const { samples } = parsePromText(body);
    const neg = samples.find((s) => s.name === "neg_exp_metric");
    expect(neg).toBeDefined();
    expect(neg.value).toBeCloseTo(1.5e-10, 20);
    const pos = samples.find((s) => s.name === "pos_exp_metric");
    expect(pos).toBeDefined();
    expect(pos.value).toBe(2.3e5);
    const negValue = samples.find((s) => s.name === "neg_value_metric");
    expect(negValue).toBeDefined();
    expect(negValue.value).toBeCloseTo(-4.2e-3, 12);
  });
});

describe("sumByName", () => {
  it("sums every sample of the given name", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    // 12 + 11 + 1 = 24
    expect(sumByName(samples, "rivus_chat_messages_total")).toBe(24);
  });

  it("returns 0 when name is missing", () => {
    expect(sumByName([], "anything")).toBe(0);
    expect(sumByName(null, "anything")).toBe(0);
  });
});

describe("pickByLabels", () => {
  it("filters by name + label values", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    const got = pickByLabels(samples, "rivus_chat_messages_total", {
      status: "error",
    });
    expect(got.length).toBe(1);
    expect(got[0].value).toBe(1);
  });

  it("returns empty when filter does not match", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    expect(
      pickByLabels(samples, "rivus_chat_messages_total", { status: "ghost" })
    ).toEqual([]);
  });
});

describe("histogramQuantile", () => {
  it("computes p95 over histogram buckets", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    const buckets = pickByLabels(samples, "rivus_chat_response_chars_bucket");
    // total = 12, 0.95 * 12 = 11.4 — first bucket with cumulative >= 11.4
    // is +Inf (12), but the next-below bucket (1000) only has 10. So p95
    // resolves to +Inf which is the recommended Prometheus answer when
    // the quantile falls in the tail bucket.
    const q = histogramQuantile(buckets, 0.95);
    expect(q).toBe(Number.POSITIVE_INFINITY);
  });

  it("returns null on empty input or invalid quantile", () => {
    expect(histogramQuantile([], 0.5)).toBeNull();
    expect(histogramQuantile(null, 0.5)).toBeNull();
    expect(histogramQuantile([{ labels: { le: "1" }, value: 1 }], 0)).toBeNull();
    expect(histogramQuantile([{ labels: { le: "1" }, value: 1 }], 1.5)).toBeNull();
  });

  it("resolves a mid-quantile to its bucket upper bound", () => {
    const { samples } = parsePromText(SAMPLE_BODY);
    const buckets = pickByLabels(samples, "rivus_chat_response_chars_bucket");
    // 0.5 * 12 = 6 → first bucket whose cumulative >= 6 is le=500 (7).
    const q = histogramQuantile(buckets, 0.5);
    expect(q).toBe(500);
  });

  it("aggregates buckets by le across multiple label permutations", () => {
    // ``http_request_duration_seconds_bucket`` has samples per
    // ``{method, path, status, le}`` — buckets with the same ``le`` must
    // be summed across all label combinations before the quantile walk.
    const buckets = [
      // GET /a — total = 10
      { labels: { method: "GET", path: "/a", le: "0.1" }, value: 2 },
      { labels: { method: "GET", path: "/a", le: "0.5" }, value: 6 },
      { labels: { method: "GET", path: "/a", le: "1" }, value: 9 },
      { labels: { method: "GET", path: "/a", le: "+Inf" }, value: 10 },
      // POST /b — total = 10
      { labels: { method: "POST", path: "/b", le: "0.1" }, value: 1 },
      { labels: { method: "POST", path: "/b", le: "0.5" }, value: 3 },
      { labels: { method: "POST", path: "/b", le: "1" }, value: 8 },
      { labels: { method: "POST", path: "/b", le: "+Inf" }, value: 10 },
    ];
    // Aggregated cumulative counts by le:
    //   0.1 → 3, 0.5 → 9, 1 → 17, +Inf → 20.
    // p50 target = 10 → first bucket whose cumulative >= 10 is ``le=1``.
    expect(histogramQuantile(buckets, 0.5)).toBe(1);
    // p95 target = 19 → first bucket whose cumulative >= 19 is ``+Inf``.
    expect(histogramQuantile(buckets, 0.95)).toBe(Number.POSITIVE_INFINITY);
    // p25 target = 5 → first bucket whose cumulative >= 5 is ``le=0.5``.
    expect(histogramQuantile(buckets, 0.25)).toBe(0.5);
  });
});
