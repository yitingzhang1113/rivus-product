/**
 * MLTrainingView — Active Runs section tests.
 *
 * Covers the Active Runs section added to mirror PortfolioOptimizerView's
 * runLog experience.  When any job is in queued/training/evaluating state,
 * a prominent section appears above the main DataTable with one card per
 * active run.  Clicking a card expands an inline log panel that polls
 * ``GET /api/ml/jobs/{id}`` every 3s and slices new lines from the returned
 * ``logs`` array using a client-side cursor.
 *
 * The tests mock ``global.fetch`` to canned responses for:
 *   • ``/api/ml/jobs`` (list)   → ``{jobs: [...]}``
 *   • ``/api/ml/jobs/{id}``     → single job dict (includes ``logs: string[]``)
 *
 * The component uses ``react-router-dom``'s ``useNavigate``; tests wrap the
 * render in a ``MemoryRouter``.
 */

import React from "react";
import {
  render,
  screen,
  fireEvent,
  waitFor,
  cleanup,
  act,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import MLTrainingView from "./MLTrainingView.jsx";

// ── Fixtures ─────────────────────────────────────────────────────────────────
const COMPLETE_JOB = {
  job_id: "job-complete-1",
  name: "complete-run",
  status: "complete",
  started_at: "2025-01-01T10:00:00Z",
  label_type: "cs_rank",
  is_sharpe: 1.2,
  oos_sharpe: 0.9,
};

const RUNNING_JOB = {
  job_id: "job-running-1",
  name: "running-run",
  status: "training",
  started_at: "2025-01-01T11:00:00Z",
  label_type: "cs_rank",
  current_fold: 2,
  total_folds: 5,
};

const QUEUED_JOB = {
  job_id: "job-queued-1",
  name: "queued-run",
  status: "queued",
  started_at: "2025-01-01T11:30:00Z",
  label_type: "raw_return",
};

const ML_RESEARCH_REGISTRY = {
  hypotheses: [
    {
      id: "ml-exp-1",
      job_id: "ml-exp-1",
      campaign_id: "camp-registry-1",
      worldview_id: "test-wv",
      created_at: "2025-01-02T10:00:00Z",
      status: "COMPLETE",
      verdict: "KEEP",
      hypothesis: "Increase alpha-pool feature weight for liquid momentum names.",
      experiment: {
        delta: {
          feature_source: "alpha_pool",
          lookback_bars: 336,
        },
      },
      metrics: {
        val_ic: 0.075,
        icir: 1.42,
        hit_rate: 0.61,
      },
    },
    {
      id: "ml-exp-2",
      job_id: "ml-exp-2",
      campaign_id: "camp-registry-1",
      worldview_id: "test-wv",
      created_at: "2025-01-02T11:00:00Z",
      status: "COMPLETE",
      verdict: "DISCARD",
      hypothesis: "Shorten target horizon for mean-reversion labels.",
      experiment: {
        delta: {
          label_type: "raw_return",
        },
      },
      metrics: {
        val_ic: 0.012,
        icir: 0.2,
        hit_rate: 0.49,
      },
    },
  ],
};

const ML_RESEARCH_CAMPAIGN = {
  campaign_id: "camp-registry-1",
  campaign_type: "ml_research",
  status: "complete",
  worldview_id: "test-wv",
  started_at: "2025-01-02T09:59:00Z",
  target_loops: 2,
  current_loop: 2,
  experiments_launched: 2,
  experiments_completed: 2,
};

const ML_EXPERIMENT_JOB = {
  job_id: "ml-exp-1",
  name: "ML experiment · rank normalization",
  status: "training",
  phase: "features",
  started_at: "2025-01-02T10:01:00Z",
  label_type: "fwd_ret_48h",
  val_ic: 0.075,
  log_lines: 2,
  logs: [
    "[features] loading 354 alpha-pool features",
    "[training] fold 1/5 val_ic=0.075",
  ],
};

const ML_EXPERIMENT_FAILED_WITH_ERROR = {
  job_id: "ml-exp-2",
  name: "ML experiment · short horizon",
  status: "failed",
  phase: "features_failed",
  started_at: "2025-01-02T11:01:00Z",
  label_type: "fwd_ret_24h",
  error: "Feature cache missing: alpha-pool features were not materialized",
  logs: [],
};

// ── Fetch router ─────────────────────────────────────────────────────────────
// Build a fetch implementation that dispatches on URL. Log polling now calls
// GET /api/ml/jobs/{id} (full detail, includes logs array) rather than the
// SSE /stream endpoint.  jobOverrides lets individual tests inject a custom
// job shape (including a ``logs`` array) for the detail call.
//
// readiness / models / registry override endpoint responses. The view still
// consumes training-readiness for composer defaults, while models / registry
// routes are left in this router for tests that verify they are not fetched.
function makeFetchRouter({
  jobsList = [],
  jobOverrides = {},
  alphaPool = [],
  trainResponse = { job_id: "ml-job-new", status: "queued" },
  readiness = null,
  readinessStatus = 200,
  models = null,
  modelsStatus = 200,
  registry = null,
  registryStatus = 200,
  mlCampaigns = [],
} = {}) {
  return vi.fn(async (url) => {
    const u = typeof url === "string" ? url : url.toString();
    if (u.endsWith("/api/ml/train")) {
      return {
        ok: true,
        status: 200,
        json: async () => trainResponse,
        text: async () => JSON.stringify(trainResponse),
      };
    }
    if (u.includes("/api/ml/training-readiness")) {
      return {
        ok: readinessStatus >= 200 && readinessStatus < 300,
        status: readinessStatus,
        json: async () => readiness || { instruments: [], alpha_count: 0, warnings: [] },
      };
    }
    if (u.includes("/api/alpha-pool")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ alphas: alphaPool }),
      };
    }
    if (u.startsWith("/api/ml/research-registry") || u.includes("/api/ml/research-registry?")) {
      return {
        ok: registryStatus >= 200 && registryStatus < 300,
        status: registryStatus,
        text: async () => `${registryStatus}`,
        json: async () => registry || { hypotheses: [] },
      };
    }
    if (u.startsWith("/api/research/ml-campaigns") || u.includes("/api/research/ml-campaigns?")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ campaigns: mlCampaigns }),
      };
    }
    if (u.includes("/api/research/ml-campaign/")) {
      const m = u.match(/\/api\/research\/ml-campaign\/([^/?]+)/);
      const cid = m ? decodeURIComponent(m[1]) : null;
      const found = mlCampaigns.find((campaign) => campaign.campaign_id === cid);
      return {
        ok: Boolean(found),
        status: found ? 200 : 404,
        json: async () => found || {},
      };
    }
    if (u.endsWith("/api/ml/experiment-registry")) {
      return {
        ok: registryStatus >= 200 && registryStatus < 300,
        status: registryStatus,
        text: async () => `${registryStatus}`,
        json: async () => registry || {},
      };
    }
    if (u.endsWith("/api/ml/models/summary")) {
      // Kept for tests that assert this endpoint is not fetched by the page.
      // Derive {total, by_status} from the same ``models`` fixture when used.
      const rows = Array.isArray(models?.models)
        ? models.models
        : Array.isArray(models)
          ? models
          : [];
      return {
        ok: modelsStatus >= 200 && modelsStatus < 300,
        status: modelsStatus,
        json: async () => ({ total: rows.length, by_status: { completed: rows.length } }),
      };
    }
    if (u.endsWith("/api/ml/models")) {
      return {
        ok: modelsStatus >= 200 && modelsStatus < 300,
        status: modelsStatus,
        json: async () => models || { models: [] },
      };
    }
    if (u.includes("/api/ml/jobs/")) {
      const m = u.match(/\/api\/ml\/jobs\/([^/?]+)/);
      const jid = m ? decodeURIComponent(m[1]) : null;
      const override = jobOverrides[jid];
      const found = jobsList.find((j) => j.job_id === jid);
      return {
        ok: true,
        status: 200,
        json: async () => override || found || {},
      };
    }
    if (u.endsWith("/api/ml/jobs")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ jobs: jobsList }),
      };
    }
    if (u.includes("/alphas")) {
      return { ok: true, status: 200, json: async () => ({ alphas: [] }) };
    }
    // Default: empty success
    return { ok: true, status: 200, json: async () => ({}) };
  });
}

