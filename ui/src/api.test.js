/**
 * Unit tests for src/api.js — specifically the `fetchAlphaPool(worldview_id?)`
 * contract used by AlphaPoolView's WorldviewChip wiring.
 *
 * The backend filter is keyed by the ``worldview_id`` query param. When the
 * arg is omitted, the URL must NOT include the param (so the server returns
 * the unfiltered active-worldview view, matching legacy behaviour).
 */

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import {
  approveDevice,
  fetchAuthConfig,
  fetchAlphaPool,
  fetchMlCampaigns,
  fetchResearch,
  reanalyzeAlphas,
  rivusFetch,
  loginWithGoogle,
} from "./api";

function mockFetchOk(body = { full_alpha: [], alpha_pool: [], summary: {} }) {
  return vi.spyOn(global, "fetch").mockResolvedValue({
    ok: true,
    json: async () => body,
  });
}

describe("fetchAlphaPool", () => {
  beforeEach(() => {
    // Each test installs its own mock.
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("omits the worldview_id query param when no arg is passed", async () => {
    const spy = mockFetchOk();
    await fetchAlphaPool();
    expect(spy).toHaveBeenCalledTimes(1);
    const url = spy.mock.calls[0][0];
    expect(url).toBe("/api/alpha-pool");
  });

  it("appends ?worldview_id=<id> when an id is passed", async () => {
    const spy = mockFetchOk();
    await fetchAlphaPool("wv-001");
    expect(spy).toHaveBeenCalledTimes(1);
    const url = spy.mock.calls[0][0];
    expect(url).toBe("/api/alpha-pool?worldview_id=wv-001");
  });

  it("URL-encodes worldview_id values that contain special characters", async () => {
    const spy = mockFetchOk();
    await fetchAlphaPool("wv with space/slash");
    const url = spy.mock.calls[0][0];
    // encodeURIComponent: space -> %20, slash -> %2F
    expect(url).toBe("/api/alpha-pool?worldview_id=wv%20with%20space%2Fslash");
  });

  it("passes pagination, sort, and stage params", async () => {
    const spy = mockFetchOk();
    await fetchAlphaPool("wv-001", {
      limit: 50,
      cursor: "100",
      sort: "-name",
      stage: "accepted",
      q: "needle alpha",
    });
    const url = spy.mock.calls[0][0];
    expect(url).toBe(
      "/api/alpha-pool?worldview_id=wv-001&limit=50&cursor=100&sort=-name&stage=accepted&q=needle%20alpha"
    );
  });

  it("returns the parsed JSON body", async () => {
    const body = {
      full_alpha: [{ id: "a1", worldview_id: "wv-001" }],
      alpha_pool: [],
      summary: { total: 1 },
      worldview_id: "wv-001",
    };
    mockFetchOk(body);
    const result = await fetchAlphaPool("wv-001");
    expect(result).toEqual(body);
  });

  it("throws when the fetch is not ok", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => ({}),
    });
    await expect(fetchAlphaPool()).rejects.toThrow(
      /Failed to fetch alpha pool/
    );
  });
});

describe("auth helpers", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("fetches auth config", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ google_client_id: "google-client" }),
    });

    await expect(fetchAuthConfig()).resolves.toEqual({ google_client_id: "google-client" });
    expect(global.fetch).toHaveBeenCalledWith("/auth/config");
  });

  it("posts Google credentials to /auth/google", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        token: "jwt-google",
        user_id: "u-google",
        username: "alice",
      }),
    });

    await expect(loginWithGoogle("google-id-token")).resolves.toEqual({
      token: "jwt-google",
      user_id: "u-google",
      username: "alice",
    });

    expect(global.fetch).toHaveBeenCalledWith("/auth/google", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ credential: "google-id-token" }),
    });
  });
});

describe("approveDevice", () => {
  beforeEach(() => {
    window.localStorage.setItem("rivus_jwt", "session-jwt");
  });

  afterEach(() => {
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("posts the user_code form-encoded with the session token, never a password", async () => {
    const spy = vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ status: "approved", user_code: "AB12CD34" }),
    });

    await expect(approveDevice("AB12CD34")).resolves.toEqual({
      status: "approved",
      user_code: "AB12CD34",
    });

    const [url, opts] = spy.mock.calls[0];
    expect(url).toBe("/mcp/device/approve");
    expect(opts.method).toBe("POST");
    expect(opts.headers).toEqual({ "X-Rivus-Token": "session-jwt" });
    expect(opts.body).toBeInstanceOf(URLSearchParams);
    expect(opts.body.toString()).toBe("user_code=AB12CD34");
  });

  it("throws loudly on a non-ok response", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({}),
    });

    await expect(approveDevice("AB12CD34")).rejects.toThrow(
      "Failed to approve device: 401",
    );
  });
});

