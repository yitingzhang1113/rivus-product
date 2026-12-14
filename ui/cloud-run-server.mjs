import { createReadStream, statSync } from "node:fs";
import { createServer, request as httpRequest } from "node:http";
import { request as httpsRequest } from "node:https";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const PORT = Number.parseInt(process.env.PORT || "8080", 10);
const BACKEND_ORIGIN = process.env.BACKEND_ORIGIN || "";
const DIST_DIR = fileURLToPath(new URL("./dist/", import.meta.url));
const PROXY_PREFIXES = ["/api", "/auth", "/livez", "/mcp", "/sessions", "/metrics", "/ws"];
const METADATA_IDENTITY_URL =
  "http://metadata/computeMetadata/v1/instance/service-accounts/default/identity";

if (!BACKEND_ORIGIN) {
  throw new Error("BACKEND_ORIGIN is required");
}

const backend = new URL(BACKEND_ORIGIN);
const proxyRequest = backend.protocol === "https:" ? httpsRequest : httpRequest;
let cachedIdentityToken = null;
let cachedIdentityTokenExpiresAt = 0;

const CONTENT_TYPES = new Map([
  [".css", "text/css; charset=utf-8"],
  [".html", "text/html; charset=utf-8"],
  [".ico", "image/x-icon"],
  [".js", "text/javascript; charset=utf-8"],
  [".json", "application/json; charset=utf-8"],
  [".png", "image/png"],
  [".svg", "image/svg+xml"],
  [".txt", "text/plain; charset=utf-8"],
  [".webp", "image/webp"],
  [".woff", "font/woff"],
  [".woff2", "font/woff2"],
]);

function versionPayload() {
  return {
    release_id: process.env.RIVUS_RELEASE_ID || null,
    git_sha: process.env.RIVUS_GIT_SHA || null,
    backend_image: process.env.RIVUS_BACKEND_IMAGE || null,
    agent_worker_image: process.env.RIVUS_AGENT_WORKER_IMAGE || null,
    ui_image: process.env.RIVUS_UI_IMAGE || null,
    backend_origin: BACKEND_ORIGIN,
  };
}

