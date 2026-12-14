// Unit tests for the rivus-mcp-router pure proxy logic. Run with:
//   node --test infra/cloudflare/worker/mcp/test/rewrite.test.mjs
//
// These exercise the host-rewrite and path-classification contracts that make
// the edge advertise a consistent mcp.rivus.global issuer and stream the /mcp
// surface. They do NOT boot the Worker runtime (crypto.randomUUID / fetch are
// runtime-provided); buildOriginRequest is checked for URL + Host derivation
// only, which needs just the standard URL/Headers/Request globals node exposes.

import assert from "node:assert/strict";
import { test } from "node:test";

import { _internal } from "../src/index.js";

const ORIGIN = "ri-7a6e3fea47474dd2b131f2f75a182aab.ecs.us-east-1.on.aws";
const PUBLIC = "mcp.rivus.global";

test("isStreamingPath matches ONLY the bare streamable mount root, never OAuth sub-routes", () => {
  // The single streamable route is at the mount root only.
  assert.equal(_internal.isStreamingPath("/mcp"), true);
  assert.equal(_internal.isStreamingPath("/mcp/"), true);
  // Canonical, metadata-advertised OAuth endpoints live UNDER /mcp/ (issuer +
  // path) and MUST be buffered + rewritten, not streamed. Streaming these would
  // pass their bodies through unrewritten — leaking the origin host (and, for
  // /mcp/device, posting credentials to the raw origin) pre-cutover.
  assert.equal(_internal.isStreamingPath("/mcp/authorize"), false);
  assert.equal(_internal.isStreamingPath("/mcp/token"), false);
  assert.equal(_internal.isStreamingPath("/mcp/register"), false);
  assert.equal(_internal.isStreamingPath("/mcp/device"), false);
  assert.equal(_internal.isStreamingPath("/mcp/device/authorize"), false);
  assert.equal(
    _internal.isStreamingPath("/mcp/.well-known/oauth-authorization-server"),
    false,
  );
  // The RFC 8414 root AS-metadata alias ends in /mcp but is not the mount root.
  assert.equal(
    _internal.isStreamingPath("/.well-known/oauth-authorization-server/mcp"),
    false,
  );
  assert.equal(_internal.isStreamingPath("/register"), false);
  assert.equal(_internal.isStreamingPath("/"), false);
});

test("isOAuthStatePath matches state-creating OAuth paths at BOTH root and /mcp/ forms", () => {
  // Root-level aliases.
  assert.equal(_internal.isOAuthStatePath("/register"), true);
  assert.equal(_internal.isOAuthStatePath("/authorize"), true);
  assert.equal(_internal.isOAuthStatePath("/device"), true);
  assert.equal(_internal.isOAuthStatePath("/device/token"), true);
  // Canonical /mcp/-mounted forms the metadata actually advertises.
  assert.equal(_internal.isOAuthStatePath("/mcp/register"), true);
  assert.equal(_internal.isOAuthStatePath("/mcp/authorize"), true);
  assert.equal(_internal.isOAuthStatePath("/mcp/device"), true);
  assert.equal(_internal.isOAuthStatePath("/mcp/device/authorize"), true);
  // Not state-creating: the tool surface and token exchange.
  assert.equal(_internal.isOAuthStatePath("/mcp"), false);
  assert.equal(_internal.isOAuthStatePath("/mcp/"), false);
  assert.equal(_internal.isOAuthStatePath("/token"), false);
  assert.equal(_internal.isOAuthStatePath("/mcp/token"), false);
  assert.equal(
    _internal.isOAuthStatePath("/.well-known/oauth-authorization-server"),
    false,
  );
});

test("rewriteHost swaps every origin-host occurrence for the public host", () => {
  const metadata = JSON.stringify({
    issuer: `https://${ORIGIN}/mcp`,
    authorization_endpoint: `https://${ORIGIN}/authorize`,
    token_endpoint: `https://${ORIGIN}/token`,
    registration_endpoint: `https://${ORIGIN}/register`,
  });
  const out = _internal.rewriteHost(metadata, ORIGIN, PUBLIC);
  const parsed = JSON.parse(out);
  assert.equal(parsed.issuer, `https://${PUBLIC}/mcp`);
  assert.equal(parsed.authorization_endpoint, `https://${PUBLIC}/authorize`);
  assert.equal(parsed.token_endpoint, `https://${PUBLIC}/token`);
  assert.equal(parsed.registration_endpoint, `https://${PUBLIC}/register`);
  assert.ok(!out.includes(ORIGIN));
});

