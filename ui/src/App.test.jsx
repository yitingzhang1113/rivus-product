import React from "react";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({
  checkAuthMe: vi.fn().mockResolvedValue(true),
  completeMcpLogin: vi.fn().mockResolvedValue({
    redirect_uri: "http://localhost/callback?code=rivus_mcp_test&state=state-1",
  }),
  fetchAgentRuntimeSettings: vi.fn().mockResolvedValue({
    backend: "claude_agent_sdk",
    provider: "anthropic",
    model: "claude-sonnet-4-6",
    billing_mode: "system_credit",
    options: {},
  }),
  fetchAlphas: vi.fn().mockResolvedValue({
    alphas: [{ slug: "alpha-momentum", name: "Momentum alpha", family: "Momentum" }],
  }),
  fetchMcpTools: vi.fn().mockResolvedValue([
    {
      name: "start_autoresearch",
      description: "Launch an alpha or ML research campaign.",
      page: "alpha",
      prompt: "Start research",
    },
  ]),
  fetchMLJobs: vi
    .fn()
    .mockResolvedValue({ jobs: [], compute_jobs: [], campaigns: [] }),
  fetchWorldviews: vi.fn().mockResolvedValue([
    { id: "crypto-core", name: "Crypto core" },
  ]),
  invalidateWorldviewsCache: vi.fn(),
  logoutUser: vi.fn().mockResolvedValue({}),
}));

vi.mock("./LoginView", () => ({
  default: ({ onComplete, onSignUp, onForgot }) => (
    <div data-testid="login-stub">
      <button onClick={onComplete}>Complete login</button>
      <button onClick={onSignUp}>Sign up</button>
      <button onClick={onForgot}>Forgot</button>
    </div>
  ),
}));
vi.mock("./SignUpView", () => ({
  default: () => <div data-testid="signup-stub" />,
}));
vi.mock("./ForgotPasswordView", () => ({
  default: () => <div data-testid="forgot-stub" />,
}));
vi.mock("./ResetPasswordView", () => ({
  default: () => <div data-testid="reset-stub" />,
}));
vi.mock("./AlphaPoolView", () => ({
  default: ({ active }) => (
    <div data-testid="alpha-pool-stub" data-active={active ? "true" : "false"} />
  ),
}));
vi.mock("./MLTrainingView", () => ({
  default: ({ active, focusJobId, onFocusApplied }) => (
    <div
      data-testid="ml-training-stub"
      data-active={active ? "true" : "false"}
      data-focus-job-id={focusJobId || ""}
    >
      {focusJobId && <button onClick={onFocusApplied}>focus applied</button>}
    </div>
  ),
}));
vi.mock("./StrategiesView", () => ({
  default: () => <div data-testid="strategies-stub" />,
}));
vi.mock("./StrategyTuningView", () => ({
  default: ({ initialStrategyId }) => (
    <div
      data-testid="strategy-tuning-stub"
      data-initial-strategy-id={initialStrategyId || ""}
    />
  ),
}));
vi.mock("./WorldviewsView", () => ({
  default: () => <div data-testid="worldviews-stub" />,
}));
vi.mock("./SettingsView", () => ({
  default: () => <div data-testid="settings-stub" />,
}));
import App, {
  APP_ROUTE,
  APP_VIEW,
  resolveViewPath,
} from "./App";
import * as api from "./api";

function renderApp(route = "/") {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <App />
    </MemoryRouter>,
  );
}

function configuredDefaultBackend() {
  return "google_adk";
}

function mockAgentRuntime(runtime) {
  api.fetchAgentRuntimeSettings.mockResolvedValue({
    backend: runtime.backend,
    provider: runtime.provider,
    model: runtime.model,
    billing_mode: runtime.billing_mode || "system_credit",
    options: {},
  });
}

