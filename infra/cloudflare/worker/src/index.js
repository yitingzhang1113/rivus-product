const PROXY_PREFIXES = [
  "/api/",
  "/ws/",
  "/mcp",
  "/.well-known/oauth-authorization-server",
  "/.well-known/oauth-authorization-server/",
  "/.well-known/oauth-protected-resource/",
];
const SECURITY_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "X-Frame-Options": "DENY",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
};
const DEMO_REQUEST_PATHS = new Set(["/api/demo-request", "/api/request-demo"]);
const DEMO_REQUEST_NOTIFICATION_PATH = "/api/internal/demo-request-notification";
const MAX_FIELD_LENGTH = 500;
const MAX_RESEARCH_INTEREST_LENGTH = 2000;
const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const CONTROL_CHARS = /[\r\n\0]/g;

function isProxyPath(pathname) {
  return PROXY_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}

function isDemoRequestPath(pathname) {
  return DEMO_REQUEST_PATHS.has(pathname);
}

function isWebSocketUpgrade(request) {
  return (request.headers.get("Upgrade") || "").toLowerCase() === "websocket";
}

function asTrimmedString(value) {
  return typeof value === "string" ? value.trim().replace(CONTROL_CHARS, " ") : "";
}

function jsonResponse(body, status, requestId = "") {
  const response = new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "POST, OPTIONS",
      "Access-Control-Allow-Headers": "content-type",
    },
  });
  response.headers.set("X-Rivus-Edge-Router", "rivus-edge-router");
  if (requestId) {
    response.headers.set("X-Rivus-Edge-Request-Id", requestId);
  }
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) {
    response.headers.set(name, value);
  }
  return response;
}

function parseMessageFields(message) {
  const parsed = {
    role: null,
    teamSize: null,
    researchInterest: null,
  };

  for (const rawLine of message.split("\n")) {
    const line = rawLine.trim();
    if (line.startsWith("Role / title:")) {
      parsed.role = line.split(":", 2)[1]?.trim() || null;
    } else if (line.startsWith("AUM or team size:")) {
      parsed.teamSize = line.split(":", 2)[1]?.trim() || null;
    } else if (line.startsWith("Looking to research:")) {
      parsed.researchInterest = line.split(":", 2)[1]?.trim() || null;
    }
  }

  return parsed;
}

async function sendBackendSmtpNotification(env, record, requestId) {
  const origin = env.RIVUS_SERVER_ORIGIN;
  if (!origin) {
    console.error("demo-request: RIVUS_SERVER_ORIGIN is not configured");
    return;
  }

  const headers = new Headers({
    "Content-Type": "application/json",
    "X-Rivus-Edge-Request-Id": requestId,
  });
  headers.delete("x-rivus-edge-auth");
  if (env.RIVUS_EDGE_ORIGIN_SECRET) {
    headers.set("X-Rivus-Edge-Auth", env.RIVUS_EDGE_ORIGIN_SECRET);
  }

  try {
    const response = await fetch(new URL(DEMO_REQUEST_NOTIFICATION_PATH, origin), {
      method: "POST",
      headers,
      body: JSON.stringify({
        name: record.name,
        email: record.email,
        company: record.firm,
        role: record.role,
        teamSize: record.teamSize,
        researchInterest: record.researchInterest,
        receivedAt: record.receivedAt,
      }),
    });
    if (!response.ok) {
      console.error("demo-request: backend SMTP notification failed", {
        status: response.status,
      });
    }
  } catch (error) {
    console.error("demo-request: backend SMTP notification failed", error);
  }
}

