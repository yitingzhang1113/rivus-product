// rivus-mcp-router — Cloudflare Worker reverse-proxy fronting the prod Rivus MCP
// server at mcp.rivus.global.
//
// WHY THIS EXISTS
// The single prod MCP task runs on ECS Express at a bare
// ri-<hash>.ecs.us-east-1.on.aws origin whose gateway routes strictly by Host
// header and 404s any other Host. Putting it behind Cloudflare needs the origin
// Host rewritten to that ri-hash name. Cloudflare's declarative Origin Rules
// Host-header override is Enterprise-only, so on this zone's Free plan (PR #813
// reverted the declarative attempt) a Worker does the rewrite instead: it
// fetches the ri-hash origin URL directly, which sets Host to the origin host
// automatically.
//
// This is a SEPARATE worker from rivus-edge-router (which fronts the app/api on
// Cloud Run) on purpose: different origin, unique Host-rewrite + OAuth-URL
// rewrite concerns, and blast-radius isolation from the app-critical path.
//
// WEBSOCKET UPGRADES
// The origin also serves WebSocket endpoints under /ws/* (see
// isWebSocketUpgrade below). These are forwarded like any other request via
// buildOriginRequest, and a successful 101 upgrade response is returned
// untouched — see the comment at the `upstreamResponse.webSocket` check for
// why that response can never be rewritten or buffered.

const SECURITY_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "X-Frame-Options": "DENY",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
};

// Response headers that can carry an absolute URL back to the client and are
// acted on programmatically (redirects + RFC 9728 protected-resource discovery).
// These are rewritten even on the streaming path, where the body is untouched.
const HOST_BEARING_RESPONSE_HEADERS = ["location", "www-authenticate", "link"];

// OAuth state-creating paths — dynamic client registration, the authorization
// endpoint, and the device flow. Rate-limited as in-Worker defense-in-depth.
// The MCP SDK mounts these OAuth routes INSIDE the /mcp sub-app AND advertises
// them at the issuer path (issuer = https://host/mcp), so the canonical,
// metadata-driven endpoints a compliant client uses are /mcp/register,
// /mcp/authorize, /mcp/device/* — not only the root-level aliases. Both forms
// must be covered. The bare /mcp streamable surface is deliberately excluded so
// a normal client session is never throttled.
const OAUTH_STATE_PATH_PREFIXES = [
  "/register",
  "/authorize",
  "/device",
  "/mcp/register",
  "/mcp/authorize",
  "/mcp/device",
];

// The MCP streamable-HTTP surface. The SDK registers a SINGLE streamable route
// at the mount root (streamable_http_path="/" mounted at /mcp), so the only
// streaming paths are exactly /mcp and /mcp/. Every deeper /mcp/<sub> path is a
// co-mounted OAuth/metadata route (/mcp/authorize, /mcp/token, /mcp/register,
// /mcp/device/*, /mcp/.well-known/*, /mcp/login*) that MUST be buffered +
// host-rewritten, not streamed. Responses on the true streaming surface may be
// a long-lived SSE listen-stream (GET) or chunked JSON — never buffered.
function isStreamingPath(pathname) {
  return pathname === "/mcp" || pathname === "/mcp/";
}

function isOAuthStatePath(pathname) {
  return OAUTH_STATE_PATH_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}

// Mirrors rivus/mcp/cors.py's MCP_CORS_EXACT_PATHS / MCP_CORS_PREFIXES /
// is_mcp_cors_path exactly — keep both in sync on change. The origin's
// McpCorsMiddleware reflects Origin + sets Access-Control-Allow-* ONLY on
// responses that reach the ASGI app. Any response this Worker synthesizes
// itself (rate-limited 429, misconfigured-origin 500, origin-fetch-failed
// 502) never touches that middleware, so without this mirror it carries no
// CORS headers at all — a cross-origin browser fetch() to a CORS-owned path
// with no Access-Control-Allow-Origin on the response is reported to JS as
// a bare `TypeError: Failed to fetch`, the real status invisible to the
// caller. This bit POST /mcp/login/complete in prod on 2026-08-24: the
// short-circuited response (then a 503, now a diagnosable 502) was
// correctly generated, but neither carried CORS headers, so the app UI
// only ever saw "Failed to fetch", never the actual status or the
// structured log this file now emits.
const MCP_CORS_EXACT_PATHS = new Set(["/mcp"]);
const MCP_CORS_PREFIXES = ["/mcp/", "/.well-known/oauth-"];
const MCP_CORS_ALLOW_HEADERS =
  "Authorization, Content-Type, Accept, MCP-Protocol-Version, MCP-Session-Id, " +
  "X-Rivus-MCP-Target, X-Rivus-Token";