function renderView() {
  return render(
    <MemoryRouter initialEntries={["/research?worldview_id=test-wv"]}>
      <MLTrainingView />
    </MemoryRouter>,
  );
}

describe("MLTrainingView — Active Runs section", () => {
  beforeEach(() => {
    if (!global.fetch) global.fetch = vi.fn();
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("ignores placeholder focus job ids instead of polling /api/ml/jobs/N/A", async () => {
    const onFocusApplied = vi.fn();
    global.fetch = makeFetchRouter({ jobsList: [COMPLETE_JOB] });

    render(
      <MemoryRouter initialEntries={["/research?worldview_id=test-wv"]}>
        <MLTrainingView focusJobId="N/A" onFocusApplied={onFocusApplied} />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getAllByText("complete-run").length).toBeGreaterThan(0);
    });

    expect(onFocusApplied).not.toHaveBeenCalled();
    const fetchedUrls = global.fetch.mock.calls.map((call) => String(call[0]));
    expect(fetchedUrls.some((url) => url.includes("/api/ml/jobs/N/A"))).toBe(false);
  });

  it("hides the Active Runs section when no jobs are running", async () => {
    global.fetch = makeFetchRouter({ jobsList: [COMPLETE_JOB] });
    renderView();

    // DataTable still renders the complete job.
    await waitFor(() => {
      expect(screen.getAllByText("complete-run").length).toBeGreaterThan(0);
    });

    // No Active Runs section.
    expect(screen.queryByTestId("active-runs-section")).not.toBeInTheDocument();
  });

  it("renders the Active Runs section with running count header when a job is training", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [RUNNING_JOB, COMPLETE_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("active-runs-section")).toBeInTheDocument();
    });
    const section = screen.getByTestId("active-runs-section");
    expect(section.textContent).toMatch(/Active Runs/i);
    // Header must include the running count.
    expect(section.textContent).toMatch(/1\s*running/i);

    // The active card shows the running job's name and fold progress.
    const card = screen.getByTestId("active-run-card-job-running-1");
    expect(card.textContent).toContain("running-run");
    // current/total folds shown as "2 / 5"
    expect(card.textContent).toMatch(/2\s*\/\s*5/);
  });

  it("counts queued jobs as running and shows them in the section", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [QUEUED_JOB, RUNNING_JOB, COMPLETE_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("active-runs-section")).toBeInTheDocument();
    });
    const section = screen.getByTestId("active-runs-section");
    // Two active jobs (queued + training).
    expect(section.textContent).toMatch(/2\s*running/i);
    expect(screen.getByTestId("active-run-card-job-queued-1")).toBeInTheDocument();
    expect(screen.getByTestId("active-run-card-job-running-1")).toBeInTheDocument();
  });

  it("expands the log panel and renders streamed lines on click", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [RUNNING_JOB],
      jobOverrides: {
        "job-running-1": { ...RUNNING_JOB, logs: ["fold 0 start", "fold 0 train_loss=0.42"] },
      },
    });
    renderView();

    await waitFor(() => {
      expect(
        screen.getByTestId("active-run-card-job-running-1"),
      ).toBeInTheDocument();
    });

    const card = screen.getByTestId("active-run-card-job-running-1");
    await act(async () => {
      fireEvent.click(card);
    });

    // Let the first poll fire.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });

    await waitFor(() => {
      const panel = screen.getByTestId("active-run-log-job-running-1");
      expect(panel.textContent).toContain("fold 0 start");
      expect(panel.textContent).toContain("fold 0 train_loss=0.42");
    });
  });

  it("accumulates lines append-only across polls using client-side cursor", async () => {
    // Simulate growing logs: first detail call returns 1 line, second returns 3.
    let detailCallCount = 0;
    const fetchSpy = vi.fn(async (url) => {
      const u = String(url);
      if (u.includes("/api/ml/jobs/") && !u.endsWith("/api/ml/jobs")) {
        detailCallCount += 1;
        const logs =
          detailCallCount === 1
            ? ["line A"]
            : ["line A", "line B", "line C"];
        return { ok: true, status: 200, json: async () => ({ ...RUNNING_JOB, logs }) };
      }
      if (u.endsWith("/api/ml/jobs")) {
        return { ok: true, status: 200, json: async () => ({ jobs: [RUNNING_JOB] }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    global.fetch = fetchSpy;
    renderView();

    await waitFor(() => {
      expect(
        screen.getByTestId("active-run-card-job-running-1"),
      ).toBeInTheDocument();
    });

    await act(async () => {
      fireEvent.click(screen.getByTestId("active-run-card-job-running-1"));
    });

    // First poll fires immediately on expansion.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    await waitFor(() => {
      const panel = screen.getByTestId("active-run-log-job-running-1");
      expect(panel.textContent).toContain("line A");
    });

    // Advance ~3s — second poll fires; backend now returns 3 lines.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100);
    });

    await waitFor(() => {
      const panel = screen.getByTestId("active-run-log-job-running-1");
      expect(panel.textContent).toContain("line A");
      expect(panel.textContent).toContain("line B");
      expect(panel.textContent).toContain("line C");
    });

    // Client-side cursor: second poll only appended lines B and C (no duplicate A).
    const text = screen.getByTestId("active-run-log-job-running-1").textContent;
    const lineACount = (text.match(/line A/g) || []).length;
    expect(lineACount).toBe(1);
  });

  it("renders the DataTable below the Active Runs section (no regression)", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [RUNNING_JOB, COMPLETE_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("active-runs-section")).toBeInTheDocument();
    });
    // Complete job appears in the DataTable.
    expect(screen.getByText("complete-run")).toBeInTheDocument();
    // The DataTable also includes the running job row (full list).
    const tables = screen.getAllByText("running-run");
    // Appears at least twice: once in the active-runs card, once in the table.
    expect(tables.length).toBeGreaterThanOrEqual(2);
  });

  it("stops log polling when the job transitions to a terminal state", async () => {
    // jobsList changes across list calls: first running, then complete.
    let listCallCount = 0;
    let detailCallCountBefore = 0;
    const fetchSpy = vi.fn(async (url) => {
      const u = String(url);
      if (u.endsWith("/api/ml/jobs")) {
        listCallCount += 1;
        // After the first 2 list refreshes, the job goes complete.
        const status = listCallCount >= 3 ? "complete" : "training";
        return {
          ok: true,
          status: 200,
          json: async () => ({ jobs: [{ ...RUNNING_JOB, status }] }),
        };
      }
      if (u.includes("/api/ml/jobs/")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ ...RUNNING_JOB, status: "training", logs: ["tick"] }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    global.fetch = fetchSpy;
    renderView();

    await waitFor(() => {
      expect(
        screen.getByTestId("active-run-card-job-running-1"),
      ).toBeInTheDocument();
    });
    await act(async () => {
      fireEvent.click(screen.getByTestId("active-run-card-job-running-1"));
    });
    // First log poll fires immediately.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });

    // Push through enough time that the jobs-list poll (5s) transitions the
    // job to "complete", which should also collapse the Active Runs section.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });

    await waitFor(() => {
      expect(
        screen.queryByTestId("active-runs-section"),
      ).not.toBeInTheDocument();
    });

    // Capture detail-call count before extra time passes.
    detailCallCountBefore = fetchSpy.mock.calls
      .map((c) => String(c[0]))
      .filter((u) => u.includes("/api/ml/jobs/") && !u.endsWith("/api/ml/jobs")).length;

    // Advance more time — no further log polls should occur since the job is terminal.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });

    const detailCallCountAfter = fetchSpy.mock.calls
      .map((c) => String(c[0]))
      .filter((u) => u.includes("/api/ml/jobs/") && !u.endsWith("/api/ml/jobs")).length;

    expect(detailCallCountAfter).toBe(detailCallCountBefore);
  });

  it("collapses the log panel when the same card is clicked again", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [RUNNING_JOB],
      jobOverrides: {
        "job-running-1": { ...RUNNING_JOB, logs: ["hello"] },
      },
    });
    renderView();

    await waitFor(() => {
      expect(
        screen.getByTestId("active-run-card-job-running-1"),
      ).toBeInTheDocument();
    });

    const card = screen.getByTestId("active-run-card-job-running-1");
    await act(async () => {
      fireEvent.click(card);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    await waitFor(() => {
      expect(
        screen.getByTestId("active-run-log-job-running-1"),
      ).toBeInTheDocument();
    });

    // Click again → collapse.
    await act(async () => {
      fireEvent.click(card);
    });
    expect(
      screen.queryByTestId("active-run-log-job-running-1"),
    ).not.toBeInTheDocument();
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Bulk selection: multi-select on the runs list.
// Each row has a checkbox on the left edge. A header "select all" checkbox
// toggles every currently-filtered row. When ≥1 job is selected, a
// SelectionBar appears at the bottom with a clear (×) button; cancel/delete
// are MCP-only (PR #231), not exposed as SelectionBar buttons.
// ─────────────────────────────────────────────────────────────────────────────

// Extra fixtures used only by the bulk-selection block — kept here so each
// describe block can stay self-contained.
const COMPLETE_JOB_2 = {
  job_id: "job-complete-2",
  name: "complete-run-2",
  status: "complete",
  started_at: "2025-01-01T08:00:00Z",
  label_type: "cs_rank",
};

const FAILED_JOB = {
  job_id: "job-failed-1",
  name: "failed-run",
  status: "failed",
  started_at: "2025-01-01T07:00:00Z",
  label_type: "cs_rank",
  error: "boom",
};

describe("MLTrainingView — bulk selection", () => {
  beforeEach(() => {
    if (!global.fetch) global.fetch = vi.fn();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    // jsdom doesn't implement confirm/alert — stub to no-op truthy.
    window.confirm = vi.fn(() => true);
    window.alert = vi.fn(() => undefined);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  function rowCheckbox(jobId) {
    const row = screen.getByTestId(`run-row-${jobId}`);
    const cb = within(row).getByTestId(`run-row-checkbox-${jobId}`);
    return cb;
  }

  it("row checkbox toggles selection WITHOUT changing the detail view", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB, COMPLETE_JOB_2],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("run-row-job-complete-1")).toBeInTheDocument();
    });

    // The first job in the list becomes the auto-selected detail by default.
    // Verify the originally-selected row is "complete-run-1". The auto-select
    // effect runs asynchronously on mount, so wait for the className to settle
    // before asserting (raw findByTestId only awaits the row's presence, not
    // its className).
    await waitFor(() => {
      expect(
        screen.getByTestId("run-row-job-complete-1").className,
      ).toMatch(/selected/);
    });

    // Clicking the checkbox of the *second* job must NOT change selection.
    const cb = rowCheckbox("job-complete-2");
    await act(async () => {
      fireEvent.click(cb);
    });

    // SelectionBar must appear with "1 runs selected".
    const bar = await screen.findByTestId("ml-selection-bar");
    expect(bar.textContent).toMatch(/1\s*runs?\s*selected/i);

    // Detail-view selection (row CSS .selected class) must still be the first
    // job — the checkbox click did not bubble into the row's onClick handler.
    await waitFor(() => {
      expect(
        screen.getByTestId("run-row-job-complete-1").className,
      ).toMatch(/selected/);
    });
    expect(
      screen.getByTestId("run-row-job-complete-2").className,
    ).not.toMatch(/selected/);
  });

  it("clicking the row body (outside checkbox) still selects for detail view", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB, COMPLETE_JOB_2],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("run-row-job-complete-2")).toBeInTheDocument();
    });

    // Click the row body (the row container itself) and expect the detail
    // view to update — no selection-bar should appear (checkbox untouched).
    const row = screen.getByTestId("run-row-job-complete-2");
    await act(async () => {
      fireEvent.click(row);
    });

    expect(screen.queryByTestId("ml-selection-bar")).not.toBeInTheDocument();
  });

  it("select-all header checkbox selects every filtered row", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB, COMPLETE_JOB_2, FAILED_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("run-row-job-complete-1")).toBeInTheDocument();
    });

    const headerCb = screen.getByTestId("ml-select-all-checkbox");
    await act(async () => {
      fireEvent.click(headerCb);
    });

    const bar = await screen.findByTestId("ml-selection-bar");
    expect(bar.textContent).toMatch(/3\s*runs?\s*selected/i);
  });

  it("hides backend exception paths in failed run rows", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [
        {
          ...FAILED_JOB,
          error:
            "flow_framework.v3.ml.trainer.InsufficientDataError: No models were trained — all folds had insufficient data.",
        },
      ],
    });
    renderView();

    const row = await screen.findByTestId("run-row-job-failed-1");
    expect(row.textContent).not.toContain("flow_framework");
    expect(row.textContent).not.toContain("InsufficientDataError");
    expect(row.textContent).toContain("No models were trained");
  });

  it("hides raw worker dispatch details in failed run rows", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [
        {
          ...FAILED_JOB,
          error: "worker dispatch failed: Worker unreachable: timed out",
        },
      ],
    });
    renderView();

    const row = await screen.findByTestId("run-row-job-failed-1");
    expect(row.textContent).not.toContain("worker dispatch failed");
    expect(row.textContent).not.toContain("Worker unreachable");
    expect(row.textContent).toContain("The compute worker was unreachable");
  });

  it("renders friendly copy for scheduler timeout load errors", async () => {
    global.fetch = vi.fn(async (url) => {
      const u = typeof url === "string" ? url : url.toString();
      if (u.endsWith("/api/ml/jobs")) {
        throw new Error("Rivus request timed out after 12000ms");
      }
      if (u.includes("/api/ml/training-readiness")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ instruments: [], alpha_count: 0, warnings: [] }),
        };
      }
      if (u.endsWith("/api/ml/experiment-registry")) {
        return { ok: true, status: 200, json: async () => ({ hypotheses: [] }) };
      }
      if (u.includes("/api/worldviews")) {
        return { ok: true, status: 200, json: async () => ({ worldviews: [] }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });

    renderView();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("The request took too long");
    expect(alert.textContent).not.toContain("Rivus request timed out");
    expect(alert.textContent).not.toContain("12000ms");
  });

  it("header checkbox enters indeterminate state when a subset is selected", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB, COMPLETE_JOB_2, FAILED_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("run-row-job-complete-1")).toBeInTheDocument();
    });

    await act(async () => {
      fireEvent.click(rowCheckbox("job-complete-1"));
    });

    const headerCb = screen.getByTestId("ml-select-all-checkbox");
    expect(headerCb.indeterminate).toBe(true);
    expect(headerCb.checked).toBe(false);
  });

  it("filter pruning: selections for rows hidden by the stage filter are dropped", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB, FAILED_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("run-row-job-failed-1")).toBeInTheDocument();
    });

    // Select the failed job, then change the stage filter to "Complete".
    await act(async () => {
      fireEvent.click(rowCheckbox("job-failed-1"));
    });
    // Bar visible with 1 selected.
    expect(await screen.findByTestId("ml-selection-bar")).toBeInTheDocument();

    // Switch to "Complete" stage — failed-run is no longer visible, and
    // therefore should be pruned from the selection. Bar must hide.
    const completeChip = screen.getByRole("button", { name: /^Complete/i });
    await act(async () => {
      fireEvent.click(completeChip);
    });

    await waitFor(() => {
      expect(screen.queryByTestId("ml-selection-bar")).not.toBeInTheDocument();
    });
  });

  it("selected runs show MCP guidance instead of local cancel/delete actions", async () => {
    const fetchSpy = vi.fn(async (url, opts) => {
      const u = String(url);
      if (u.endsWith("/api/ml/jobs")) {
        return { ok: true, status: 200, json: async () => ({ jobs: [RUNNING_JOB, QUEUED_JOB, COMPLETE_JOB] }) };
      }
      if (u.includes("/api/ml/jobs/")) {
        const m = u.match(/\/api\/ml\/jobs\/([^/?]+)/);
        const jid = m ? decodeURIComponent(m[1]) : null;
        const all = { "job-running-1": RUNNING_JOB, "job-queued-1": QUEUED_JOB, "job-complete-1": COMPLETE_JOB };
        return { ok: true, status: 200, json: async () => all[jid] || {} };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    global.fetch = fetchSpy;
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("run-row-job-running-1")).toBeInTheDocument();
    });

    await act(async () => {
      fireEvent.click(rowCheckbox("job-running-1"));
    });
    await act(async () => {
      fireEvent.click(rowCheckbox("job-queued-1"));
    });
    // Also select a complete job — it should NOT receive a cancel PATCH.
    await act(async () => {
      fireEvent.click(rowCheckbox("job-complete-1"));
    });

    expect(screen.queryByTestId("ml-selection-bar")).toBeInTheDocument();
    expect(screen.getByText(/List and inspect selected runs via MCP/i)).toBeInTheDocument();
    expect(screen.queryByTestId("ml-selection-cancel-btn")).toBeNull();
    expect(screen.queryByTestId("ml-selection-delete-btn")).toBeNull();
    expect(fetchSpy.mock.calls.some(([url, opts]) => (
      String(url).includes("/api/ml/jobs/") &&
      (opts?.method || "GET").toUpperCase() !== "GET"
    ))).toBe(false);
  });

  it("clear-selection (×) button hides the bar and clears state", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB, COMPLETE_JOB_2],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("run-row-job-complete-1")).toBeInTheDocument();
    });

    await act(async () => {
      fireEvent.click(rowCheckbox("job-complete-2"));
    });
    const bar = await screen.findByTestId("ml-selection-bar");
    expect(bar).toBeInTheDocument();

    const clearBtn = within(bar).getByRole("button", { name: /clear selection/i });
    await act(async () => {
      fireEvent.click(clearBtn);
    });

    await waitFor(() => {
      expect(screen.queryByTestId("ml-selection-bar")).not.toBeInTheDocument();
    });
  });

});

