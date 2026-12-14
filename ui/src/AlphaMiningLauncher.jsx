import React, { useEffect, useRef, useState } from "react";
import {
  fetchAutoresearchJob,
  fetchWorldviewDetail,
  fetchWorldviews,
  launchAutoresearch,
} from "./api";
import { Button, Card, Kicker } from "./components/atoms";

const POLL_INTERVAL_MS = 5000;

function isTerminal(status) {
  return ["complete", "completed", "failed", "error", "not_configured"].includes(status);
}

function LogTerminal({ lines, status }) {
  const preRef = useRef(null);
  useEffect(() => {
    const el = preRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines]);

  const statusColor =
    status === "failed" || status === "error"
      ? "var(--down)"
      : isTerminal(status)
        ? "var(--up)"
        : "var(--accent)";

  return (
    <Card padding="none">
      <div
        style={{
          padding: "6px 12px",
          borderBottom: "1px solid var(--line)",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          background: "var(--bg-2)",
        }}
      >
        <Kicker>Campaign Log</Kicker>
        <span className="mono" style={{ fontSize: 10, color: statusColor, fontWeight: 700 }}>
          {status}
        </span>
      </div>
      <pre
        ref={preRef}
        style={{
          margin: 0,
          padding: "8px 12px",
          fontFamily: "var(--mono)",
          fontSize: 11,
          color: "var(--ink)",
          maxHeight: 240,
          overflowY: "auto",
          whiteSpace: "pre-wrap",
          wordBreak: "break-all",
          background: "var(--bg-1)",
        }}
      >
        {lines.length === 0 ? (
          <span style={{ color: "var(--ink-3)" }}>Waiting for output…</span>
        ) : (
          lines.join("\n")
        )}
      </pre>
    </Card>
  );
}

function periodFromWorldview(wv, key) {
  const period = Array.isArray(wv?.[key]) ? wv[key] : null;
  if (!period || period.length !== 2) return ["", ""];
  return [period[0] || "", period[1] || ""];
}

const DEFAULT_CAMPAIGN_MAX_LOOPS = 25;
// This launcher has no accepted-alpha-target control, so it must supply an
// explicit value rather than rely on a server-side default: a chat/UI-initiated
// exploratory campaign succeeds once one alpha clears the acceptance gates.
const DEFAULT_ALPHA_MINING_TARGET_ACCEPTED_COUNT = 1;
// Alpha-mode campaigns must name a runner explicitly (the server refuses to
// infer local execution from missing cloud config) — this is the only
// runner the UI launcher supports today.
const CAMPAIGN_RUNNER_CLOUD_AGENT_WORKER = "cloud_agent_worker";

// Mirrors rivus.agent.alpha_launch_preflight._QUESTIONS_BY_FIELD so the form
// asks the same question the server would fall back to via the
// "needs_interview" response — collecting these up front means a
// well-filled-out submission never has to round-trip through that panel.
const LAUNCH_SPEC_FIELDS = [
  {
    key: "criteria",
    label: "Acceptance Criteria",
    placeholder:
      "What acceptance criteria should the cloud agent optimize for, such as minimum IC, " +
      "turnover limits, or correlation limits? (Loop budget and accepted-alpha target are " +
      "NOT set here — pass max_loops / target_accepted_count on launch_spec.)",
  },
  {
    key: "goal",
    label: "Goal",
    placeholder:
      "What goal should the campaign accomplish for this worldview, for example mine one " +
      "deployable alpha, compare a family, or explore a specific edge?",
  },
  {
    key: "research_direction",
    label: "Research Direction",
    placeholder:
      "What rough idea, hypothesis, paper, prior result, or reference should guide the " +
      "cloud agent?",
  },
];