describe("rivusFetch unauthorized handling", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it("does not force logout for anonymous 401 responses", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({}),
      text: async () => "",
    });
    const listener = vi.fn();
    window.addEventListener("rivus:unauthorized", listener);

    await rivusFetch("/api/ml/jobs", { headers: {} });

    expect(listener).not.toHaveBeenCalled();
    window.removeEventListener("rivus:unauthorized", listener);
  });

  it("still forces logout when a signed request is rejected", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({}),
      text: async () => "",
    });
    const listener = vi.fn();
    window.addEventListener("rivus:unauthorized", listener);

    await rivusFetch("/api/chat/sessions", {
      headers: { "X-Rivus-Token": "jwt-for-test" },
    });

    expect(listener).toHaveBeenCalledTimes(1);
    window.removeEventListener("rivus:unauthorized", listener);
  });

  it("treats ML job polling 401 responses as passive by default", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({}),
      text: async () => "",
    });
    const listener = vi.fn();
    window.addEventListener("rivus:unauthorized", listener);

    await rivusFetch("/api/ml/jobs", {
      headers: { "X-Rivus-Token": "jwt-for-test" },
    });

    expect(listener).not.toHaveBeenCalled();
    window.removeEventListener("rivus:unauthorized", listener);
  });

  it("can ignore signed 401 responses for passive background polling", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({}),
      text: async () => "",
    });
    const listener = vi.fn();
    window.addEventListener("rivus:unauthorized", listener);

    await rivusFetch("/api/ml/jobs", {
      headers: { "X-Rivus-Token": "jwt-for-test" },
      rivusLogoutOnUnauthorized: false,
    });

    expect(listener).not.toHaveBeenCalled();
    window.removeEventListener("rivus:unauthorized", listener);
  });
});

describe("reanalyzeAlphas", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("POSTs to /api/alphas/reanalyze with the alpha_ids + worldview_id body", async () => {
    const spy = vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ job_id: "abc", queued: 2, no_config: [] }),
      text: async () => "",
    });
    await reanalyzeAlphas(["FA-1", "FA-2"], "wv-001");
    expect(spy).toHaveBeenCalledTimes(1);
    const [url, opts] = spy.mock.calls[0];
    expect(url).toBe("/api/alphas/reanalyze");
    expect(opts.method).toBe("POST");
    const body = JSON.parse(opts.body);
    expect(body).toEqual({ alpha_ids: ["FA-1", "FA-2"], worldview_id: "wv-001" });
  });

  it("returns the parsed JSON response on success", async () => {
    const respBody = { job_id: "xyz", queued: 1, no_config: ["FA-bad"] };
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => respBody,
      text: async () => "",
    });
    const result = await reanalyzeAlphas(["FA-1"], "wv-001");
    expect(result).toEqual(respBody);
  });

  it("throws when the response is not ok", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 422,
      json: async () => ({}),
      text: async () => "alpha_ids must be non-empty",
    });
    await expect(reanalyzeAlphas([], "wv-001")).rejects.toThrow(
      /Failed to re-analyze alphas: 422/
    );
  });
});

// Bug UI-4: AlphaMiningView's "No campaigns yet" empty state was being
// hidden behind an ErrorState banner when `/research` returned 404 (e.g.
// for accounts whose worldview-scoped campaigns registry hasn't been
// provisioned yet under the layout introduced in PR #936). Treat 404 as
// an empty list so the empty state renders correctly and the "+ New
// campaign" affordance stays visible.
describe("fetchResearch", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("returns the parsed campaigns array on 200", async () => {
    const body = [{ id: "RC-A", status: "completed", worldview_id: "wv-1" }];
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => body,
    });
    const result = await fetchResearch();
    expect(result).toEqual(body);
  });

  it("scopes research campaigns by worldview_id when provided", async () => {
    const spy = vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => [],
    });

    await fetchResearch("crypto-17-1d");

    expect(spy).toHaveBeenCalledWith(
      "/api/research/campaigns?worldview_id=crypto-17-1d",
      expect.any(Object),
    );
  });

  it("appends ?worldview_id=<id> when a worldview filter is provided", async () => {
    const spy = vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => [],
    });
    await fetchResearch("crypto-17-1d");
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy.mock.calls[0][0]).toBe(
      "/api/research/campaigns?worldview_id=crypto-17-1d",
    );
  });

  it("returns [] when the server responds with 404 (missing registry)", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 404,
      json: async () => ({ detail: "Not found" }),
    });
    const result = await fetchResearch();
    expect(result).toEqual([]);
  });

  it("throws on non-404 server errors so the UI can surface a real failure", async () => {
    vi.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => ({}),
    });
    await expect(fetchResearch()).rejects.toThrow(
      /Failed to fetch research campaigns/
    );
  });
});

describe("campaign fetch helpers", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("scopes ML research campaigns by worldview_id", async () => {
    const spy = vi.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ campaigns: [] }),
    });

    await fetchMlCampaigns("crypto-17-1d");

    expect(spy).toHaveBeenCalledWith(
      "/api/research/ml-campaigns?worldview_id=crypto-17-1d",
      expect.any(Object),
    );
  });
});