const MCP_CORS_EXPOSE_HEADERS = "MCP-Session-Id, WWW-Authenticate";
const MCP_CORS_ALLOW_METHODS = "DELETE, GET, HEAD, OPTIONS, POST";

function isMcpCorsPath(pathname) {
  return (
    MCP_CORS_EXACT_PATHS.has(pathname) ||
    MCP_CORS_PREFIXES.some((prefix) => pathname.startsWith(prefix))
  );
}

// Reflect the caller's Origin on the Worker's own synthesized responses for
// CORS-owned paths — never Allow-Credentials, matching the origin's
// credential-free policy. Returns null when the path isn't CORS-owned or the
// request carries no Origin (same-origin / non-browser caller), so callers
// apply this conditionally rather than unconditionally overwriting headers.
function mcpCorsHeadersFor(request, pathname) {
  if (!isMcpCorsPath(pathname)) {
    return null;
  }
  const origin = request.headers.get("Origin");
  if (!origin) {
    return null;
  }
  return {
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Methods": MCP_CORS_ALLOW_METHODS,
    "Access-Control-Allow-Headers": MCP_CORS_ALLOW_HEADERS,
    "Access-Control-Expose-Headers": MCP_CORS_EXPOSE_HEADERS,
    Vary: "Origin",
  };
}

function applyMcpCorsHeaders(headers, request, pathname) {
  const corsHeaders = mcpCorsHeadersFor(request, pathname);
  if (!corsHeaders) {
    return headers;
  }
  for (const [name, value] of Object.entries(corsHeaders)) {
    headers.set(name, value);
  }
  return headers;
}

// A WebSocket upgrade request, per RFC 6455: the client sets `Upgrade:
// websocket` (case-insensitive per RFC 7230 token comparison). This is the
// single explicit signal used to route the request onto the passthrough path
// below — no other header (e.g. Connection) is consulted, so there is exactly
// one code path deciding "is this an upgrade".
function isWebSocketUpgrade(request) {
  const upgrade = request.headers.get("Upgrade");
  return !!upgrade && upgrade.toLowerCase() === "websocket";
}

// Rewrite every occurrence of the origin ri-hash host to the public host. URLs
// are `https://<host>/...`; the host substring itself has no slashes, so a plain
// global replace also fixes JSON-escaped (`https:\/\/host\/...`) forms. Post
// env-flip (RIVUS_MCP_PUBLIC_URL = https://mcp.rivus.global/mcp) the origin host
// no longer appears in responses, so this is a harmless no-op.
function rewriteHost(text, originHost, publicHost) {
  if (!text) {
    return text;
  }
  return text.split(originHost).join(publicHost);
}

function rewriteHostBearingHeaders(headers, originHost, publicHost) {
  for (const name of HOST_BEARING_RESPONSE_HEADERS) {
    const value = headers.get(name);
    if (value && value.includes(originHost)) {
      headers.set(name, rewriteHost(value, originHost, publicHost));
    }
  }
}

// Build the upstream request against the ri-hash origin. Dropping the inbound
// Host header makes the runtime derive Host from the origin URL (== the ri-hash
// name the gateway requires). redirect:"manual" keeps OAuth 3xx responses intact
// so the client — not the Worker — follows them.
function buildOriginRequest(request, originHost, requestId, env = {}) {
  const incomingUrl = new URL(request.url);
  const originUrl = new URL(
    incomingUrl.pathname + incomingUrl.search,
    `https://${originHost}`,
  );

  const headers = new Headers(request.headers);
  headers.delete("host");
  headers.set("X-Forwarded-Host", incomingUrl.host);
  headers.set("X-Forwarded-Proto", incomingUrl.protocol.replace(":", ""));
  headers.set("X-Rivus-Edge-Request-Id", requestId);

  // Stamp the real, Cloudflare-verified client IP into a dedicated header the
  // origin trusts for its per-IP /register limiter (ADR-064). We strip any
  // client-supplied X-Forwarded-For / X-Rivus-Client-IP FIRST so a client cannot
  // pre-set either — Cloudflare overwrites CF-Connecting-IP on ingress, so the
  // value we read here is the true edge-observed IP, not a client-chosen one. A
  // dedicated header (rather than relying on CF-Connecting-IP surviving this
  // Worker→origin subrequest) guarantees the origin receives a value it can key
  // on. When absent (should not happen behind Cloudflare) the origin fails open.
  headers.delete("x-forwarded-for");
  headers.delete("x-rivus-client-ip");
  const clientIp = request.headers.get("CF-Connecting-IP");
  if (clientIp) {
    headers.set("X-Rivus-Client-IP", clientIp);
  }

  // Prove to the origin that this subrequest actually transited this Worker
  // (ADR-066). Distinct from X-Rivus-Edge-Verify (a client-facing, CI-probe
  // WAF-bypass secret that is forwarded unchanged and therefore forgeable) —
  // this header's value is a Worker secret binding never exposed to clients.
  // Strip any client-supplied copy FIRST, same pattern as X-Rivus-Client-IP
  // above, so a direct caller can never forge edge-transit by guessing the
  // header name.
  headers.delete("x-rivus-edge-auth");
  if (env.RIVUS_EDGE_ORIGIN_SECRET) {
    headers.set("X-Rivus-Edge-Auth", env.RIVUS_EDGE_ORIGIN_SECRET);
  }

  return new Request(originUrl, {
    method: request.method,
    headers,
    body: request.body,
    redirect: "manual",
  });
}