function titleCaseField(field) {
  return String(field || "")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

function AlphaLaunchInterviewPanel({ preflight }) {
  const missingFields = Array.isArray(preflight?.missing_fields) ? preflight.missing_fields : [];
  const questions = Array.isArray(preflight?.questions) ? preflight.questions : [];
  const templates = Array.isArray(preflight?.templates) ? preflight.templates : [];

  return (
    <div
      data-testid="alpha-launch-interview-panel"
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 10,
        padding: "10px 12px",
        border: "1px solid color-mix(in srgb, var(--accent) 35%, var(--line))",
        borderRadius: "var(--r-sm)",
        background: "color-mix(in srgb, var(--accent) 7%, var(--bg-1))",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", gap: 10 }}>
        <Kicker>Launch Readiness</Kicker>
        <span className="mono" style={{ fontSize: 10, color: "var(--accent)", fontWeight: 700 }}>
          Needs interview
        </span>
      </div>

      {questions.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {questions.map((item) => (
            <div key={`${item.field}:${item.question}`} style={{ display: "grid", gap: 3 }}>
              <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                {titleCaseField(item.field)}
              </span>
              <span style={{ fontSize: 12, color: "var(--ink)", lineHeight: 1.45 }}>
                {item.question}
              </span>
            </div>
          ))}
        </div>
      )}

      {templates.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
            Template Suggestions
          </span>
          {templates.map((template) => (
            <div
              key={template.id || template.name}
              style={{
                display: "grid",
                gap: 3,
                padding: "7px 8px",
                border: "1px solid var(--line)",
                borderRadius: "var(--r-sm)",
                background: "var(--bg-2)",
              }}
            >
              <span style={{ fontSize: 12, color: "var(--ink)", fontWeight: 700 }}>
                {template.name || template.id}
              </span>
              {Array.isArray(template.baseline_templates) && template.baseline_templates.length > 0 && (
                <span className="muted mono" style={{ fontSize: 10, lineHeight: 1.45 }}>
                  Baselines: {template.baseline_templates.join(", ")}
                </span>
              )}
              {Array.isArray(template.failure_modes) && template.failure_modes.length > 0 && (
                <span className="muted mono" style={{ fontSize: 10, lineHeight: 1.45 }}>
                  Watch: {template.failure_modes.join(", ")}
                </span>
              )}
            </div>
          ))}
        </div>
      )}

      {missingFields.length > 0 && (
        <div className="muted mono" style={{ fontSize: 10, lineHeight: 1.5 }}>
          Needed: {missingFields.map(titleCaseField).join(" · ")}
        </div>
      )}
    </div>
  );
}

