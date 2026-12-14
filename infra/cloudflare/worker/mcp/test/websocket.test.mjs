// Unit tests for the WebSocket upgrade passthrough (RV-mcp-edge-ws-upgrade-7c2e).
// Run with:
//   node --test infra/cloudflare/worker/mcp/test/websocket.test.mjs
//
// These cover the isWebSocketUpgrade predicate and the two fetch-handler
// branches it feeds: a 101-bearing upstream response returned untouched
// (identity), and a non-101 refusal falling through to the existing buffered
// rewrittenResponse path. globalThis.fetch is stubbed per-test and always
// restored in `finally` so a failing assertion never leaks the stub into a
// later test.

import assert from "node:assert/strict";
import { test } from "node:test";

import workerModule, { _internal } from "../src/index.js";

const ORIGIN = "ri-7a6e3fea47474dd2b131f2f75a182aab.ecs.us-east-1.on.aws";
const PUBLIC = "mcp.rivus.global";

test("isWebSocketUpgrade matches Upgrade: websocket case-insensitively, rejects absent/other values", () => {
  const upgrade = (value) =>
    _internal.isWebSocketUpgrade(
      new Request("https://mcp.rivus.global/ws/pnl", {
        headers: value === undefined ? {} : { upgrade: value },
      }),
    );

  assert.equal(upgrade("websocket"), true);
  assert.equal(upgrade("WebSocket"), true);
  assert.equal(upgrade("WEBSOCKET"), true);
  assert.equal(upgrade(undefined), false);
  assert.equal(upgrade("h2c"), false);
  assert.equal(upgrade(""), false);
});

test("fetch handler returns the exact upstream response object on a 101 upgrade, origin request carries Upgrade + rewritten host", async () => {
  // A real Response cannot carry status 101 in Node, so the stub returns a
  // plain object exposing the `webSocket` property the handler branches on —
  // this is what makes the identity assertion below meaningful: if the
  // handler ever buffered/reconstructed it, this object identity would break.
  const fakeUpgradeResponse = { status: 101, webSocket: { fake: "socket-pair" }, headers: new Headers() };
  let capturedRequest;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (req) => {
    capturedRequest = req;
    return fakeUpgradeResponse;
  };

  try {
    const incoming = new Request("https://mcp.rivus.global/ws/pnl", {
      headers: { upgrade: "websocket", connection: "Upgrade" },
    });
    const result = await workerModule.fetch(incoming, { RIVUS_MCP_ORIGIN_HOST: ORIGIN });

    // Identity, not equality — proves the handler passed the object straight
    // through without reconstructing a new Response around it.
    assert.equal(result, fakeUpgradeResponse);

    const capturedUrl = new URL(capturedRequest.url);
    assert.equal(capturedUrl.host, ORIGIN);
    assert.equal(capturedUrl.pathname, "/ws/pnl");
    assert.equal(capturedRequest.headers.get("upgrade"), "websocket");
    assert.equal(capturedRequest.headers.get("connection"), "Upgrade");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("fetch handler routes a non-101 upgrade refusal through the buffered rewrittenResponse path", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ detail: `https://${ORIGIN}/ws/pnl requires auth` }), {
      status: 401,
      headers: { "content-type": "application/json" },
    });

  try {
    const incoming = new Request("https://mcp.rivus.global/ws/pnl", {
      headers: { upgrade: "websocket", connection: "Upgrade" },
    });
    const result = await workerModule.fetch(incoming, { RIVUS_MCP_ORIGIN_HOST: ORIGIN });

    assert.equal(result.status, 401);
    const body = await result.json();
    assert.equal(body.detail, `https://${PUBLIC}/ws/pnl requires auth`);
    assert.ok(!JSON.stringify(body).includes(ORIGIN));
    assert.equal(result.headers.get("X-Rivus-Edge-Router"), "rivus-mcp-router");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("buildOriginRequest preserves Upgrade and Sec-WebSocket-* headers into the origin request", () => {
  const incoming = new Request("https://mcp.rivus.global/ws/pnl", {
    headers: {
      upgrade: "websocket",
      connection: "Upgrade",
      "sec-websocket-key": "dGhlIHNhbXBsZSBub25jZQ==",
      "sec-websocket-version": "13",
    },
  });
  const originReq = _internal.buildOriginRequest(incoming, ORIGIN, "req-ws-1");

  assert.equal(originReq.headers.get("upgrade"), "websocket");
  assert.equal(originReq.headers.get("connection"), "Upgrade");
  assert.equal(originReq.headers.get("sec-websocket-key"), "dGhlIHNhbXBsZSBub25jZQ==");
  assert.equal(originReq.headers.get("sec-websocket-version"), "13");
});