// ─────────────────────────────────────────────────────────────────────────────
// Interrupted-status rendering — UI-1 regression.
//
// A job whose raw backend status is "interrupted" (SIGINT / worker restart /
// user-cancelled mid-flight) must render with the amber `warn` StatusPill
// tone and MUST NOT inflate the red "Failed" filter chip count. Both
// behaviours are driven from MLTrainingView.jsx — the StatusPill maps
// "interrupted" → `warn` class, and stageBucket() returns `null` so the job
// only appears in the "All" chip.
// ─────────────────────────────────────────────────────────────────────────────

const INTERRUPTED_JOB = {
  job_id: "job-interrupted-1",
  name: "interrupted-run",
  status: "interrupted",
  started_at: "2025-01-01T06:00:00Z",
  label_type: "cs_rank",
  error: "Worker restarted mid-fold 3/5",
};

const SENTINEL_INTERRUPTED_JOB = {
  job_id: "job-sentinel-interrupted",
  name: "sentinel-interrupted-run",
  status: "complete",
  started_at: "2025-01-01T07:00:00Z",
  label_type: "cs_rank",
  error: "server restarted while job was running",
};

describe("MLTrainingView — interrupted status", () => {
  beforeEach(() => {
    if (!global.fetch) global.fetch = vi.fn();
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("renders interrupted job with amber `warn` StatusPill (not red `down`)", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [INTERRUPTED_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(
        screen.getByTestId("run-row-job-interrupted-1"),
      ).toBeInTheDocument();
    });

    const row = screen.getByTestId("run-row-job-interrupted-1");
    // The row's StatusPill carries data-status="interrupted" and the `warn`
    // CSS class — never `down` (which would render red).
    const pill = row.querySelector('[data-status="interrupted"]');
    expect(pill).not.toBeNull();
    expect(pill.className).toMatch(/\bwarn\b/);
    expect(pill.className).not.toMatch(/\bdown\b/);
    expect(pill.textContent).toMatch(/INTERRUPTED/i);
  });

  it("does NOT count interrupted jobs in the Failed filter chip", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [INTERRUPTED_JOB, FAILED_JOB, COMPLETE_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(
        screen.getByTestId("run-row-job-interrupted-1"),
      ).toBeInTheDocument();
    });

    // Locate the "Failed" filter chip via its visible label, then read the
    // count rendered alongside it. With only FAILED_JOB in the failed bucket
    // the count must be 1 — interrupted must NOT inflate it to 2.
    const chips = Array.from(document.querySelectorAll(".status-chip"));
    const failedChip = chips.find((c) => /^Failed/.test(c.textContent || ""));
    expect(failedChip).toBeTruthy();
    const failedCount = failedChip.querySelector(".status-chip-count");
    expect(failedCount).not.toBeNull();
    expect(failedCount.textContent.trim()).toBe("1");

    // The "All" chip still counts every job (3 total).
    const allChip = chips.find((c) => /^All/.test(c.textContent || ""));
    expect(allChip.querySelector(".status-chip-count").textContent.trim()).toBe(
      "3",
    );
  });

  it("keeps sentinel-interrupted jobs out of the Complete filter", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [SENTINEL_INTERRUPTED_JOB, COMPLETE_JOB],
    });
    renderView();

    await waitFor(() => {
      expect(
        screen.getByTestId("run-row-job-sentinel-interrupted"),
      ).toBeInTheDocument();
    });

    const chips = Array.from(document.querySelectorAll(".status-chip"));
    const completeChip = chips.find((c) => /^Complete/.test(c.textContent || ""));
    expect(completeChip).toBeTruthy();
    const completeCount = completeChip.querySelector(".status-chip-count");
    expect(completeCount.textContent.trim()).toBe("1");

    fireEvent.click(completeChip);

    await waitFor(() => {
      expect(screen.getByTestId(`run-row-${COMPLETE_JOB.job_id}`)).toBeInTheDocument();
    });
    expect(screen.queryByTestId("run-row-job-sentinel-interrupted")).toBeNull();
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Redesign — readiness-backed composer + Val IC per-fold + Feature importance.
//
// Three new sections from the design reference:
//   • ML composer defaults: pulls /api/ml/training-readiness for instrument
//     defaults and launch-worker gating without showing a readiness banner.
//   • Val IC · per fold chart: renders readable aggregate fold history from
//     real job.fold_history.
//   • Feature importance · top 8 list: renders only when job.feature_importance
//     or job.top_features contains real non-zero importance values.
// ─────────────────────────────────────────────────────────────────────────────