export default function AlphaMiningLauncher({ onLaunched, onViewJobs, worldviewId, autoOpen = false }) {
  const [description, setDescription] = useState("");
  const [campaignFamily, setCampaignFamily] = useState("");
  const [campaignMaxLoops, setCampaignMaxLoops] = useState(DEFAULT_CAMPAIGN_MAX_LOOPS);
  const [worldviews, setWorldviews] = useState([]);
  const [selectedWorldviewId, setSelectedWorldviewId] = useState("");
  const [isStart, setIsStart] = useState("");
  const [isEnd, setIsEnd] = useState("");
  const [oosStart, setOosStart] = useState("");
  const [oosEnd, setOosEnd] = useState("");
  const [launchSpecFields, setLaunchSpecFields] = useState({
    criteria: "",
    goal: "",
    research_direction: "",
  });
  const [showForm, setShowForm] = useState(autoOpen);
  const [launching, setLaunching] = useState(false);
  const [error, setError] = useState(null);
  const [interviewPreflight, setInterviewPreflight] = useState(null);

  const [activeJob, setActiveJob] = useState(null);
  const pollTimerRef = useRef(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, []);

  // Load worldviews when form opens. api.js busts the cache on createWorldview /
  // updateWorldview / deleteWorldview, so the list is always fresh after a write.
  useEffect(() => {
    if (!showForm) return undefined;
    let alive = true;
    fetchWorldviews()
      .then((list) => {
        if (!alive) return;
        const wvs = Array.isArray(list) ? list : [];
        setWorldviews(wvs);
        // `active` is stripped from API responses (ADR-015); default to first worldview.
        setSelectedWorldviewId((prev) => {
          // If the user already picked a worldview in the form and it differs from
          // the new prop, keep their choice. Otherwise seed from the prop (the
          // view's current filter) or fall back to the first available worldview.
          if (prev && prev !== worldviewId) return prev;
          return worldviewId || wvs[0]?.id || "";
        });
      })
      .catch(() => { console.warn("[AlphaMiningLauncher] Failed to fetch worldviews"); });
    return () => {
      alive = false;
    };
  }, [showForm, worldviewId]);

  useEffect(() => {
    if (!showForm || !selectedWorldviewId) return undefined;
    let alive = true;
    const applyWorldviewDates = (wv) => {
      const [nextIsStart, nextIsEnd] = periodFromWorldview(wv, "is_period");
      const [nextOosStart, nextOosEnd] = periodFromWorldview(wv, "oos_period");
      if (!alive) return;
      setIsStart(nextIsStart);
      setIsEnd(nextIsEnd);
      setOosStart(nextOosStart);
      setOosEnd(nextOosEnd);
    };

    const summary = worldviews.find((w) => w.id === selectedWorldviewId);
    applyWorldviewDates(summary);
    fetchWorldviewDetail(selectedWorldviewId)
      .then((detail) => applyWorldviewDates(detail))
      .catch(() => {
        if (alive && !summary) {
          setIsStart("");
          setIsEnd("");
          setOosStart("");
          setOosEnd("");
        }
      });
    return () => {
      alive = false;
    };
  }, [showForm, selectedWorldviewId, worldviews]);

  // Poll while job is running
  useEffect(() => {
    if (!activeJob || isTerminal(activeJob.status)) {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      return undefined;
    }
    if (pollTimerRef.current) return undefined;

    const tick = async () => {
      if (!mountedRef.current) return;
      try {
        const data = await fetchAutoresearchJob(activeJob.job_id);
        if (mountedRef.current) setActiveJob(data);
      } catch {
        /* ignore transient errors */
      }
    };

    pollTimerRef.current = setInterval(tick, POLL_INTERVAL_MS);
    return () => {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, [activeJob]);

  function buildLaunchPayload() {
    const payload = {
      description: description.trim() || `Autoresearch: ${campaignFamily}`,
      alpha_family: campaignFamily,
      max_loops: Number(campaignMaxLoops) || DEFAULT_CAMPAIGN_MAX_LOOPS,
      target_accepted_count: DEFAULT_ALPHA_MINING_TARGET_ACCEPTED_COUNT,
      mode: "alpha",
      runner: CAMPAIGN_RUNNER_CLOUD_AGENT_WORKER,
      worldview_id: selectedWorldviewId || null,
      is_start: isStart,
      is_end: isEnd,
      oos_start: oosStart,
      oos_end: oosEnd,
      launch_spec: {
        criteria: launchSpecFields.criteria.trim(),
        goal: launchSpecFields.goal.trim(),
        research_direction: launchSpecFields.research_direction.trim(),
      },
    };
    return payload;
  }

  async function handleLaunch() {
    if (launching) return;
    setLaunching(true);
    setError(null);
    setInterviewPreflight(null);
    try {
      const missingDates = [
        ["Insample start", isStart],
        ["Insample end", isEnd],
        ["Test start", oosStart],
        ["Test end", oosEnd],
      ]
        .filter(([, value]) => !String(value || "").trim())
        .map(([label]) => label);
      if (missingDates.length > 0) {
        throw new Error(
          `Alpha mining setup incomplete: missing ${missingDates.join(", ")} for ${selectedWorldviewId || "selected worldview"}.`,
        );
      }
      const missingLaunchSpecFields = LAUNCH_SPEC_FIELDS.filter(
        (field) => !launchSpecFields[field.key].trim(),
      ).map((field) => field.label);
      if (missingLaunchSpecFields.length > 0) {
        throw new Error(
          `Launch readiness incomplete: missing ${missingLaunchSpecFields.join(", ")}.`,
        );
      }
      const result = await launchAutoresearch(buildLaunchPayload());
      if (result?.status === "needs_interview") {
        setInterviewPreflight(result.preflight || {});
        setShowForm(true);
        return;
      }
      setActiveJob({
        job_id: result.job_id,
        status: result.status,
        logs: [],
        started_at: new Date().toISOString(),
        finished_at: null,
      });
      setShowForm(false);
      if (onLaunched && result.job_id) onLaunched(result.job_id);
    } catch (err) {
      setError(err.message);
    } finally {
      setLaunching(false);
    }
  }

  return (
    <div
      data-testid="alpha-mining-launcher"
      style={{ display: "flex", flexDirection: "column", gap: 12 }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <Kicker>Alpha Mining</Kicker>
        {onViewJobs && (
          <Button
            size="sm"
            variant="ghost"
            onClick={onViewJobs}
            data-testid="alpha-mining-view-jobs"
          >
            View Jobs →
          </Button>
        )}
      </div>

      <textarea
        value={description}
        onChange={(e) => {
          setDescription(e.target.value);
          setInterviewPreflight(null);
        }}
        placeholder="Describe what to explore — e.g. 'momentum strategies on crypto with various RSI windows'"
        rows={3}
        style={{
          width: "100%",
          background: "var(--bg-2)",
          border: "1px solid var(--line)",
          borderRadius: "var(--r-sm)",
          color: "var(--ink)",
          fontFamily: "var(--mono)",
          fontSize: 12,
          padding: "8px 10px",
          resize: "vertical",
          boxSizing: "border-box",
        }}
        disabled={launching}
      />

      {!autoOpen && (
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <Button
            size="sm"
            variant="primary"
            onClick={() => setShowForm((v) => !v)}
            disabled={launching}
            data-testid="alpha-mining-autoresearch-button"
          >
            {showForm ? "Hide settings" : "Launch campaign"}
          </Button>
        </div>
      )}

      {showForm && (
        <Card data-testid="autoresearch-campaign-form">
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <Kicker>Campaign Settings</Kicker>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                  Strategy Family
                </span>
                <input
                  type="text"
                  value={campaignFamily}
                  onChange={(e) => setCampaignFamily(e.target.value)}
                  placeholder="e.g. momentum, rsi, ema"
                  style={{
                    background: "var(--bg-2)",
                    border: "1px solid var(--line)",
                    borderRadius: "var(--r-sm)",
                    color: "var(--ink)",
                    fontFamily: "var(--mono)",
                    fontSize: 12,
                    padding: "5px 8px",
                  }}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                  Max Loops
                </span>
                <input
                  type="number"
                  value={campaignMaxLoops}
                  onChange={(e) => setCampaignMaxLoops(Number(e.target.value))}
                  min={1}
                  max={100}
                  style={{
                    background: "var(--bg-2)",
                    border: "1px solid var(--line)",
                    borderRadius: "var(--r-sm)",
                    color: "var(--ink)",
                    fontFamily: "var(--mono)",
                    fontSize: 12,
                    padding: "5px 8px",
                  }}
                />
              </label>
            </div>

            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                Worldview
              </span>
              {worldviews.length === 0 ? (
                <span className="mono muted" style={{ fontSize: 11 }}>
                  No worldviews — create one under Worldviews
                </span>
              ) : (
                <select
                  value={selectedWorldviewId}
                  onChange={(e) => setSelectedWorldviewId(e.target.value)}
                  style={{
                    background: "var(--bg-2)",
                    border: "1px solid var(--line)",
                    borderRadius: "var(--r-sm)",
                    color: "var(--ink)",
                    fontFamily: "var(--mono)",
                    fontSize: 12,
                    padding: "5px 8px",
                  }}
                >
                  {worldviews.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.name || w.id}
                      {w.active ? " · active" : ""}
                    </option>
                  ))}
                </select>
              )}
            </label>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                  Insample Start
                </span>
                <input
                  type="date"
                  value={isStart}
                  onChange={(e) => setIsStart(e.target.value)}
                  disabled={launching}
                  style={{
                    background: "var(--bg-2)",
                    border: "1px solid var(--line)",
                    borderRadius: "var(--r-sm)",
                    color: "var(--ink)",
                    fontFamily: "var(--mono)",
                    fontSize: 12,
                    padding: "5px 8px",
                  }}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                  Insample End
                </span>
                <input
                  type="date"
                  value={isEnd}
                  onChange={(e) => setIsEnd(e.target.value)}
                  disabled={launching}
                  style={{
                    background: "var(--bg-2)",
                    border: "1px solid var(--line)",
                    borderRadius: "var(--r-sm)",
                    color: "var(--ink)",
                    fontFamily: "var(--mono)",
                    fontSize: 12,
                    padding: "5px 8px",
                  }}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                  Test Start
                </span>
                <input
                  type="date"
                  value={oosStart}
                  onChange={(e) => setOosStart(e.target.value)}
                  disabled={launching}
                  style={{
                    background: "var(--bg-2)",
                    border: "1px solid var(--line)",
                    borderRadius: "var(--r-sm)",
                    color: "var(--ink)",
                    fontFamily: "var(--mono)",
                    fontSize: 12,
                    padding: "5px 8px",
                  }}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                  Test End
                </span>
                <input
                  type="date"
                  value={oosEnd}
                  onChange={(e) => setOosEnd(e.target.value)}
                  disabled={launching}
                  style={{
                    background: "var(--bg-2)",
                    border: "1px solid var(--line)",
                    borderRadius: "var(--r-sm)",
                    color: "var(--ink)",
                    fontFamily: "var(--mono)",
                    fontSize: 12,
                    padding: "5px 8px",
                  }}
                />
              </label>
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {LAUNCH_SPEC_FIELDS.map((field) => (
                <label key={field.key} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <span className="mono muted" style={{ fontSize: 10, textTransform: "uppercase" }}>
                    {field.label}
                  </span>
                  <textarea
                    value={launchSpecFields[field.key]}
                    onChange={(e) => {
                      const { value } = e.target;
                      setLaunchSpecFields((prev) => ({ ...prev, [field.key]: value }));
                      setInterviewPreflight(null);
                    }}
                    placeholder={field.placeholder}
                    rows={2}
                    disabled={launching}
                    data-testid={`autoresearch-launch-spec-${field.key}`}
                    style={{
                      width: "100%",
                      background: "var(--bg-2)",
                      border: "1px solid var(--line)",
                      borderRadius: "var(--r-sm)",
                      color: "var(--ink)",
                      fontFamily: "var(--mono)",
                      fontSize: 11,
                      padding: "6px 8px",
                      resize: "vertical",
                      boxSizing: "border-box",
                    }}
                  />
                </label>
              ))}
            </div>

            {interviewPreflight && (
              <AlphaLaunchInterviewPanel preflight={interviewPreflight} />
            )}

            {error && (
              <div
                style={{
                  fontFamily: "var(--mono)",
                  fontSize: 11,
                  color: "var(--down)",
                  padding: "6px 8px",
                  border: "1px solid color-mix(in srgb, var(--down) 35%, transparent)",
                  borderRadius: "var(--r-sm)",
                }}
              >
                {error}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <Button size="sm" variant="ghost" onClick={() => setShowForm(false)}>
                Cancel
              </Button>
              <Button
                size="sm"
                variant="primary"
                onClick={handleLaunch}
                disabled={launching}
                data-testid="autoresearch-campaign-launch-button"
              >
                {launching ? "Launching…" : "Start Campaign"}
              </Button>
            </div>
          </div>
        </Card>
      )}

      {activeJob && (
        <div data-testid="autoresearch-log-panel">
          {activeJob.status === "not_configured" ? (
            <div
              style={{
                padding: "10px 12px",
                border: "1px solid var(--line)",
                borderRadius: "var(--r-sm)",
                background: "var(--bg-1)",
                fontFamily: "var(--mono)",
                fontSize: 12,
                color: "var(--ink-3)",
              }}
            >
              <div style={{ fontWeight: 700, marginBottom: 4, color: "var(--ink)" }}>
                Alpha mining not configured
              </div>
              {activeJob.logs.map((line, i) => (
                <div key={i} style={{ fontSize: 11 }}>
                  {line}
                </div>
              ))}
            </div>
          ) : (
            <LogTerminal lines={activeJob.logs || []} status={activeJob.status} />
          )}
        </div>
      )}

      <p className="muted mono" style={{ fontSize: 11, lineHeight: 1.6, margin: 0 }}>
        Once launched, the campaign runs in the background. Progress is tracked on the
        Campaigns tab.
      </p>
    </div>
  );
}
