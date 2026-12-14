import assert from "node:assert/strict";
import test from "node:test";

import worker, { _internal } from "../src/index.js";

const ORIGIN = "https://rivus-server.example.test";

function jsonRequest(path, body, init = {}) {
  return new Request(`https://rivus.global${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    ...init,
  });
}

function envWithWrites(writes, origin = "", edgeSecret = "") {
  return {
    RIVUS_SERVER_ORIGIN: origin,
    RIVUS_EDGE_ORIGIN_SECRET: edgeSecret,
    DEMO_REQUESTS: {
      put: async (key, value) => {
        writes.push({ key, value });
      },
    },
  };
}

test("isDemoRequestPath matches current and legacy marketing demo endpoints", () => {
  assert.equal(_internal.isDemoRequestPath("/api/demo-request"), true);
  assert.equal(_internal.isDemoRequestPath("/api/request-demo"), true);
  assert.equal(_internal.isDemoRequestPath("/api/demo-request/extra"), false);
});

test("demo request honeypot returns success without writing KV or proxying", async () => {
  const writes = [];
  let proxied = false;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => {
    proxied = true;
    return new Response("unexpected proxy", { status: 599 });
  };

  try {
    const response = await worker.fetch(
      jsonRequest("/api/demo-request", {
        name: "Test User",
        email: "test@example.com",
        firm: "Rivus Test",
        hp_field_9f2: "filled",
      }),
      envWithWrites(writes),
    );
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { ok: true });
    assert.equal(response.headers.get("X-Rivus-Edge-Router"), "rivus-edge-router");
    assert.equal(writes.length, 0);
    assert.equal(proxied, false);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("demo request validates and stores canonical marketing payload", async () => {
  const writes = [];
  const response = await worker.fetch(
    jsonRequest("/api/demo-request", {
      name: " Test User ",
      email: "test@example.com",
      firm: " Rivus Test ",
      role: " PM ",
      teamSize: " 10 ",
      researchInterest: "BTC trend models",
    }),
    envWithWrites(writes),
  );

  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true });
  assert.equal(writes.length, 1);
  assert.match(writes[0].key, /^[0-9a-f-]{36}$/i);

  const record = JSON.parse(writes[0].value);
  assert.equal(record.name, "Test User");
  assert.equal(record.email, "test@example.com");
  assert.equal(record.firm, "Rivus Test");
  assert.equal(record.role, "PM");
  assert.equal(record.teamSize, "10");
  assert.equal(record.researchInterest, "BTC trend models");
  assert.match(record.receivedAt, /^\d{4}-\d{2}-\d{2}T/);
});

test("demo request accepts app-style company and message fields", async () => {
  const writes = [];
  const response = await worker.fetch(
    jsonRequest("/api/demo-request", {
      name: "Test User",
      email: "test@example.com",
      company: "Rivus Test",
      message: [
        "Role / title: CIO",
        "AUM or team size: 25",
        "Looking to research: equities",
      ].join("\n"),
    }),
    envWithWrites(writes),
  );

  assert.equal(response.status, 200);
  const record = JSON.parse(writes[0].value);
  assert.equal(record.firm, "Rivus Test");
  assert.equal(record.role, "CIO");
  assert.equal(record.teamSize, "25");
  assert.equal(record.researchInterest, "equities");
});

test("legacy request-demo endpoint stores through the same edge handler", async () => {
  const writes = [];
  const response = await worker.fetch(
    jsonRequest("/api/request-demo", {
      name: "Test User",
      email: "test@example.com",
      company: "Rivus Test",
      message: "Looking to research: crypto",
    }),
    envWithWrites(writes),
  );

  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true });
  assert.equal(writes.length, 1);
  const record = JSON.parse(writes[0].value);
  assert.equal(record.firm, "Rivus Test");
  assert.equal(record.researchInterest, "crypto");
});

test("demo request notifies backend SMTP route after KV write", async () => {
  const writes = [];
  let notifiedUrl = "";
  let notifiedAuthHeader = "";
  let notifiedBody = null;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    notifiedUrl = String(url);
    notifiedAuthHeader = init.headers.get("x-rivus-edge-auth");
    notifiedBody = JSON.parse(init.body);
    return Response.json({ ok: true });
  };

  try {
    const response = await worker.fetch(
      jsonRequest("/api/demo-request", {
        name: "Test User",
        email: "test@example.com",
        firm: "Rivus Test",
        role: "CIO",
        teamSize: "25",
        researchInterest: "equities",
      }),
      envWithWrites(writes, ORIGIN, "edge-secret"),
    );

    assert.equal(response.status, 200);
    assert.equal(writes.length, 1);
    assert.equal(notifiedUrl, `${ORIGIN}/api/internal/demo-request-notification`);
    assert.equal(notifiedAuthHeader, "edge-secret");
    assert.deepEqual(notifiedBody, {
      name: "Test User",
      email: "test@example.com",
      company: "Rivus Test",
      role: "CIO",
      teamSize: "25",
      researchInterest: "equities",
      receivedAt: JSON.parse(writes[0].value).receivedAt,
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("non-demo API paths still proxy to the Rivus server origin", async () => {
  let proxiedUrl = "";
  let proxiedAuthHeader = "";
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (request) => {
    proxiedUrl = request.url;
    proxiedAuthHeader = request.headers.get("x-rivus-edge-auth");
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  try {
    const response = await worker.fetch(
      new Request("https://rivus.global/api/health", {
        headers: { "x-rivus-edge-auth": "client-copy" },
      }),
      envWithWrites([], ORIGIN, "edge-secret"),
    );
    assert.equal(response.status, 200);
    assert.equal(proxiedUrl, `${ORIGIN}/api/health`);
    assert.equal(proxiedAuthHeader, "edge-secret");
    assert.equal(response.headers.get("X-Rivus-Edge-Router"), "rivus-edge-router");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("proxied requests drop the inbound Host header so the origin derives it from the target URL", async () => {
  // Regression test: origins fronted by a Host-strict gateway (e.g. the AWS
  // ECS Express Gateway RIVUS_SERVER_ORIGIN can point at) 404 any request
  // whose Host header doesn't match the gateway's own hostname. Forwarding
  // the client's original "rivus.global" Host unchanged would break every
  // proxied request against such an origin.
  let proxiedHost = "unset";
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (request) => {
    proxiedHost = request.headers.get("host");
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  try {
    const response = await worker.fetch(
      new Request("https://rivus.global/api/health", {
        headers: { host: "rivus.global" },
      }),
      envWithWrites([], ORIGIN, ""),
    );
    assert.equal(response.status, 200);
    assert.notEqual(proxiedHost, "rivus.global");
  } finally {
    globalThis.fetch = originalFetch;
  }
});