const COMPLETE_JOB_WITH_DETAIL = {
  job_id: "job-detail-1",
  name: "complete-detail-run",
  status: "complete",
  started_at: "2025-01-01T10:00:00Z",
  label_type: "cs_rank",
  arch: "lgbm",
  val_ic: 0.041,
  icir: 1.71,
  hit_rate: 0.55,
  rank_ic: 0.038,
  fold_history: [
    { fold_idx: 0, val_ic: 0.038, train_loss: 0.42, val_loss: 0.41 },
    { fold_idx: 1, val_ic: 0.044, train_loss: 0.40, val_loss: 0.39 },
    { fold_idx: 2, val_ic: 0.045, train_loss: 0.38, val_loss: 0.37 },
  ],
  feature_importance: [
    { name: "vol-accel-rvb48-n1", importance: 0.142, family: "Volatility" },
    { name: "csm-volfilter-336h-n2", importance: 0.118, family: "Cross-sectional" },
    { name: "mom-accel-168h-720h-n1", importance: 0.094, family: "Momentum" },
    { name: "basis-div-7d-rvb", importance: 0.086, family: "Cross-sectional", fresh: true },
    { name: "micro-flow-1h-n1", importance: 0.071, family: "Microstructure" },
    { name: "csm-disp-24h", importance: 0.064, family: "Cross-sectional" },
    { name: "vol-regime-7d", importance: 0.058, family: "Volatility" },
    { name: "mom-revert-24h-vc", importance: 0.049, family: "Momentum" },
    { name: "ret-z-1h", importance: 0.031, family: "Returns" },
  ],
};