function shouldProxy(pathname) {
  return PROXY_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

function needsCloudRunIdentityToken() {
  return backend.hostname.endsWith(".run.app");
}

async function getCloudRunIdentityToken() {
  if (!needsCloudRunIdentityToken()) return null;
  const now = Date.now();
  if (cachedIdentityToken && cachedIdentityTokenExpiresAt > now) {
    return cachedIdentityToken;
  }

  const url = new URL(METADATA_IDENTITY_URL);
  url.searchParams.set("audience", BACKEND_ORIGIN);
  const response = await fetch(url, {
    headers: { "Metadata-Flavor": "Google" },
  });
  if (!response.ok) {
    throw new Error(`metadata identity token request failed: ${response.status}`);
  }
  cachedIdentityToken = await response.text();
  cachedIdentityTokenExpiresAt = now + 50 * 60 * 1000;
  return cachedIdentityToken;
}

function safeStaticPath(pathname) {
  const rawPath = pathname === "/" ? "/index.html" : pathname;
  const normalized = normalize(decodeURIComponent(rawPath)).replace(
    /^(\.\.(\/|\\|$))+/,
    "",
  );
  return join(DIST_DIR, normalized);
}

async function setForwardedHeaders(req, headers) {
  headers.host = backend.host;
  headers["x-forwarded-host"] = req.headers.host || "";
  headers["x-forwarded-proto"] = "https";
  headers["x-forwarded-for"] = req.socket.remoteAddress || "";
  const identityToken = await getCloudRunIdentityToken();
  if (identityToken) {
    headers["x-serverless-authorization"] = `Bearer ${identityToken}`;
  }
  delete headers.connection;
  delete headers["content-length"];
  return headers;
}

async function setForwardedUpgradeHeaders(req) {
  const headers = await setForwardedHeaders(req, { ...req.headers });
  headers.connection = "Upgrade";
  headers.upgrade = req.headers.upgrade || "websocket";
  return headers;
}

async function proxy(req, res, parsedUrl) {
  let headers;
  try {
    headers = await setForwardedHeaders(req, { ...req.headers });
  } catch {
    res.writeHead(502, { "content-type": "application/json; charset=utf-8" });
    res.end(JSON.stringify({ error: "identity_token_unavailable" }));
    return;
  }
  const upstream = proxyRequest(
    {
      protocol: backend.protocol,
      hostname: backend.hostname,
      port: backend.port || undefined,
      method: req.method,
      path: `${parsedUrl.pathname}${parsedUrl.search}`,
      headers,
    },
    (upstreamRes) => {
      res.writeHead(upstreamRes.statusCode || 502, upstreamRes.headers);
      upstreamRes.pipe(res);
    },
  );

  upstream.on("error", () => {
    if (!res.headersSent) {
      res.writeHead(502, { "content-type": "application/json; charset=utf-8" });
    }
    res.end(JSON.stringify({ error: "bad_gateway" }));
  });

  req.pipe(upstream);
}

function serveStatic(req, res, pathname) {
  let filePath = safeStaticPath(pathname);
  let fileStat;
  try {
    fileStat = statSync(filePath);
    if (fileStat.isDirectory()) throw new Error("directory");
  } catch {
    filePath = join(DIST_DIR, "index.html");
    fileStat = statSync(filePath);
  }

  const ext = extname(filePath);
  const headers = {
    "content-length": String(fileStat.size),
    "content-type": CONTENT_TYPES.get(ext) || "application/octet-stream",
  };
  if (filePath.includes("/assets/")) {
    headers["cache-control"] = "public, max-age=31536000, immutable";
  } else {
    headers["cache-control"] = "no-store";
  }
  res.writeHead(200, headers);
  createReadStream(filePath).pipe(res);
}

const server = createServer((req, res) => {
  const parsedUrl = new URL(req.url || "/", "http://rivus.local");
  if (parsedUrl.pathname === "/version") {
    const body = JSON.stringify(versionPayload());
    res.writeHead(200, {
      "cache-control": "no-store",
      "content-length": String(Buffer.byteLength(body)),
      "content-type": "application/json; charset=utf-8",
    });
    res.end(body);
    return;
  }
  if (shouldProxy(parsedUrl.pathname)) {
    void proxy(req, res, parsedUrl);
    return;
  }
  serveStatic(req, res, parsedUrl.pathname);
});

server.on("upgrade", async (req, socket, head) => {
  const parsedUrl = new URL(req.url || "/", "http://rivus.local");
  if (!shouldProxy(parsedUrl.pathname)) {
    socket.destroy();
    return;
  }
  let headers;
  try {
    headers = await setForwardedUpgradeHeaders(req);
  } catch {
    socket.destroy();
    return;
  }
  const upstream = proxyRequest({
    protocol: backend.protocol,
    hostname: backend.hostname,
    port: backend.port || undefined,
    method: req.method,
    path: `${parsedUrl.pathname}${parsedUrl.search}`,
    headers,
  });
  upstream.on("upgrade", (upstreamRes, upstreamSocket, upstreamHead) => {
    socket.write(
      [
        `HTTP/${upstreamRes.httpVersion} ${upstreamRes.statusCode} ${upstreamRes.statusMessage}`,
        ...Object.entries(upstreamRes.headers).map(
          ([key, value]) => `${key}: ${value}`,
        ),
        "",
        "",
      ].join("\r\n"),
    );
    if (upstreamHead.length) socket.write(upstreamHead);
    if (head.length) upstreamSocket.write(head);
    upstreamSocket.pipe(socket);
    socket.pipe(upstreamSocket);
  });
  upstream.on("error", () => socket.destroy());
  upstream.end();
});

server.listen(PORT, "0.0.0.0");