test("rewriteHost handles JSON-escaped slashes and is idempotent post-flip", () => {
  const escaped = `{"verification_uri":"https:\\/\\/${ORIGIN}\\/device"}`;
  const out = _internal.rewriteHost(escaped, ORIGIN, PUBLIC);
  assert.ok(out.includes(`https:\\/\\/${PUBLIC}\\/device`));

  // Post env-flip the body already contains the public host — rewrite is a no-op.
  const alreadyPublic = `{"issuer":"https://${PUBLIC}/mcp"}`;
  assert.equal(_internal.rewriteHost(alreadyPublic, ORIGIN, PUBLIC), alreadyPublic);
});

test("rewriteHost tolerates empty/undefined bodies", () => {
  assert.equal(_internal.rewriteHost("", ORIGIN, PUBLIC), "");
  assert.equal(_internal.rewriteHost(undefined, ORIGIN, PUBLIC), undefined);
});

test("rewriteHostBearingHeaders rewrites WWW-Authenticate + Location, leaves others", () => {
  const headers = new Headers();
  headers.set(
    "www-authenticate",
    `Bearer resource_metadata="https://${ORIGIN}/.well-known/oauth-protected-resource/mcp"`,
  );
  headers.set("location", `https://${ORIGIN}/login?state=abc`);
  headers.set("content-type", "application/json");

  _internal.rewriteHostBearingHeaders(headers, ORIGIN, PUBLIC);

  assert.equal(
    headers.get("www-authenticate"),
    `Bearer resource_metadata="https://${PUBLIC}/.well-known/oauth-protected-resource/mcp"`,
  );
  assert.equal(headers.get("location"), `https://${PUBLIC}/login?state=abc`);
  // Non-host-bearing headers are untouched.
  assert.equal(headers.get("content-type"), "application/json");
});

test("buildOriginRequest targets the ri-hash origin, drops inbound Host, preserves path+query+method", () => {
  const incoming = new Request("https://mcp.rivus.global/mcp?foo=bar", {
    method: "POST",
    headers: { host: "mcp.rivus.global", authorization: "Bearer t0ken" },
  });
  const originReq = _internal.buildOriginRequest(incoming, ORIGIN, "req-1");
  const originUrl = new URL(originReq.url);

  assert.equal(originUrl.host, ORIGIN);
  assert.equal(originUrl.pathname, "/mcp");
  assert.equal(originUrl.search, "?foo=bar");
  assert.equal(originReq.method, "POST");
  assert.equal(originReq.redirect, "manual");
  // Inbound Host is dropped so the runtime derives Host from the origin URL.
  assert.equal(originReq.headers.get("host"), null);
  // Other headers (auth) are preserved to the origin.
  assert.equal(originReq.headers.get("authorization"), "Bearer t0ken");
  assert.equal(originReq.headers.get("x-forwarded-host"), "mcp.rivus.global");
});

test("buildOriginRequest stamps X-Rivus-Client-IP from CF-Connecting-IP and strips client-supplied identity headers", () => {
  const incoming = new Request("https://mcp.rivus.global/register", {
    method: "POST",
    headers: {
      "cf-connecting-ip": "203.0.113.7",
      // A client trying to spoof its source IP — both must be dropped so the
      // origin only ever sees the Worker-stamped, Cloudflare-verified value.
      "x-forwarded-for": "1.2.3.4",
      "x-rivus-client-ip": "9.9.9.9",
    },
  });
  const originReq = _internal.buildOriginRequest(incoming, ORIGIN, "req-2");

  assert.equal(originReq.headers.get("x-rivus-client-ip"), "203.0.113.7");
  assert.equal(originReq.headers.get("x-forwarded-for"), null);
});

test("buildOriginRequest omits X-Rivus-Client-IP when CF-Connecting-IP is absent", () => {
  const incoming = new Request("https://mcp.rivus.global/register", {
    method: "POST",
    headers: { "x-rivus-client-ip": "9.9.9.9" },
  });
  const originReq = _internal.buildOriginRequest(incoming, ORIGIN, "req-3");
  // No Cloudflare IP to stamp, and the client-supplied copy is still stripped —
  // the origin sees no trusted header and fails open rather than trusting a spoof.
  assert.equal(originReq.headers.get("x-rivus-client-ip"), null);
});