describe("MLTrainingView — redesign readiness + detail sections", () => {
  beforeEach(() => {
    if (!global.fetch) global.fetch = vi.fn();
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("does not fetch composer-only readiness data in the agent-only ML surface", async () => {
    const fetchSpy = makeFetchRouter({ jobsList: [COMPLETE_JOB_WITH_DETAIL] });
    global.fetch = fetchSpy;
    renderView();

    await waitFor(() => {
      const urls = fetchSpy.mock.calls.map((c) => String(c[0]));
      expect(
        urls.some((u) => u.endsWith("/api/ml/jobs")),
      ).toBe(true);
    });

    const urls = fetchSpy.mock.calls.map((c) => String(c[0]));
    expect(urls.some((u) => u.includes("/api/ml/training-readiness"))).toBe(false);
    expect(screen.queryByTestId("ml-readiness-banner")).toBeNull();
    expect(urls.some((u) => u.endsWith("/api/ml/models/summary"))).toBe(false);
    expect(
      screen.getAllByRole("note").some((note) =>
        note.textContent.includes("start_ml_research_campaign"),
      ),
    ).toBe(true);
    expect(screen.queryByRole("button", { name: /New training run/i })).toBeNull();
    expect(screen.queryByTestId("ml-composer-drawer")).toBeNull();
  });

  it("keeps MCP campaign guidance visible when readiness is unavailable", async () => {
    const fetchSpy = makeFetchRouter({
      jobsList: [COMPLETE_JOB],
      readinessStatus: 500,
    });
    global.fetch = fetchSpy;
    renderView();

    expect(await screen.findByText("MCP controlled")).toBeInTheDocument();
    expect(screen.getByText(/Use your MCP client to run/)).toBeInTheDocument();
    expect(screen.queryByTestId("ml-campaign-section")).toBeNull();
    expect(screen.queryByTestId("ml-campaign-start-btn")).toBeNull();
    const urls = fetchSpy.mock.calls.map((c) => String(c[0]));
    expect(urls.some((u) => u.includes("/api/ml/training-readiness"))).toBe(false);
  });

  it("does not render Experiment History inside the top-level campaign area", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB],
      registry: ML_RESEARCH_REGISTRY,
      mlCampaigns: [ML_RESEARCH_CAMPAIGN],
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByText("MCP controlled")).toBeInTheDocument();
      expect(
        screen.getByTestId("run-row-ml-campaign-camp-registry-1"),
      ).toBeInTheDocument();
    });

    expect(screen.queryByText(/Experiment History/i)).toBeNull();
    expect(screen.queryByTestId("ml-research-registry")).toBeNull();
    expect(document.body.textContent).not.toContain(
      "Increase alpha-pool feature weight",
    );
  });

  it("shows ML research campaigns in Runs and expands experiment details in the detail panel", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB],
      registry: ML_RESEARCH_REGISTRY,
      mlCampaigns: [ML_RESEARCH_CAMPAIGN],
    });
    renderView();

    const campaignRow = await screen.findByTestId("run-row-ml-campaign-camp-registry-1");
    expect(campaignRow.textContent).toContain("ML Research Campaign");
    expect(campaignRow.textContent).toContain("agent_campaign");
    expect(campaignRow.textContent).toContain("ml_research");
    expect(campaignRow.textContent).toMatch(/0\.075/);
    expect(campaignRow).toHaveAttribute("role", "button");
    expect(
      within(campaignRow).queryByTestId("run-row-checkbox-ml-campaign-camp-registry-1"),
    ).toBeNull();

    await act(async () => {
      fireEvent.click(campaignRow);
    });

    const detail = await screen.findByTestId("ml-campaign-run-detail");
    expect(detail.textContent).toContain("Campaign Detail");
    expect(detail.textContent).toContain("test-wv");

    const history = screen.getByTestId("ml-campaign-experiment-history");
    expect(history.textContent).toContain("Experiment History");
    expect(history.textContent).toContain(
      "Increase alpha-pool feature weight for liquid momentum names.",
    );
    expect(history.textContent).toContain("feature_source");
    expect(history.textContent).toContain("Accepted");
    expect(history.textContent).toContain("Rejected");
    expect(history.textContent).not.toContain("KEEP");
    expect(history.textContent).not.toContain("DISCARD");
    expect(history.textContent).toContain("ml-exp-1");
    expect(screen.getByTestId("ml-campaign-experiment-row-ml-exp-1")).toBeInTheDocument();
    expect(screen.getByTestId("run-row-job-complete-1")).toBeInTheDocument();
  });

  it("keeps a persisted failed ML campaign visible when no experiment rows exist", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [],
      registry: { hypotheses: [] },
      mlCampaigns: [
        {
          campaign_id: "camp-failed-before-job",
          campaign_type: "ml_research",
          status: "failed",
          worldview_id: "test-wv",
          started_at: "2025-01-03T10:00:00Z",
          target_loops: 1,
          current_loop: 0,
          experiments_launched: 0,
          experiments_completed: 0,
          error: "agent did not report a job_id in loop 1",
        },
      ],
    });
    renderView();

    const campaignRow = await screen.findByTestId(
      "run-row-ml-campaign-camp-failed-before-job",
    );
    expect(campaignRow.textContent).toContain("ML Research Campaign");
    expect(campaignRow.textContent).toContain("agent_campaign");
    expect(campaignRow.textContent).toContain("ml_research");

    await act(async () => {
      fireEvent.click(campaignRow);
    });

    const detail = await screen.findByTestId("ml-campaign-run-detail");
    expect(detail.textContent).toContain("camp-failed-before-job");
    expect(detail.textContent).toContain("No experiments recorded yet");
    expect(detail.textContent).toContain("No ML training job has been reported");
  });

  it("renders ML campaign loop proposals when the ledger has no rows", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [],
      registry: { hypotheses: [] },
      mlCampaigns: [
        {
          campaign_id: "camp-proposals-only",
          campaign_type: "ml_research",
          status: "complete",
          worldview_id: "test-wv",
          started_at: "2025-01-03T10:00:00Z",
          target_loops: 5,
          current_loop: 5,
          experiments_launched: 5,
          experiments_completed: 0,
          experiment_history: [
            {
              id: "camp-proposals-only-loop-1-proposal-1",
              job_id: "",
              campaign_id: "camp-proposals-only",
              worldview_id: "test-wv",
              created_at: "2025-01-03T10:01:00Z",
              status: "PROPOSED",
              verdict: "PROPOSED",
              hypothesis: "Try alpha-pool ranks with wider lookback.",
              experiment: {
                delta: {},
              },
              metrics: {},
              source: "loop_proposals",
            },
          ],
        },
      ],
    });
    renderView();

    const campaignRow = await screen.findByTestId(
      "run-row-ml-campaign-camp-proposals-only",
    );
    expect(campaignRow.textContent).toContain("ML Research Campaign");
    expect(campaignRow.textContent).not.toContain("No experiments recorded yet");

    await act(async () => {
      fireEvent.click(campaignRow);
    });

    const detail = await screen.findByTestId("ml-campaign-run-detail");
    expect(detail.textContent).toContain("5 / 5");
    expect(detail.textContent).toContain("0 / 5");
    expect(detail.textContent).toContain("Try alpha-pool ranks with wider lookback.");
    expect(detail.textContent).toContain("Proposed");
    expect(detail.textContent).toContain("no training yet");
    expect(detail.textContent).not.toContain("No experiments recorded yet");
  });

  it("does not show empty-record copy for a completed campaign reporting completed experiments", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [],
      registry: { hypotheses: [] },
      mlCampaigns: [
        {
          campaign_id: "camp-complete-syncing",
          campaign_type: "ml_research",
          status: "complete",
          worldview_id: "test-wv",
          started_at: "2025-01-03T10:00:00Z",
          target_loops: 5,
          current_loop: 5,
          experiments_launched: 5,
          experiments_completed: 5,
        },
      ],
    });
    renderView();

    const campaignRow = await screen.findByTestId(
      "run-row-ml-campaign-camp-complete-syncing",
    );

    await act(async () => {
      fireEvent.click(campaignRow);
    });

    const detail = await screen.findByTestId("ml-campaign-run-detail");
    expect(detail.textContent).toContain("5 / 5");
    expect(detail.textContent).toContain(
      "Experiment details are still syncing; the campaign reports 5 / 5 experiments complete.",
    );
    expect(detail.textContent).toContain(
      "Final ML training job details are still syncing for this completed campaign.",
    );
    expect(detail.textContent).not.toContain("No experiments recorded yet");
    expect(detail.textContent).not.toContain("No ML training job has been reported");
  });

  it("opens campaign details from the whole campaign run row", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB],
      registry: ML_RESEARCH_REGISTRY,
      mlCampaigns: [ML_RESEARCH_CAMPAIGN],
    });
    renderView();

    const campaignRow = await screen.findByTestId("run-row-ml-campaign-camp-registry-1");

    await act(async () => {
      fireEvent.keyDown(campaignRow, { key: "Enter" });
    });

    const detail = await screen.findByTestId("ml-campaign-run-detail");
    expect(detail.textContent).toContain("Campaign Detail");
    expect(detail.textContent).toContain("Increase alpha-pool feature weight");
  });

  it("shows backing ML training run logs inside campaign detail", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB, ML_EXPERIMENT_JOB],
      registry: ML_RESEARCH_REGISTRY,
      mlCampaigns: [ML_RESEARCH_CAMPAIGN],
      jobOverrides: { "ml-exp-1": ML_EXPERIMENT_JOB },
    });
    renderView();

    const campaignRow = await screen.findByTestId("run-row-ml-campaign-camp-registry-1");
    await act(async () => {
      fireEvent.click(campaignRow);
    });

    const experimentRow = await screen.findByTestId("ml-campaign-experiment-row-ml-exp-1");
    await act(async () => {
      fireEvent.click(experimentRow);
    });

    const logPanel = await screen.findByTestId("ml-campaign-training-log-lines");
    await waitFor(() => {
      expect(logPanel.textContent).toContain("loading 354 alpha-pool features");
      expect(logPanel.textContent).toContain("fold 1/5");
    });
    const metadata = screen.getByTestId("ml-campaign-experiment-metadata");
    expect(metadata.textContent).toContain("Experiment Metadata");
    expect(metadata.textContent).toContain("alpha_pool");
    expect(metadata.textContent).toContain("336");
    expect(metadata.textContent).toContain("feature_source");
    expect(metadata.textContent).toContain(
      "Increase alpha-pool feature weight for liquid momentum names.",
    );
    expect(screen.getByTestId("ml-campaign-training-runs").textContent).toContain(
      "ml-exp-1",
    );
  });

  it("shows the training job error when a campaign experiment has no logs", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB, ML_EXPERIMENT_FAILED_WITH_ERROR],
      registry: ML_RESEARCH_REGISTRY,
      mlCampaigns: [ML_RESEARCH_CAMPAIGN],
      jobOverrides: { "ml-exp-2": ML_EXPERIMENT_FAILED_WITH_ERROR },
    });
    renderView();

    const campaignRow = await screen.findByTestId("run-row-ml-campaign-camp-registry-1");
    await act(async () => {
      fireEvent.click(campaignRow);
    });

    const experimentRow = await screen.findByTestId("ml-campaign-experiment-row-ml-exp-2");
    await act(async () => {
      fireEvent.click(experimentRow);
    });

    const logPanel = await screen.findByTestId("ml-campaign-training-log-lines");
    await waitFor(() => {
      expect(logPanel.textContent).toContain("Feature cache missing");
    });
  });

  it("renders the Val IC per-fold chart from real job.fold_history (no mock data)", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB_WITH_DETAIL],
      jobOverrides: { "job-detail-1": COMPLETE_JOB_WITH_DETAIL },
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("ml-val-ic-section")).toBeInTheDocument();
    });
    // Chart renders — real data drives the SVG path geometry.
    const chart = await screen.findByTestId("ml-fold-chart");
    expect(chart.tagName.toLowerCase()).toBe("svg");
    // Fold history is rendered as one readable aggregate curve, not one noisy
    // line/legend entry per fold.
    const paths = chart.querySelectorAll("path");
    expect(paths.length).toBe(1);
    expect(screen.getByTestId("ml-fold-x-axis-label")).toHaveTextContent("Fold index");
    expect(screen.getByTestId("ml-fold-y-axis-label")).toHaveTextContent("Val IC");
    expect(screen.getAllByTestId("ml-fold-x-tick").length).toBeGreaterThanOrEqual(3);
    expect(screen.getByTestId("ml-fold-zero-line")).toBeInTheDocument();
    expect(screen.getByTestId("ml-fold-summary").textContent).toMatch(/Folds\s*3/i);
    expect(screen.getByTestId("ml-fold-recent-table").textContent).toContain("Fold 2");
  });

  it("Val IC per-fold remains readable with 100+ folds", async () => {
    const manyFoldJob = {
      ...COMPLETE_JOB_WITH_DETAIL,
      fold_history: Array.from({ length: 120 }, (_, fold_idx) => ({
        fold_idx,
        val_ic: 0.02 + fold_idx * 0.0001,
        train_loss: 0.42 - fold_idx * 0.001,
        val_loss: 0.41 - fold_idx * 0.001,
      })),
    };
    global.fetch = makeFetchRouter({
      jobsList: [manyFoldJob],
      jobOverrides: { "job-detail-1": manyFoldJob },
    });
    renderView();

    const summary = await screen.findByTestId("ml-fold-summary");
    expect(summary.textContent).toMatch(/Folds\s*120/i);
    expect(summary.textContent).toMatch(/Mean\s*0\.0260/i);

    const chart = screen.getByTestId("ml-fold-chart");
    expect(chart.querySelectorAll("path").length).toBe(1);
    expect(screen.getAllByTestId("ml-fold-x-tick").length).toBe(5);
    expect(screen.getAllByTestId("ml-fold-y-tick").length).toBe(5);
    expect(chart.textContent).toContain("119");
    // For dense histories, point markers are suppressed so the chart stays legible.
    expect(chart.querySelectorAll("circle").length).toBe(0);

    const recent = screen.getByTestId("ml-fold-recent-table");
    expect(recent.textContent).toContain("Fold 119");
    expect(recent.textContent).not.toContain("Fold 0");
  });

  it("Val IC per-fold renders an empty state when backend has no fold_history", async () => {
    const jobNoHistory = { ...COMPLETE_JOB_WITH_DETAIL, fold_history: [] };
    global.fetch = makeFetchRouter({
      jobsList: [jobNoHistory],
      jobOverrides: { "job-detail-1": jobNoHistory },
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("ml-val-ic-empty")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("ml-fold-chart")).not.toBeInTheDocument();
  });

  it("Val IC per-fold renders a loading state while the run is still training", async () => {
    const trainingJob = {
      ...RUNNING_JOB,
      fold_history: [], // backend has not reported any folds yet
    };
    global.fetch = makeFetchRouter({
      jobsList: [trainingJob],
      jobOverrides: { "job-running-1": trainingJob },
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("ml-val-ic-loading")).toBeInTheDocument();
    });
  });

  it("Feature importance renders top-8 sorted from real job.feature_importance", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB_WITH_DETAIL],
      jobOverrides: { "job-detail-1": COMPLETE_JOB_WITH_DETAIL },
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("ml-importance-section")).toBeInTheDocument();
    });
    const list = await screen.findByTestId("ml-importance-list");
    // The 9-row input must be truncated to top 8 in the rendered list.
    const rows = within(list).getAllByTestId(/^ml-importance-row-/);
    expect(rows.length).toBe(8);

    // First row must be the most important feature.
    expect(rows[0].textContent).toContain("vol-accel-rvb48-n1");
    expect(rows[0].textContent).toMatch(/14\.2%/);
    expect(rows[0].textContent).toMatch(/Volatility/);
    // The 9th-most-important feature (importance=0.031) must be filtered out.
    expect(list.textContent).not.toContain("ret-z-1h");
  });

  it("Feature importance honours the `fresh` flag with a new-feature pill", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB_WITH_DETAIL],
      jobOverrides: { "job-detail-1": COMPLETE_JOB_WITH_DETAIL },
    });
    renderView();

    const list = await screen.findByTestId("ml-importance-list");
    // basis-div-7d-rvb is fresh in the fixture — rendered next to the "new" pill.
    const freshRow = within(list).getByText("basis-div-7d-rvb").closest(".imp-row");
    expect(freshRow).not.toBeNull();
    expect(freshRow.textContent).toMatch(/new/);
  });

  it("Feature importance section is hidden when backend reports nothing", async () => {
    const jobNoImp = { ...COMPLETE_JOB_WITH_DETAIL, feature_importance: [] };
    global.fetch = makeFetchRouter({
      jobsList: [jobNoImp],
      jobOverrides: { "job-detail-1": jobNoImp },
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByTestId("ml-val-ic-section")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("ml-importance-section")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ml-importance-empty")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ml-importance-list")).not.toBeInTheDocument();
  });

  it("Feature importance accepts the legacy top_features shape (no mock fallback)", async () => {
    const legacyJob = {
      ...COMPLETE_JOB_WITH_DETAIL,
      feature_importance: undefined,
      top_features: [
        { name: "alpha-1", importance: 0.20 },
        { name: "alpha-2", importance: 0.10 },
      ],
    };
    global.fetch = makeFetchRouter({
      jobsList: [legacyJob],
      jobOverrides: { "job-detail-1": legacyJob },
    });
    renderView();

    const list = await screen.findByTestId("ml-importance-list");
    const rows = within(list).getAllByTestId(/^ml-importance-row-/);
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain("alpha-1");
    expect(rows[0].textContent).toMatch(/20\.0%/);
  });
});