async function handleDemoRequest(request, env, requestId) {
  if (request.method === "OPTIONS") {
    return jsonResponse({ ok: true }, 200, requestId);
  }
  if (request.method !== "POST") {
    return jsonResponse({ ok: false, error: "Method not allowed." }, 405, requestId);
  }

  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "Invalid JSON body." }, 400, requestId);
  }

  if (asTrimmedString(body.hp_field_9f2).length > 0) {
    console.warn("demo-request: honeypot triggered, submission dropped");
    return jsonResponse({ ok: true }, 200, requestId);
  }

  const messageFields = parseMessageFields(typeof body.message === "string" ? body.message : "");
  const name = asTrimmedString(body.name);
  const email = asTrimmedString(body.email);
  const firm = asTrimmedString(body.firm || body.company);
  const role = asTrimmedString(body.role) || messageFields.role || "";
  const teamSize = asTrimmedString(body.teamSize) || messageFields.teamSize || "";
  const researchInterest =
    asTrimmedString(body.researchInterest) || messageFields.researchInterest || "";

  if (!name || !email || !firm) {
    return jsonResponse(
      { ok: false, error: "Name, work email, and firm are required." },
      400,
      requestId,
    );
  }
  if (!EMAIL_PATTERN.test(email)) {
    return jsonResponse({ ok: false, error: "Enter a valid work email address." }, 400, requestId);
  }
  if ([name, email, firm, role, teamSize].some((field) => field.length > MAX_FIELD_LENGTH)) {
    return jsonResponse({ ok: false, error: "One or more fields is too long." }, 400, requestId);
  }
  if (researchInterest.length > MAX_RESEARCH_INTEREST_LENGTH) {
    return jsonResponse({ ok: false, error: "Research interest is too long." }, 400, requestId);
  }
  if (!env.DEMO_REQUESTS) {
    console.error("demo-request: DEMO_REQUESTS KV binding is not configured");
    return jsonResponse({ ok: false, error: "Something went wrong on our end." }, 500, requestId);
  }

  const record = {
    id: crypto.randomUUID(),
    receivedAt: new Date().toISOString(),
    name,
    email,
    firm,
    role: role || null,
    teamSize: teamSize || null,
    researchInterest: researchInterest || null,
  };

  try {
    await env.DEMO_REQUESTS.put(record.id, JSON.stringify(record));
  } catch (error) {
    console.error("demo-request: KV write failed", error);
    return jsonResponse({ ok: false, error: "Something went wrong on our end." }, 500, requestId);
  }

  await sendBackendSmtpNotification(env, record, requestId);

  return jsonResponse({ ok: true }, 200, requestId);
}

function buildProxyRequest(request, origin, requestId, env = {}) {
  const incomingUrl = new URL(request.url);
  const upstreamUrl = new URL(incomingUrl.pathname + incomingUrl.search, origin);

  const headers = new Headers(request.headers);
  // Dropping the inbound Host header (rivus.global) makes the runtime derive
  // Host from upstreamUrl instead (== the ri-hash ECS Express Gateway name
  // it requires — the gateway 404s any other Host). Same fix as the sibling
  // mcp worker's buildOriginRequest (infra/cloudflare/worker/mcp/src/index.js).
  headers.delete("host");
  headers.set("X-Forwarded-Host", incomingUrl.host);
  headers.set("X-Forwarded-Proto", incomingUrl.protocol.replace(":", ""));
  headers.set("X-Rivus-Edge-Request-Id", requestId);
  headers.delete("x-rivus-edge-auth");
  if (env.RIVUS_EDGE_ORIGIN_SECRET) {
    headers.set("X-Rivus-Edge-Auth", env.RIVUS_EDGE_ORIGIN_SECRET);
  }

  return new Request(upstreamUrl, {
    method: request.method,
    headers,
    body: request.body,
    redirect: request.redirect,
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!isProxyPath(url.pathname)) {
      return new Response("Not found", { status: 404 });
    }

    const requestId = crypto.randomUUID();
    if (isDemoRequestPath(url.pathname)) {
      return handleDemoRequest(request, env, requestId);
    }

    const startedAt = Date.now();
    const upstreamResponse = await fetch(
      buildProxyRequest(request, env.RIVUS_SERVER_ORIGIN, requestId, env),
    );
    const elapsedMs = Date.now() - startedAt;

    console.log(
      JSON.stringify({
        event: "rivus_edge_proxy",
        requestId,
        method: request.method,
        path: url.pathname,
        status: upstreamResponse.status,
        elapsedMs,
        colo: request.cf?.colo || null,
      }),
    );

    if (isWebSocketUpgrade(request)) {
      return upstreamResponse;
    }

    const response = new Response(upstreamResponse.body, upstreamResponse);
    response.headers.set("X-Rivus-Edge-Router", "rivus-edge-router");
    response.headers.set("X-Rivus-Edge-Request-Id", requestId);
    for (const [name, value] of Object.entries(SECURITY_HEADERS)) {
      response.headers.set(name, value);
    }
    return response;
  },
};

export const _internal = {
  asTrimmedString,
  buildProxyRequest,
  handleDemoRequest,
  isDemoRequestPath,
  isProxyPath,
  parseMessageFields,
  sendBackendSmtpNotification,
};