test("buildOriginRequest injects X-Rivus-Edge-Auth from the env secret binding", () => {
  const incoming = new Request("https://mcp.rivus.global/mcp", { method: "GET" });
  const originReq = _internal.buildOriginRequest(incoming, ORIGIN, "req-4", {
    RIVUS_EDGE_ORIGIN_SECRET: "test-edge-secret",
  });
  assert.equal(originReq.headers.get("x-rivus-edge-auth"), "test-edge-secret");
});

test("buildOriginRequest strips a client-supplied X-Rivus-Edge-Auth copy", () => {
  const incoming = new Request("https://mcp.rivus.global/mcp", {
    method: "GET",
    headers: { "x-rivus-edge-auth": "attacker-guessed-value" },
  });
  // With a real secret binding configured, the client-supplied copy is
  // overwritten — never forwarded to the origin.
  const originReqWithSecret = _internal.buildOriginRequest(incoming, ORIGIN, "req-5", {
    RIVUS_EDGE_ORIGIN_SECRET: "real-secret",
  });
  assert.equal(originReqWithSecret.headers.get("x-rivus-edge-auth"), "real-secret");

  // Even with NO secret binding configured (env absent), the client-supplied
  // copy is still stripped — never passed through, mirroring the rigor of the
  // X-Rivus-Client-IP strip above.
  const originReqNoSecret = _internal.buildOriginRequest(incoming, ORIGIN, "req-6", {});
  assert.equal(originReqNoSecret.headers.get("x-rivus-edge-auth"), null);
});

test("originFetchFailedResponse returns a diagnosable 502 carrying the edge headers", async () => {
  const request = new Request("https://mcp.rivus.global/mcp/login/complete", {
    method: "POST",
  });
  const response = _internal.originFetchFailedResponse("req-7", request, "/mcp/login/complete");
  assert.equal(response.status, 502);
  assert.equal(response.headers.get("x-rivus-edge-router"), "rivus-mcp-router");
  assert.equal(response.headers.get("x-rivus-edge-request-id"), "req-7");
  assert.equal(response.headers.get("x-content-type-options"), "nosniff");
  assert.match(await response.text(), /origin request failed/);
});

test("isMcpCorsPath mirrors rivus/mcp/cors.py's is_mcp_cors_path exactly", () => {
  assert.equal(_internal.isMcpCorsPath("/mcp"), true);
  assert.equal(_internal.isMcpCorsPath("/mcp/"), true);
  assert.equal(_internal.isMcpCorsPath("/mcp/login/complete"), true);
  assert.equal(_internal.isMcpCorsPath("/mcp/authorize"), true);
  assert.equal(_internal.isMcpCorsPath("/.well-known/oauth-authorization-server"), true);
  assert.equal(_internal.isMcpCorsPath("/auth/me"), false);
  assert.equal(_internal.isMcpCorsPath("/api/settings/agent-runtime"), false);
  assert.equal(_internal.isMcpCorsPath("/"), false);
});

test("mcpCorsHeadersFor reflects the caller's Origin without Allow-Credentials, matching the origin's credential-free MCP policy", () => {
  const withOrigin = new Request("https://mcp.rivus.global/mcp/login/complete", {
    method: "POST",
    headers: { Origin: "https://app.rivus.global" },
  });
  const headers = _internal.mcpCorsHeadersFor(withOrigin, "/mcp/login/complete");
  assert.equal(headers["Access-Control-Allow-Origin"], "https://app.rivus.global");
  assert.equal(headers["Vary"], "Origin");
  assert.equal("Access-Control-Allow-Credentials" in headers, false);
});

test("mcpCorsHeadersFor returns null off the CORS-owned surface or without an Origin header", () => {
  const noOrigin = new Request("https://mcp.rivus.global/mcp/login/complete", { method: "POST" });
  assert.equal(_internal.mcpCorsHeadersFor(noOrigin, "/mcp/login/complete"), null);

  const offSurface = new Request("https://mcp.rivus.global/auth/me", {
    headers: { Origin: "https://app.rivus.global" },
  });
  assert.equal(_internal.mcpCorsHeadersFor(offSurface, "/auth/me"), null);
});

test("originFetchFailedResponse carries CORS headers so a cross-origin browser fetch() can actually read the 502 instead of seeing an opaque network failure", async () => {
  const request = new Request("https://mcp.rivus.global/mcp/login/complete", {
    method: "POST",
    headers: { Origin: "https://app.rivus.global" },
  });
  const response = _internal.originFetchFailedResponse("req-8", request, "/mcp/login/complete");
  assert.equal(response.headers.get("access-control-allow-origin"), "https://app.rivus.global");
});