describe("MLTrainingView — hidden manual training controls", () => {
  beforeEach(() => {
    if (!global.fetch) global.fetch = vi.fn();
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("does not render Templates, New training run, or composer drawers", async () => {
    global.fetch = makeFetchRouter({
      jobsList: [COMPLETE_JOB],
      alphaPool: [{ id: "alpha-1", name: "accepted alpha" }],
      readiness: {
        compute_worker_configured: true,
        worker_auth_configured: true,
        instruments: [{ id: "okx_perp:BTC-USDT-SWAP" }],
        alpha_count: 1,
        warnings: [],
        suggested: {
          universe: ["okx_perp:BTC-USDT-SWAP"],
          worldview_train_start: "2024-01-01",
          worldview_train_end: "2024-06-01",
          label_type: "fwd_ret_48h",
          lookback_bars: 60,
        },
      },
    });
    renderView();

    await waitFor(() => {
      expect(screen.getByText("MCP controlled")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("ml-templates-btn")).toBeNull();
    expect(screen.queryByTestId("ml-templates-drawer")).toBeNull();
    expect(screen.queryByRole("button", { name: /New training run/i })).toBeNull();
    expect(screen.queryByTestId("ml-composer-drawer")).toBeNull();
    expect(screen.queryByText(/Configure a new training run/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /Queue training run/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Start$/i })).toBeNull();
  });
});