describe("App — research-only shell", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    window.localStorage.setItem("rivus_auth_complete", "1");
    window.localStorage.setItem("rivus_username", "researcher");
    // Since PR #959, _readAuthComplete() also requires a stored, unexpired
    // rivus_jwt (7-day TTL enforcement) -- mirror what LoginView.completeLogin
    // persists on a real login so the shell renders authenticated by default.
    window.localStorage.setItem("rivus_jwt", "jwt-for-test");
    window.localStorage.setItem(
      "rivus_token_expires_at",
      String(Date.now() + 7 * 24 * 60 * 60 * 1000),
    );
    vi.clearAllMocks();
    api.checkAuthMe.mockResolvedValue(true);
    api.fetchAgentRuntimeSettings.mockResolvedValue({
      backend: configuredDefaultBackend(),
      provider: configuredDefaultBackend() === "google_adk" ? "google" : "anthropic",
      model:
        configuredDefaultBackend() === "google_adk"
          ? "gemini-2.5-pro"
          : "claude-sonnet-4-6",
      billing_mode: "system_credit",
      options: {},
    });
    api.fetchMLJobs.mockResolvedValue({
      jobs: [],
      compute_jobs: [],
      campaigns: [],
    });
    api.completeMcpLogin.mockResolvedValue({
      redirect_uri: "http://localhost/callback?code=rivus_mcp_test&state=state-1",
    });
    api.logoutUser.mockResolvedValue({});
  });

  afterEach(() => {
    cleanup();
  });

  it("does not render the market-open UTC clock in the topbar", async () => {
    renderApp("/");

    await screen.findByTestId("landing-view");
    const pageText = document.body.textContent || "";

    expect(pageText).not.toMatch(/MARKETS OPEN/i);
    expect(pageText).not.toMatch(/\b\d{2}:\d{2}:\d{2}\s+UTC\b/);
  });

  it("shows only active workspace views in the sidebar", async () => {
    const { container } = renderApp("/");

    await screen.findByTestId("landing-view");
    const sidebarText = container.querySelector(".sidebar")?.textContent || "";
    const navGroup = container.querySelector(".nav-group");
    const navButtons = within(navGroup).getAllByRole("button");

    expect(sidebarText).toContain("MCP Service");
    expect(sidebarText).toContain("Worldviews");
    expect(sidebarText).toContain("Alpha Pool");
    expect(sidebarText).toContain("ML Research");
    expect(sidebarText).toContain("Strategies");
    expect(sidebarText).toContain("Settings");
    // Each nav button renders a single <span> containing the label.
    const navLabels = navButtons.map((button) => {
      const spans = button.querySelectorAll("span");
      return spans[spans.length - 1].textContent;
    });
    expect(navLabels).toEqual([
      "MCP Service",
      "Worldviews",
      "Alpha Pool",
      "ML Research",
      "Strategies",
      "Settings",
    ]);
    expect(sidebarText).not.toContain("Chat");
    expect(sidebarText).not.toContain("Dashboard");
    expect(sidebarText).not.toContain("Live");
    expect(sidebarText).not.toContain("Optimizer");
  });

  it("collapses and expands the reusable main sidebar", async () => {
    const { container } = renderApp("/");

    await screen.findByTestId("landing-view");
    expect(container.querySelector(".sidebar")?.textContent || "").toContain("MCP Service");
    expect(
      screen.getByRole("separator", { name: "Resize main sidebar" }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));

    expect(window.localStorage.getItem("rivus-main-sidebar:collapsed")).toBe("1");
    expect(container.querySelector(".sidebar")?.textContent || "").not.toContain("MCP Service");

    fireEvent.click(screen.getByRole("button", { name: "Expand sidebar" }));

    expect(window.localStorage.getItem("rivus-main-sidebar:collapsed")).toBe("0");
    expect(container.querySelector(".sidebar")?.textContent || "").toContain("MCP Service");
  });

  it("does not poll ML jobs without a stored Rivus token", async () => {
    renderApp("/");

    await screen.findByTestId("landing-view");

    expect(api.fetchMLJobs).not.toHaveBeenCalled();
  });

  it("does not poll ML jobs from the global app shell when a Rivus token is stored", async () => {
    window.localStorage.setItem("rivus_jwt", "jwt-for-test");

    renderApp("/");

    await screen.findByTestId("landing-view");

    expect(api.fetchMLJobs).not.toHaveBeenCalled();
  });

  it("re-persists the server-corrected agent provider, billing mode, and model to localStorage instead of the client-guessed default", async () => {
    mockAgentRuntime({
      backend: "claude_agent_sdk",
      provider: "vertex",
      model: "claude-sonnet-4-6",
      billing_mode: "byok",
    });

    renderApp("/");

    await screen.findByTestId("landing-view");

    await waitFor(() => {
      expect(window.localStorage.getItem("rivus_agent_provider")).toBe("vertex");
    });
    expect(window.localStorage.getItem("rivus_agent_billing_mode")).toBe("byok");
    expect(window.localStorage.getItem("rivus_agent_model")).toBe("claude-sonnet-4-6");
  });

  it("logs an error instead of silently swallowing a failed agent runtime settings fetch", async () => {
    const consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    api.fetchAgentRuntimeSettings.mockRejectedValueOnce(
      new Error("runtime-settings: 500"),
    );

    renderApp("/");

    await screen.findByTestId("landing-view");

    await waitFor(() => {
      expect(consoleErrorSpy).toHaveBeenCalledWith(
        "[rivus] failed to load agent runtime settings",
        expect.any(Error),
      );
    });

    consoleErrorSpy.mockRestore();
  });

  it.each(["/live", "/backtests", "/chat", "/dashboard"])(
    "does not route legacy frontend path %s into Chat",
    async (route) => {
      renderApp(route);

      await waitFor(() => {
        expect(screen.getByTestId("not-found-view")).toBeInTheDocument();
      });
      expect(screen.queryByTestId("chat-stub")).not.toBeInTheDocument();
      expect(screen.getByTestId("topbar-username")).toBeInTheDocument();
    },
  );

  it("routes / to the MCP service landing page", async () => {
    renderApp("/");

    await waitFor(() => {
      expect(screen.getByTestId("landing-view")).toBeInTheDocument();
    });
    expect(screen.getByText("Endpoint usage and recent history")).toBeInTheDocument();
    expect(screen.getByText("Subscription lifecycle")).toBeInTheDocument();
    expect(screen.getByTestId("topbar-username")).toBeInTheDocument();
  });

  it("routes /worldviews to Worldviews", async () => {
    renderApp("/worldviews");

    await waitFor(() => {
      expect(screen.getByTestId("worldviews-stub")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("chat-stub")).not.toBeInTheDocument();
    expect(screen.getByTestId("topbar-username")).toBeInTheDocument();
  });

  it("routes the ML sidebar item to ML Research", async () => {
    renderApp("/");

    fireEvent.click(await screen.findByText("ML Research"));
    await waitFor(() => {
      expect(screen.getByTestId("ml-training-stub")).toHaveAttribute(
        "data-active",
        "true",
      );
    });
  });

  it("routes kept sidebar items to Worldviews", async () => {
    renderApp("/");

    fireEvent.click(await screen.findByText("Worldviews"));
    await waitFor(() => {
      expect(screen.getByTestId("worldviews-stub")).toBeInTheDocument();
    });
  });

  it("keeps /alpha-pool on the Alpha Pool surface", async () => {
    renderApp("/alpha-pool?worldview_id=crypto-17-1d");

    await waitFor(() => {
      expect(screen.getByTestId("alpha-pool-stub")).toHaveAttribute(
        "data-active",
        "true",
      );
    });
    expect(screen.queryByTestId("login-stub")).not.toBeInTheDocument();
  });

  it("resolves only research navigation intents", () => {
    expect(resolveViewPath(APP_VIEW.LANDING)).toBe(APP_ROUTE.LANDING);
    expect(() => resolveViewPath(APP_VIEW.CHAT)).toThrow(
      "Unknown Rivus research view id",
    );
    expect(resolveViewPath(APP_VIEW.ALPHA_POOL)).toBe(APP_ROUTE.ALPHA_POOL);
    expect(resolveViewPath(APP_VIEW.ALPHA_CAMPAIGNS)).toBe(
      APP_ROUTE.ALPHA_CAMPAIGNS,
    );
    expect(resolveViewPath(APP_VIEW.ML_TRAINING)).toBe(
      APP_ROUTE.ML_TRAINING,
    );
    expect(() => resolveViewPath(APP_VIEW.DASHBOARD)).toThrow(
      "Unknown Rivus research view id",
    );
    expect(resolveViewPath(APP_VIEW.WORLDVIEWS)).toBe(APP_ROUTE.WORLDVIEWS);
    expect(resolveViewPath(APP_VIEW.STRATEGIES)).toBe(APP_ROUTE.STRATEGIES);
    expect(() => resolveViewPath(APP_VIEW.BACKTESTS)).toThrow(
      "Unknown Rivus research view id",
    );
    expect(
      resolveViewPath(APP_VIEW.ALPHA_POOL, {}, "?worldview_id=crypto-17-1d"),
    ).toBe(`${APP_ROUTE.ALPHA_POOL}?worldview_id=crypto-17-1d`);
    expect(
      resolveViewPath(
        APP_VIEW.ALPHA_POOL,
        {},
        "?worldview_id=crypto-17-1d&tab=campaigns",
      ),
    ).toBe(`${APP_ROUTE.ALPHA_POOL}?worldview_id=crypto-17-1d`);
    expect(
      resolveViewPath(
        APP_VIEW.ML_TRAINING,
        {},
        "?worldview_id=crypto-17-1d&tab=campaigns",
      ),
    ).toBe(`${APP_ROUTE.ML_TRAINING}?worldview_id=crypto-17-1d`);
    expect(
      resolveViewPath(
        APP_VIEW.ALPHA_CAMPAIGNS,
        {},
        "?worldview_id=crypto-17-1d",
      ),
    ).toBe(`${APP_ROUTE.ALPHA_CAMPAIGNS}?worldview_id=crypto-17-1d`);
    expect(
      resolveViewPath(
        APP_VIEW.ALPHA_POOL,
        { [APP_VIEW.ALPHA_POOL]: "/alpha-pool?worldview_id=saved" },
        "?worldview_id=current",
      ),
    ).toBe("/alpha-pool?worldview_id=saved");
    expect(
      resolveViewPath(
        APP_VIEW.ALPHA_POOL,
        {
          [APP_VIEW.ALPHA_CAMPAIGNS]:
            "/mining?tab=campaigns&worldview_id=saved",
        },
        "?worldview_id=current",
      ),
    ).toBe("/mining?tab=campaigns&worldview_id=saved");
    expect(() => resolveViewPath("not-a-real-view")).toThrow(
      /Unknown Rivus research view id: not-a-real-view/,
    );
  });

  it("logs out by clearing stored auth state", async () => {
    renderApp("/mining");

    fireEvent.click(await screen.findByTestId("topbar-signout"));
    await waitFor(() => {
      expect(window.localStorage.getItem("rivus_auth_complete")).toBeNull();
    });
    expect(await screen.findByTestId("login-stub")).toBeInTheDocument();
  });

  it("leaves the research shell immediately on unauthorized API events", async () => {
    api.logoutUser.mockReturnValue(new Promise(() => {}));
    renderApp("/alpha-pool?worldview_id=crypto-17-1d");

    await screen.findByTestId("alpha-pool-stub");
    window.dispatchEvent(new CustomEvent("rivus:unauthorized"));

    await waitFor(() => {
      expect(screen.getByTestId("login-stub")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("alpha-pool-stub")).not.toBeInTheDocument();
    expect(window.localStorage.getItem("rivus_auth_complete")).toBeNull();
  });

  it("completes MCP login with a loopback callback without leaving Rivus", async () => {
    window.localStorage.clear();
    const originalLocation = window.location;
    const assign = vi.fn();
    delete window.location;
    window.location = { ...originalLocation, assign };

    try {
      renderApp("/login?mcp_state=state-1");

      fireEvent.click(await screen.findByText("Complete login"));

      await waitFor(() => {
        expect(api.completeMcpLogin).toHaveBeenCalledWith("state-1");
      });
      expect(assign).not.toHaveBeenCalled();
      expect(screen.getByTestId("mcp-auth-complete")).toBeInTheDocument();
      expect(screen.getByText("Authentication complete")).toBeInTheDocument();
      expect(screen.getByTestId("mcp-callback-iframe")).toHaveAttribute(
        "src",
        "http://localhost/callback?code=rivus_mcp_test&state=state-1",
      );
      expect(screen.queryByTestId("chat-stub")).not.toBeInTheDocument();
    } finally {
      window.location = originalLocation;
    }
  });

  it("completes MCP login with a non-loopback callback by navigating the top-level window", async () => {
    window.localStorage.clear();
    api.completeMcpLogin.mockResolvedValueOnce({
      redirect_uri: "https://client.example/callback?code=rivus_mcp_test&state=state-2",
    });
    const originalLocation = window.location;
    const assign = vi.fn();
    delete window.location;
    window.location = { ...originalLocation, assign };

    try {
      renderApp("/login?mcp_state=state-2");

      fireEvent.click(await screen.findByText("Complete login"));

      await waitFor(() => {
        expect(api.completeMcpLogin).toHaveBeenCalledWith("state-2");
      });
      expect(assign).toHaveBeenCalledWith(
        "https://client.example/callback?code=rivus_mcp_test&state=state-2",
      );
      expect(screen.queryByTestId("mcp-auth-complete")).not.toBeInTheDocument();
      expect(screen.queryByTestId("mcp-callback-iframe")).not.toBeInTheDocument();
    } finally {
      window.location = originalLocation;
    }
  });

  it("surfaces an error when MCP login completion fails (e.g. stale state)", async () => {
    window.localStorage.clear();
    api.completeMcpLogin.mockRejectedValueOnce(
      new Error("Failed to complete MCP login: 400"),
    );

    renderApp("/login?mcp_state=state-3");

    fireEvent.click(await screen.findByText("Complete login"));

    expect(await screen.findByTestId("mcp-auth-error")).toHaveTextContent(
      /MCP sign-in didn't complete/i,
    );
    expect(screen.queryByTestId("mcp-auth-complete")).not.toBeInTheDocument();
  });
});
