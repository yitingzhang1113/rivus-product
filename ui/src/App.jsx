import React, { useCallback, useEffect, useRef, useState } from "react";
import { RivusLogo } from "./components/atoms";
import { useLocation, useNavigate } from "react-router-dom";
import ResizableSidebarLayout from "./components/layout/ResizableSidebarLayout";
import {
  checkAuthMe,
  completeMcpLogin,
  fetchAgentRuntimeSettings,
  invalidateWorldviewsCache,
  logoutUser,
} from "./api";
import LoginView from "./LoginView";
import DeviceApproveView from "./DeviceApproveView";
import SignUpView from "./SignUpView";
import ForgotPasswordView from "./ForgotPasswordView";
import ResetPasswordView from "./ResetPasswordView";
import LandingView from "./LandingView";
import AlphaPoolView from "./AlphaPoolView";
import MLTrainingView from "./MLTrainingView";
import WorldviewsView from "./WorldviewsView";
import SettingsView from "./SettingsView";
import StrategiesView from "./StrategiesView";
import { ThemeProvider, useTheme } from "./ThemeContext";
import ViewCache from "./components/ViewCache";
import {
  getStorageItem,
  removeStorageItem,
  setStorageItem,
} from "./safeStorage";

class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
    this.handleReload = this.handleReload.bind(this);
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error(error, info);
  }

  handleReload() {
    window.location.reload();
  }

  render() {
    if (this.state.error) {
      const message =
        (this.state.error && this.state.error.message) ||
        String(this.state.error);
      return (
        <div
          role="alert"
          style={{
            fontFamily: "var(--mono)",
            background: "color-mix(in srgb, var(--down) 12%, transparent)",
            color: "var(--down)",
            border:
              "1px solid color-mix(in srgb, var(--down) 35%, transparent)",
            padding: "12px 16px",
            margin: 16,
            borderRadius: "var(--r-md)",
            display: "flex",
            alignItems: "center",
            gap: 12,
            whiteSpace: "pre-wrap",
          }}
        >
          <span style={{ flex: 1 }}>Research workspace crashed: {message}</span>
          <button
            type="button"
            onClick={this.handleReload}
            className="btn btn-sm"
            style={{
              background: "var(--down)",
              color: "var(--on-accent)",
              borderColor: "transparent",
            }}
          >
            Reload
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}


export const APP_VIEW = {
  LANDING: "landing",
  DASHBOARD: "dashboard",
  ALPHA_POOL: "alpha-pool",
  ALPHA_CAMPAIGNS: "alpha-campaigns",
  ML_TRAINING: "ml-training",
  ML: "ml",
  ALPHAS: "alphas",
  DEPLOY: "strategies",
  STRATEGIES: "strategies",
  BACKTESTS: "backtests",
  WORLDVIEWS: "worldviews",
  SETTINGS: "settings",
  DEVICE: "device",
};

export const APP_ROUTE = {
  LANDING: "/landing",
  DASHBOARD: "/dashboard",
  ALPHA_POOL: "/alpha-pool",
  ALPHA_CAMPAIGNS: "/mining",
  ML_TRAINING: "/ml-training",
  STRATEGIES: "/strategies",
  BACKTESTS: "/backtests",
  WORLDVIEWS: "/worldviews",
  SETTINGS: "/settings",
};

export const APP_VIEW_ALIAS = {
  ML: APP_VIEW.ML,
  ALPHAS: APP_VIEW.ALPHAS,
};

const RESEARCH_VIEWS = new Set([
  APP_VIEW.LANDING,
  APP_VIEW.ALPHA_POOL,
  APP_VIEW.ALPHA_CAMPAIGNS,
  APP_VIEW.ML_TRAINING,
  APP_VIEW.WORLDVIEWS,
  APP_VIEW.SETTINGS,
  APP_VIEW.STRATEGIES,
]);

const NAV_ITEMS = [
  {
    group: "Workspace",
    items: [
      { id: APP_VIEW.LANDING, label: "MCP Service" },
      { id: APP_VIEW.WORLDVIEWS, label: "Worldviews" },
      { id: APP_VIEW.ALPHA_POOL, label: "Alpha Pool" },
      { id: APP_VIEW.ML_TRAINING, label: "ML Research" },
      { id: APP_VIEW.STRATEGIES, label: "Strategies" },
      { id: APP_VIEW.SETTINGS, label: "Settings" },
    ],
  },
];

const NOT_FOUND_VIEW = "not-found";

const FUNC_COMMANDS = {
  ALPHA: APP_VIEW.ALPHA_POOL,
  ALPHAS: APP_VIEW.ALPHA_POOL,
  MINE: APP_VIEW.ALPHA_POOL,
  MINING: APP_VIEW.ALPHA_POOL,
  POOL: APP_VIEW.ALPHA_POOL,
  ALPHAPOOL: APP_VIEW.ALPHA_POOL,
  ML: APP_VIEW.ML_TRAINING,
  "ML-TRAINING": APP_VIEW.ML_TRAINING,
  MLRESEARCH: APP_VIEW.ML_TRAINING,
  "ML-RESEARCH": APP_VIEW.ML_TRAINING,
  TRAIN: APP_VIEW.ML_TRAINING,
  TRAINING: APP_VIEW.ML_TRAINING,
  HOME: APP_VIEW.LANDING,
  MCP: APP_VIEW.LANDING,
  SERVICE: APP_VIEW.LANDING,
  LANDING: APP_VIEW.LANDING,
  WORLDVIEW: APP_VIEW.WORLDVIEWS,
  WORLDVIEWS: APP_VIEW.WORLDVIEWS,
  "WORLD-VIEW": APP_VIEW.WORLDVIEWS,
  "WORLD-VIEWS": APP_VIEW.WORLDVIEWS,
  SETTINGS: APP_VIEW.SETTINGS,
};

const VIEW_PATHS = {
  [APP_VIEW.LANDING]: APP_ROUTE.LANDING,
  [APP_VIEW.ALPHA_POOL]: APP_ROUTE.ALPHA_POOL,
  [APP_VIEW.ALPHA_CAMPAIGNS]: APP_ROUTE.ALPHA_CAMPAIGNS,
  [APP_VIEW.ML_TRAINING]: APP_ROUTE.ML_TRAINING,
  [APP_VIEW.WORLDVIEWS]: APP_ROUTE.WORLDVIEWS,
  [APP_VIEW.STRATEGIES]: APP_ROUTE.STRATEGIES,
  [APP_VIEW.SETTINGS]: "/settings",
  [APP_VIEW_ALIAS.ALPHAS]: APP_ROUTE.ALPHA_POOL,
  [APP_VIEW_ALIAS.ML]: APP_ROUTE.ML_TRAINING,
};

const PATH_TO_VIEW = {
  "/": APP_VIEW.LANDING,
  "/landing": APP_VIEW.LANDING,
  "/worldview": APP_VIEW.WORLDVIEWS,
  "/worldviews": APP_VIEW.WORLDVIEWS,
  "/alpha-pool": APP_VIEW.ALPHA_POOL,
  "/mining": APP_VIEW.ALPHA_POOL,
  "/ml-training": APP_VIEW.ML_TRAINING,
  "/strategies": APP_VIEW.STRATEGIES,
  "/settings": APP_VIEW.SETTINGS,
  "/device": APP_VIEW.DEVICE,
};

function viewFromLocation(location) {
  if (
    location.pathname === "/mining" &&
    new URLSearchParams(location.search || "").get("tab") === "campaigns"
  ) {
    return APP_VIEW.ALPHA_CAMPAIGNS;
  }
  return PATH_TO_VIEW[location.pathname] || null;
}

export function resolveViewPath(viewId, lastViewUrl = {}, currentSearch = "") {
  const canonicalView =
    viewId === APP_VIEW_ALIAS.ALPHAS
      ? APP_VIEW.ALPHA_POOL
      : viewId === APP_VIEW_ALIAS.ML
        ? APP_VIEW.ML_TRAINING
        : viewId;
  if (!VIEW_PATHS[canonicalView]) {
    throw new Error(`Unknown Rivus research view id: ${viewId}`);
  }
  if (canonicalView === APP_VIEW.ALPHA_POOL) {
    if (lastViewUrl[APP_VIEW.ALPHA_POOL]) return lastViewUrl[APP_VIEW.ALPHA_POOL];
    if (lastViewUrl[APP_VIEW.ALPHA_CAMPAIGNS]) return lastViewUrl[APP_VIEW.ALPHA_CAMPAIGNS];
  }
  if (lastViewUrl[canonicalView]) return lastViewUrl[canonicalView];
  const basePath = VIEW_PATHS[canonicalView];
  if (currentSearch && RESEARCH_VIEWS.has(canonicalView)) {
    const params = new URLSearchParams(
      currentSearch.startsWith("?") ? currentSearch.slice(1) : currentSearch,
    );
    const nextParams = new URLSearchParams();
    const worldviewId = params.get("worldview_id");
    if (worldviewId) nextParams.set("worldview_id", worldviewId);
    const suffix = nextParams.toString();
    if (!suffix) return basePath;
    return basePath.includes("?")
      ? `${basePath}&${suffix}`
      : `${basePath}?${suffix}`;
  }
  return basePath;
}

const VALID_CHAT_BACKENDS = ["claude_agent_sdk", "google_adk"];
const VALID_BILLING_MODES = ["system_credit", "byok"];
const VALID_AGENT_PROVIDERS = [
  "anthropic",
  "google",
  "vertex",
  "bedrock",
  "gateway",
  "groq",
  "deepseek",
  "glm",
  "kimi",
  "minimax",
  "qwen",
];
const DEFAULT_AGENT_MODEL = import.meta.env.VITE_RIVUS_AGENT_MODEL || "";
const MAX_LIVE_SESSIONS = Infinity;
const CHAT_STANDBY_SESSION_COUNT = 1;
const ACCENT_SWATCHES = {
  aqua: "#00B8D9",
};
const TOKEN_EXPIRES_AT_KEY = "rivus_token_expires_at";

function _base64UrlToUtf8(base64Url) {
  const padded = `${base64Url}`.replace(/-/g, "+").replace(/_/g, "/");
  const padLength = padded.length % 4;
  const withPadding = padLength ? padded + "=".repeat(4 - padLength) : padded;
  return atob(withPadding);
}

function _readAuthTokenExpiresAtMs() {
  const direct = Number(getStorageItem(TOKEN_EXPIRES_AT_KEY));
  if (Number.isFinite(direct) && direct > 0) return direct;
  const token = getStorageItem("rivus_jwt");
  if (typeof token !== "string" || !token.includes(".")) return null;
  const rawPayload = token.split(".")[1];
  if (!rawPayload) return null;
  try {
    const payload = JSON.parse(_base64UrlToUtf8(rawPayload));
    const exp = Number(payload?.exp);
    if (!Number.isFinite(exp) || exp <= 0) return null;
    return exp * 1000;
  } catch {
    return null;
  }
}

function _authTokenExpiredNow() {
  const expiresAt = _readAuthTokenExpiresAtMs();
  if (expiresAt == null) return true;
  return expiresAt <= Date.now();
}

function _readAuthComplete() {
  return (
    getStorageItem("rivus_auth_complete") === "1" &&
    Boolean(getStorageItem("rivus_jwt")) &&
    !_authTokenExpiredNow()
  );
}

function mcpStateFromLocation(location) {
  return new URLSearchParams(location.search || "").get("mcp_state") || "";
}

function userCodeFromLocation(location) {
  return new URLSearchParams(location.search || "").get("user_code") || "";
}

function isLoopbackRedirectUri(uri) {
  try {
    const url = new URL(uri);
    const hostname = url.hostname.toLowerCase();
    return (
      hostname === "localhost" ||
      hostname === "127.0.0.1" ||
      hostname === "[::1]" ||
      hostname === "::1"
    );
  } catch {
    return false;
  }
}

function McpAuthCompleteView({ redirectUri }) {
  return (
    <div className="login" data-testid="mcp-auth-complete">
      <div className="login-card">
        <div className="login-brand">
          <RivusLogo size={24} />
          <span className="brand-name">Rivus</span>
        </div>
        <div className="login-eyebrow accent">MCP authentication</div>
        <h1 className="login-title">Authentication complete</h1>
        <p className="login-sub">
          Rivus signed you in and is notifying your local MCP client.
        </p>
        <div className="login-success" role="status">
          You can return to your client.
        </div>
        <iframe
          title="MCP OAuth callback"
          data-testid="mcp-callback-iframe"
          src={redirectUri}
          style={{
            position: "absolute",
            width: 1,
            height: 1,
            border: 0,
            opacity: 0,
            pointerEvents: "none",
          }}
        />
      </div>
    </div>
  );
}

function _readChatBackend() {
  const stored = getStorageItem("rivus_backend");
  const trimmed = stored && stored.trim ? stored.trim() : "";
  if (!trimmed) return "";
  return VALID_CHAT_BACKENDS.includes(trimmed) ? trimmed : "";
}

function _readStoredApiKey() {
  if (typeof window === "undefined" || !window.sessionStorage) return "";
  return window.sessionStorage.getItem("rivus_api_key") || "";
}

function defaultProviderForBackend(backend) {
  if (backend === "google_adk") return "google";
  if (backend === "claude_agent_sdk") return "bedrock";
  return "anthropic";
}

function _readAgentModelConfig(backend) {
  const storedBilling = getStorageItem("rivus_agent_billing_mode");
  const billingMode = VALID_BILLING_MODES.includes(storedBilling)
    ? storedBilling
    : "system_credit";
  const storedProvider = getStorageItem("rivus_agent_provider");
  const provider = VALID_AGENT_PROVIDERS.includes(storedProvider)
    ? storedProvider
    : defaultProviderForBackend(backend);
  return {
    billing_mode: billingMode,
    provider,
    model: getStorageItem("rivus_agent_model") || DEFAULT_AGENT_MODEL,
    base_url: getStorageItem("rivus_agent_base_url") || "",
  };
}

function sanitizeAgentModelConfig(config, backend) {
  const provider = VALID_AGENT_PROVIDERS.includes(config?.provider)
    ? config.provider
    : defaultProviderForBackend(backend);
  const billingMode = VALID_BILLING_MODES.includes(config?.billing_mode)
    ? config.billing_mode
    : "system_credit";
  return {
    billing_mode: billingMode,
    provider,
    model: config?.model || "",
    base_url: config?.base_url || "",
  };
}

function modelConfigPayload(config, backend) {
  const sanitized = sanitizeAgentModelConfig(config, backend);
  const payload = {
    billing_mode: sanitized.billing_mode,
    provider: sanitized.provider,
  };
  if (sanitized.model.trim()) payload.model = sanitized.model.trim();
  return payload;
}

function providerAuthForBackend(backend, key, config) {
  const sanitized = sanitizeAgentModelConfig(config, backend);
  if (sanitized.billing_mode !== "byok") return null;
  if (!key || key.length === 0) return null;
  const providerAuth = { provider: sanitized.provider, api_key: key };
  if (sanitized.base_url.trim()) providerAuth.base_url = sanitized.base_url.trim();
  return providerAuth;
}


function _readUsername() {
  return getStorageItem("rivus_username") || "";
}

function AppShell() {
  const location = useLocation();
  const navigate = useNavigate();
  const activeView = viewFromLocation(location);
  const cacheViewId =
    activeView === APP_VIEW.ALPHA_CAMPAIGNS
      ? APP_VIEW.ALPHA_POOL
      : RESEARCH_VIEWS.has(activeView)
        ? activeView
        : APP_VIEW.ALPHA_POOL;
  const { theme, setTheme } = useTheme();
  const [authed, setAuthed] = useState(_readAuthComplete);
  const [authView, setAuthView] = useState("login");
  const [username, setUsername] = useState(_readUsername);
  // Write-only: accumulates `prev` for the config updaters below, which persist
  // each change to localStorage (where SettingsView reads it back).
  const [, setAgentModelConfig] = useState(() =>
    _readAgentModelConfig(_readChatBackend()),
  );
  const [apiKey, setApiKey] = useState(_readStoredApiKey);
  const [apiKeyRevision, setApiKeyRevision] = useState(0);
  const [token, setToken] = useState(null);
  const [funcInput, setFuncInput] = useState("");
  const [mlFocusJob, setMlFocusJob] = useState(null);
  const [mcpLoopbackRedirectUri, setMcpLoopbackRedirectUri] = useState("");
  const [mcpAuthError, setMcpAuthError] = useState(null);
  const lastApiKeyRef = useRef(apiKey);
  const mcpCompletionStateRef = useRef("");
  const funcRef = useRef(null);
  const lastViewUrl = useRef({});

  const handleMlFocusApplied = useCallback(() => setMlFocusJob(null), []);
  const dismissMcpAuthError = useCallback(() => setMcpAuthError(null), []);


  useEffect(() => {
    if (lastApiKeyRef.current === apiKey) return;
    lastApiKeyRef.current = apiKey;
    setApiKeyRevision((revision) => revision + 1);
  }, [apiKey]);

  const updateApiKey = useCallback((value) => {
    if (lastApiKeyRef.current !== value) {
      lastApiKeyRef.current = value;
      setApiKeyRevision((revision) => revision + 1);
    }
    setApiKey(value);
  }, []);

  const handleAgentBackendChange = useCallback((backend) => {
    if (!VALID_CHAT_BACKENDS.includes(backend)) return;
    setStorageItem("rivus_backend", backend);
    setAgentModelConfig((prev) => {
      const next = sanitizeAgentModelConfig(
        { ...prev, provider: defaultProviderForBackend(backend) },
        backend,
      );
      setStorageItem("rivus_agent_provider", next.provider);
      setStorageItem("rivus_agent_billing_mode", next.billing_mode);
      setStorageItem("rivus_agent_model", next.model);
      setStorageItem("rivus_agent_base_url", next.base_url);
      return next;
    });
  }, []);

  const handleAgentModelConfigChange = useCallback(
    (partial) => {
      setAgentModelConfig((prev) => {
        const next = sanitizeAgentModelConfig(
          { ...prev, ...partial },
          _readChatBackend(),
        );
        setStorageItem("rivus_agent_provider", next.provider);
        setStorageItem("rivus_agent_billing_mode", next.billing_mode);
        setStorageItem("rivus_agent_model", next.model);
        setStorageItem("rivus_agent_base_url", next.base_url);
        return next;
      });
    },
    [],
  );

  const handleApiKeyChange = useCallback((value) => {
    updateApiKey(value);
    if (typeof window === "undefined" || !window.sessionStorage) return;
    if (value) {
      window.sessionStorage.setItem("rivus_api_key", value);
    } else {
      window.sessionStorage.removeItem("rivus_api_key");
    }
  }, [updateApiKey]);

  const goToView = useCallback(
    (viewId) => {
      const path = resolveViewPath(viewId, lastViewUrl.current, location.search);
      navigate(path);
    },
    [location.search, navigate],
  );

  useEffect(() => {
    const hash = (typeof window !== "undefined" && window.location.hash) || "";
    if (/[?&]token=/.test(hash)) {
      setAuthView("reset");
    }
  }, []);

  const completeMcpAuthorization = useCallback(
    async (state) => {
      if (!state || mcpCompletionStateRef.current === state) return;
      mcpCompletionStateRef.current = state;
      const body = await completeMcpLogin(state);
      if (typeof body?.redirect_uri !== "string" || body.redirect_uri === "") {
        throw new Error("MCP login completion did not return a redirect URI");
      }
      setMcpAuthError(null);
      if (isLoopbackRedirectUri(body.redirect_uri)) {
        setMcpLoopbackRedirectUri(body.redirect_uri);
        return;
      }
      window.location.assign(body.redirect_uri);
    },
    [],
  );

  useEffect(() => {
    if (!authed) return;
    const state = mcpStateFromLocation(location);
    if (!state) return;
    completeMcpAuthorization(state).catch((error) => {
      console.error("[rivus] failed to complete MCP login", error);
      setMcpAuthError(
        "MCP sign-in didn't complete. Please retry the connection from your MCP client.",
      );
      navigate(APP_ROUTE.LANDING, { replace: true });
    });
  }, [authed, completeMcpAuthorization, location, navigate]);

  useEffect(() => {
    const viewId = viewFromLocation(location);
    if (RESEARCH_VIEWS.has(viewId)) {
      const nextUrl = location.pathname + (location.search || "");
      lastViewUrl.current[viewId] = nextUrl;
      if (viewId === APP_VIEW.ALPHA_POOL || viewId === APP_VIEW.ALPHA_CAMPAIGNS) {
        lastViewUrl.current[APP_VIEW.ALPHA_POOL] = nextUrl;
      }
    }
  }, [location]);

  useEffect(() => {
    function onKey(e) {
      if (
        e.key === "/" &&
        document.activeElement?.tagName !== "INPUT" &&
        document.activeElement?.tagName !== "TEXTAREA"
      ) {
        e.preventDefault();
        funcRef.current?.focus();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const handleAuthComplete = useCallback(() => {
    invalidateWorldviewsCache();
    const restoredBackend = _readChatBackend();
    setAgentModelConfig(_readAgentModelConfig(restoredBackend));
    updateApiKey(_readStoredApiKey());
    setUsername(_readUsername());
    setAuthed(true);
    const state = mcpStateFromLocation(location);
    if (state) {
      completeMcpAuthorization(state).catch((error) => {
        console.error("[rivus] failed to complete MCP login", error);
        setMcpAuthError(
          "MCP sign-in didn't complete. Please retry the connection from your MCP client.",
        );
        navigate(APP_ROUTE.LANDING, { replace: true });
      });
      return;
    }
    // Resume the device-approval handoff: staying on /device?user_code=… renders
    // DeviceApproveView now that the session is authenticated (mirrors mcp_state).
    if (userCodeFromLocation(location)) {
      return;
    }
    navigate(APP_ROUTE.LANDING, { replace: true });
  }, [completeMcpAuthorization, location, navigate, updateApiKey]);

  const handleResetAuth = useCallback(() => {
    invalidateWorldviewsCache();
    const token = getStorageItem("rivus_jwt");
    const logoutPromise = token ? logoutUser() : Promise.resolve();
    removeStorageItem("rivus_auth_complete");
    removeStorageItem(TOKEN_EXPIRES_AT_KEY);
    removeStorageItem("rivus_backend");
    removeStorageItem("rivus_agent_provider");
    removeStorageItem("rivus_agent_billing_mode");
    removeStorageItem("rivus_agent_model");
    removeStorageItem("rivus_agent_base_url");
    removeStorageItem("rivus_jwt");
    removeStorageItem("rivus_user_id");
    removeStorageItem("rivus_username");
    removeStorageItem("rivus_last_session_id");
    if (typeof window !== "undefined" && window.sessionStorage) {
      window.sessionStorage.removeItem("rivus_api_key");
    }
    setToken(null);
    setAuthed(false);
    setUsername("");
    updateApiKey("");
    setAgentModelConfig(_readAgentModelConfig(""));
    setAuthView("login");
    setMcpLoopbackRedirectUri("");
    logoutPromise.catch(() => {});
  }, [updateApiKey]);

  useEffect(() => {
    if (!authed) return;
    checkAuthMe()
      .then((valid) => {
        if (!valid) handleResetAuth();
      })
      .catch(() => {});
  }, [authed, handleResetAuth]);

  useEffect(() => {
    window.addEventListener("rivus:unauthorized", handleResetAuth);
    return () =>
      window.removeEventListener("rivus:unauthorized", handleResetAuth);
  }, [handleResetAuth]);

  useEffect(() => {
    if (!authed) return;
    let cancelled = false;
    fetchAgentRuntimeSettings()
      .then((runtime) => {
        if (cancelled) return;
        if (!runtime?.backend) return;
        handleAgentBackendChange(runtime.backend);
        setAgentModelConfig((prev) => {
          const next = sanitizeAgentModelConfig(
            {
              ...prev,
              provider: runtime.provider,
              model: runtime.model,
              billing_mode: runtime.billing_mode,
            },
            runtime.backend,
          );
          setStorageItem("rivus_agent_provider", next.provider);
          setStorageItem("rivus_agent_billing_mode", next.billing_mode);
          setStorageItem("rivus_agent_model", next.model);
          return next;
        });
      })
      .catch((error) => {
        console.error("[rivus] failed to load agent runtime settings", error);
      });
    return () => {
      cancelled = true;
    };
  }, [authed, handleAgentBackendChange]);

  function handleFuncChange(e) {
    setFuncInput(e.target.value.toUpperCase());
  }

  function handleFuncKey(e) {
    if (e.key === "Enter") {
      const cmd = FUNC_COMMANDS[funcInput.trim()];
      if (cmd) {
        goToView(cmd);
        setFuncInput("");
        funcRef.current?.blur();
      }
    } else if (e.key === "Escape") {
      setFuncInput("");
      funcRef.current?.blur();
    }
  }

  function renderView() {
    if (!activeView) {
      return (
        <section
          data-testid="not-found-view"
          style={{
            display: "flex",
            minHeight: "100%",
            flexDirection: "column",
            justifyContent: "center",
            gap: 16,
            padding: 32,
          }}
        >
          <div className="kicker">404</div>
          <h1 style={{ margin: 0, fontSize: 28, letterSpacing: 0 }}>
            Route not found
          </h1>
          <p style={{ margin: 0, maxWidth: 520, color: "var(--ink-2)" }}>
            This Rivus frontend no longer serves legacy workspace routes.
          </p>
          <div className="row gap-6" style={{ flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => goToView(APP_VIEW.LANDING)}
            >
              MCP Service
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => goToView(APP_VIEW.ALPHA_POOL)}
            >
              Alpha Pool
            </button>
          </div>
        </section>
      );
    }
    return (
      <ViewCache
        activeId={cacheViewId}
        style={{
          display: "flex",
          flex: "1 1 auto",
          minHeight: 0,
          minWidth: 0,
          width: "100%",
        }}
      >
        <ViewCache.Panel id={APP_VIEW.LANDING}>
          <ErrorBoundary>
            <LandingView
              onOpenSettings={() => goToView(APP_VIEW.SETTINGS)}
            />
          </ErrorBoundary>
        </ViewCache.Panel>
        <ViewCache.Panel id={APP_VIEW.WORLDVIEWS}>
          <ErrorBoundary>
            <WorldviewsView />
          </ErrorBoundary>
        </ViewCache.Panel>
        <ViewCache.Panel id={APP_VIEW.ALPHA_POOL}>
          <ErrorBoundary>
            <AlphaPoolView
              setActiveView={goToView}
              active={cacheViewId === APP_VIEW.ALPHA_POOL}
            />
          </ErrorBoundary>
        </ViewCache.Panel>
        <ViewCache.Panel id={APP_VIEW.ML_TRAINING}>
          <ErrorBoundary>
            <MLTrainingView
              focusJobId={mlFocusJob?.id ?? null}
              onFocusApplied={handleMlFocusApplied}
              active={cacheViewId === APP_VIEW.ML_TRAINING}
            />
          </ErrorBoundary>
        </ViewCache.Panel>
        <ViewCache.Panel id={APP_VIEW.STRATEGIES}>
          <ErrorBoundary>
            <StrategiesView />
          </ErrorBoundary>
        </ViewCache.Panel>
        <ViewCache.Panel id={APP_VIEW.SETTINGS}>
          <ErrorBoundary>
            <SettingsView />
          </ErrorBoundary>
        </ViewCache.Panel>
      </ViewCache>
    );
  }

  if (!authed) {
    const onBackToLogin = () => setAuthView("login");
    if (authView === "signup") {
      return (
        <SignUpView
          onComplete={handleAuthComplete}
          onBackToLogin={onBackToLogin}
        />
      );
    }
    if (authView === "forgot") {
      return <ForgotPasswordView onBackToLogin={onBackToLogin} />;
    }
    if (authView === "reset") {
      const queryStr = window.location.hash.split("?")[1] || "";
      const resetToken = new URLSearchParams(queryStr).get("token") || "";
      return (
        <ResetPasswordView token={resetToken} onBackToLogin={onBackToLogin} />
      );
    }
    return (
      <LoginView
        onComplete={handleAuthComplete}
        onSignUp={() => setAuthView("signup")}
        onForgot={() => setAuthView("forgot")}
      />
    );
  }

  if (mcpLoopbackRedirectUri) {
    return <McpAuthCompleteView redirectUri={mcpLoopbackRedirectUri} />;
  }

  if (activeView === APP_VIEW.DEVICE) {
    return <DeviceApproveView userCode={userCodeFromLocation(location)} />;
  }

  const activeNavId =
    activeView === APP_VIEW.LANDING
      ? APP_VIEW.LANDING
      : activeView === APP_VIEW.SETTINGS
      ? APP_VIEW.SETTINGS
      : activeView === APP_VIEW.WORLDVIEWS
        ? APP_VIEW.WORLDVIEWS
      : activeView === APP_VIEW.ML_TRAINING
          ? APP_VIEW.ML_TRAINING
      : activeView === APP_VIEW.STRATEGIES
          ? APP_VIEW.STRATEGIES
          : activeView === APP_VIEW.ALPHA_POOL ||
              activeView === APP_VIEW.ALPHA_CAMPAIGNS
            ? APP_VIEW.ALPHA_POOL
            : null;

  return (
    <div className="shell">
      {mcpAuthError ? (
        <div className="error-banner" role="alert" data-testid="mcp-auth-error">
          {mcpAuthError}
          <button type="button" onClick={dismissMcpAuthError}>
            Dismiss
          </button>
        </div>
      ) : null}
      <header className="topbar">
        <RivusLogo size={18} />

        <input
          ref={funcRef}
          value={funcInput}
          onChange={handleFuncChange}
          onKeyDown={handleFuncKey}
          placeholder="MCP · MINING · ML · SETTINGS  ⏎"
          spellCheck={false}
          aria-label="Research command line"
          tabIndex={-1}
          style={{
            position: "absolute",
            width: 1,
            height: 1,
            overflow: "hidden",
            opacity: 0,
            pointerEvents: "none",
          }}
        />

        <div className="topbar-meta" style={{ marginLeft: "auto" }}>
          <button
            className="topbar-theme-toggle icon-btn"
            data-testid="topbar-theme-toggle"
            onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
            title={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
            aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
          >
            {theme === "dark" ? "☾" : "☀"}
          </button>
          <span
            data-testid="topbar-username"
            style={{
              fontFamily: "var(--mono)",
              fontSize: 11,
              color: "var(--ink-fade)",
              letterSpacing: "0.04em",
              userSelect: "none",
            }}
          >
            {username || "—"}
          </span>
          <button
            className="topbar-sign-out icon-btn"
            data-testid="topbar-signout"
            onClick={handleResetAuth}
            title="Sign out"
            aria-label="Sign out"
          >
            ⏻ <span style={{ marginLeft: 4 }}>Sign out</span>
          </button>
        </div>
      </header>

      <ResizableSidebarLayout
        className="shell-inner"
        storageKey="rivus-main-sidebar"
        sidebar={({ collapsed, toggleCollapsed }) => (
          <nav
            aria-label="Main"
            className={`sidebar${collapsed ? " sidebar-collapsed" : ""}`}
          >
            <div className="sidebar-toggle-row">
              <button
                aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
                className="sidebar-collapse-toggle"
                onClick={toggleCollapsed}
                title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
                type="button"
              >
                {collapsed ? ">" : "<"}
              </button>
            </div>
            {!collapsed &&
              NAV_ITEMS.map((group, gi) => (
                <div key={group.group || `g-${gi}`} className="nav-group">
                  {group.group && (
                    <div className="nav-group-label">{group.group}</div>
                  )}
                  {group.items.map((item) => (
                    <button
                      type="button"
                      key={item.id}
                      className={`nav-item${activeNavId === item.id ? " active" : ""}`}
                      aria-current={activeNavId === item.id ? "page" : undefined}
                      aria-label={`Open ${item.label} from main sidebar`}
                      onClick={() => goToView(item.id)}
                    >
                      <span>{item.label}</span>
                    </button>
                  ))}
                </div>
              ))}
            <div style={{ flex: 1 }} />
          </nav>
        )}
      >
        <main className="shell-body">{renderView()}</main>
      </ResizableSidebarLayout>

    </div>
  );
}

export default function App() {
  return (
    <ThemeProvider>
      <AppShell />
    </ThemeProvider>
  );
}

export function isStaleAutoConnectResolution(pendingResume, requestedRestoreSessionId) {
  return Boolean(pendingResume && pendingResume !== requestedRestoreSessionId);
}