function finalizeHeaders(headers, requestId) {
  headers.set("X-Rivus-Edge-Router", "rivus-mcp-router");
  headers.set("X-Rivus-Edge-Request-Id", requestId);
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) {
    headers.set(name, value);
  }
  return headers;
}

// Streaming path: pass the body straight through (no buffering — an SSE
// listen-stream would otherwise hang and grow unbounded). Only rewrite the
// host-bearing headers, notably WWW-Authenticate, whose resource_metadata URL
// the client uses to discover the OAuth server — it must point at the edge.
function streamResponse(upstreamResponse, originHost, publicHost, requestId) {
  const headers = new Headers(upstreamResponse.headers);
  rewriteHostBearingHeaders(headers, originHost, publicHost);
  finalizeHeaders(headers, requestId);
  return new Response(upstreamResponse.body, {
    status: upstreamResponse.status,
    statusText: upstreamResponse.statusText,
    headers,
  });
}

// OAuth surface: small responses (JSON metadata, HTML device page, 3xx). Buffer,
// rewrite the origin host in the body AND the host-bearing headers so the
// advertised issuer/endpoints stay consistent as mcp.rivus.global.
async function rewrittenResponse(upstreamResponse, originHost, publicHost, requestId) {
  const body = await upstreamResponse.text();
  const rewritten = rewriteHost(body, originHost, publicHost);

  const headers = new Headers(upstreamResponse.headers);
  rewriteHostBearingHeaders(headers, originHost, publicHost);
  // `.text()` returns the decoded body, and the length changed after rewrite —
  // drop the stale length + encoding so the runtime recomputes them for the new
  // (decoded, rewritten) body rather than mislabeling it.
  headers.delete("content-length");
  headers.delete("content-encoding");
  finalizeHeaders(headers, requestId);

  return new Response(rewritten, {
    status: upstreamResponse.status,
    statusText: upstreamResponse.statusText,
    headers,
  });
}

// The origin subrequest (fetch inside buildOriginRequest) can reject for
// reasons that have nothing to do with the origin itself — a transient edge
// network error, a dropped connection, etc. Without a catch around that
// fetch, the rejection propagates as an unhandled exception and the Workers
// runtime synthesizes its own opaque 503 with NO application-level log line,
// so the origin never even sees the request and the failure is
// undiagnosable after the fact. This is exactly what happened to
// POST /mcp/login/complete on 2026-08-24 (mcp-oauth-login-complete-503):
// origin logs showed every other request in the same window, including the
// preceding OPTIONS preflight, but the POST itself never arrived.
function originFetchFailedResponse(requestId, request, pathname) {
  const headers = new Headers({ "Content-Type": "text/plain; charset=utf-8" });
  finalizeHeaders(headers, requestId);
  applyMcpCorsHeaders(headers, request, pathname);
  return new Response("rivus-mcp-router: origin request failed", {
    status: 502,
    headers,
  });
}

// Best-effort in-Worker rate limit on the OAuth state-creating paths, keyed by
// client IP. Defense-in-depth only: the authoritative edge limiter is the WAF
// rate-limit rule (apply-hardening.mjs rivus_mcp_oauth_rate_limit), and the
// primary DoS fix is app-level (rivus/mcp/oauth.py). Guarded on the binding so
// the core proxy never depends on it — if the binding is absent, proxying still
// works and the WAF rule still applies.
async function oauthRateLimited(request, env, pathname) {
  if (!env.OAUTH_RATE_LIMITER || !isOAuthStatePath(pathname)) {
    return false;
  }
  const clientIp = request.headers.get("CF-Connecting-IP") || "unknown";
  // Defense-in-depth only: fail OPEN on a transient binding error so a
  // rate-limiter hiccup never 500s the OAuth surface. The WAF rule + app-level
  // hardening remain in effect.
  try {
    const { success } = await env.OAUTH_RATE_LIMITER.limit({ key: clientIp });
    return !success;
  } catch (error) {
    console.log(
      JSON.stringify({
        event: "rivus_mcp_proxy_rate_limit_error",
        path: pathname,
        message: String(error),
      }),
    );
    return false;
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const publicHost = url.host;
    const requestId = crypto.randomUUID();

    const originHost = env.RIVUS_MCP_ORIGIN_HOST;
    if (!originHost) {
      // Fail loud on misconfiguration rather than proxying to an empty host.
      const misconfiguredHeaders = new Headers();
      applyMcpCorsHeaders(misconfiguredHeaders, request, url.pathname);
      return new Response("rivus-mcp-router: RIVUS_MCP_ORIGIN_HOST is not set", {
        status: 500,
        headers: misconfiguredHeaders,
      });
    }

    if (await oauthRateLimited(request, env, url.pathname)) {
      console.log(
        JSON.stringify({
          event: "rivus_mcp_proxy_rate_limited",
          requestId,
          path: url.pathname,
          colo: request.cf?.colo || null,
        }),
      );
      const rateLimitedHeaders = new Headers({ "Retry-After": "60" });
      finalizeHeaders(rateLimitedHeaders, requestId);
      applyMcpCorsHeaders(rateLimitedHeaders, request, url.pathname);
      return new Response("Too Many Requests", {
        status: 429,
        headers: rateLimitedHeaders,
      });
    }

    // buildOriginRequest copies the inbound Headers verbatim (aside from the
    // explicit deletions/sets it documents), so `Upgrade` and the
    // `Sec-WebSocket-*` headers survive into the origin request unchanged and
    // the Workers runtime performs the origin WS handshake on this subrequest
    // like any other fetch() to a ws-capable origin.
    const websocket = isWebSocketUpgrade(request);
    const startedAt = Date.now();
    let upstreamResponse;
    try {
      upstreamResponse = await fetch(
        buildOriginRequest(request, originHost, requestId, env),
      );
    } catch (error) {
      console.log(
        JSON.stringify({
          event: "rivus_mcp_proxy_origin_fetch_failed",
          requestId,
          method: request.method,
          path: url.pathname,
          elapsedMs: Date.now() - startedAt,
          colo: request.cf?.colo || null,
          error: String(error && error.message ? error.message : error),
        }),
      );
      return originFetchFailedResponse(requestId, request, url.pathname);
    }
    const elapsedMs = Date.now() - startedAt;

    console.log(
      JSON.stringify({
        event: "rivus_mcp_proxy",
        requestId,
        method: request.method,
        path: url.pathname,
        streaming: isStreamingPath(url.pathname),
        websocket,
        status: upstreamResponse.status,
        elapsedMs,
        colo: request.cf?.colo || null,
      }),
    );

    // The origin accepted the WS handshake (101): `upstreamResponse.webSocket`
    // carries the live socket pair. A 101 Response cannot be reconstructed —
    // `new Response(...)` rejects status 101, `.text()` throws on a body-less
    // upgrade response, and its headers are immutable — so it MUST be returned
    // to the runtime exactly as received, before any of the buffering/rewrite
    // paths below touch it. This check has to run regardless of `websocket`
    // above: it is the presence of `webSocket` on the response, not our
    // request-side guess, that is authoritative. A non-101 refusal (401/403/404
    // — origin declined the upgrade) has no `webSocket` and falls through to
    // the ordinary buffered rewrite path so host rewriting + edge headers still
    // apply.
    if (upstreamResponse.webSocket) {
      return upstreamResponse;
    }

    if (isStreamingPath(url.pathname)) {
      return streamResponse(upstreamResponse, originHost, publicHost, requestId);
    }
    return rewrittenResponse(upstreamResponse, originHost, publicHost, requestId);
  },
};

// Exported for unit tests (node --test). Not part of the Worker runtime contract.
export const _internal = {
  isStreamingPath,
  isOAuthStatePath,
  isWebSocketUpgrade,
  isMcpCorsPath,
  mcpCorsHeadersFor,
  rewriteHost,
  rewriteHostBearingHeaders,
  buildOriginRequest,
  originFetchFailedResponse,
};
