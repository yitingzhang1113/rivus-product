// Offline tests for the challenge-aware downgrade in verify-edge.sh and
// verify-app-pages.sh. Run with:
//   node --test infra/cloudflare/worker/mcp/test/verify-edge-challenge.test.mjs
//
// Each case writes a stub `curl` onto PATH so the scripts never touch the
// network, then runs the real script under bash with a scenario env and asserts
// the exit code + stdout. The stub honors the exact curl output contract the
// scripts parse (-D - dumps headers first, -o /dev/null discards the body, -w
// appends the format string with %{http_code} substituted) and dispatches by
// URL so the metadata / cf-ray "routing proof" checks always pass — isolating
// the bare-probe behavior (401 vs a 403 Cloudflare challenge vs a plain 403).

import assert from "node:assert/strict";
import { test } from "node:test";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";

const HERE = dirname(fileURLToPath(import.meta.url));
const VERIFY_EDGE = join(HERE, "..", "scripts", "verify-edge.sh");
const VERIFY_APP_PAGES = join(HERE, "..", "..", "..", "scripts", "verify-app-pages.sh");

// Stub curl. STUB_MCP_MODE selects the bare-probe response; the metadata,
// protected-resource, device, and cf-ray responses are fixed so those checks
// always pass and only the probe's status/headers vary per scenario.
//
// Built from an array of plain (non-template) JS strings so shell `${...}`
// expansions are never mistaken for JS interpolation and every backslash is
// explicit. Header CR/LF pairs use bash `$'...'` ANSI-C quoting (the JS `\\r`
// / `\\n` become literal backslash-escapes bash then interprets).
const STUB = [
  "#!/usr/bin/env bash",
  "set -u",
  'mode="${STUB_MCP_MODE:-401}"',
  "dump_headers=0",
  "discard_body=0",
  'wfmt=""',
  'url=""',
  'want=""',
  'for arg in "$@"; do',
  '  if [ -n "$want" ]; then',
  '    case "$want" in',
  '      D) [ "$arg" = "-" ] && dump_headers=1 ;;',
  '      o) [ "$arg" = "/dev/null" ] && discard_body=1 ;;',
  '      w) wfmt="$arg" ;;',
  '      H) [ -n "${STUB_HEADER_LOG:-}" ] && printf \'%s\\n\' "$arg" >> "$STUB_HEADER_LOG" ;;',
  "    esac",
  '    want=""',
  "    continue",
  "  fi",
  // -H values are appended to STUB_HEADER_LOG (when set) so tests can assert
  // cf_curl actually injected the X-Rivus-Edge-Verify header.
  '  case "$arg" in',
  "    -D) want=D ;;",
  "    -o) want=o ;;",
  "    -w) want=w ;;",
  "    -H) want=H ;;",
  "    --max-time) want=max ;;",
  '    https://*) url="$arg" ;;',
  "  esac",
  "done",
  "",
  "status=200",
  'body=""',
  'hdrs=""',
  'case "$url" in',
  '  *".well-known/oauth-authorization-server"*)',
  "    status=200",
  "    body='{\"issuer\":\"https://mcp.rivus.global/mcp\"}'",
  "    hdrs=$'HTTP/2 200\\r\\ncontent-type: application/json\\r\\n' ;;",
  '  *".well-known/oauth-protected-resource"*)',
  "    status=200",
  "    hdrs=$'HTTP/2 200\\r\\n' ;;",
  '  *"/mcp/device"*)',
  "    status=200",
  "    body='<form action=\"https://mcp.rivus.global/mcp/device/approve\">'",
  "    hdrs=$'HTTP/2 200\\r\\n' ;;",
  "  *)",
  '    case "$mode" in',
  "      challenge403)",
  "        status=403",
  "        hdrs=$'HTTP/2 403\\r\\ncf-mitigated: challenge\\r\\ncf-ray: 8abc123def-IAD\\r\\n' ;;",
  "      plain403)",
  "        status=403",
  "        hdrs=$'HTTP/2 403\\r\\ncf-ray: 8abc123def-IAD\\r\\n' ;;",
  "      *)",
  "        status=401",
  "        hdrs=$'HTTP/2 401\\r\\nwww-authenticate: Bearer resource_metadata=\"https://mcp.rivus.global/.well-known/oauth-protected-resource/mcp\"\\r\\ncf-ray: 8abc123def-IAD\\r\\n' ;;",
  "    esac ;;",
  "esac",
  "",
  '[ "$dump_headers" = "1" ] && printf \'%s\' "$hdrs"',
  '[ "$discard_body" = "1" ] || printf \'%s\' "$body"',
  '[ -n "$wfmt" ] && printf \'%s\' "${wfmt//%\\{http_code\\}/$status}"',
  "exit 0",
  "",
].join("\n");

function runVerify(script, { mode, allowChallenge, secret }) {
  const dir = mkdtempSync(join(tmpdir(), "verify-edge-stub-"));
  writeFileSync(join(dir, "curl"), STUB, { mode: 0o755 });
  const headerLog = join(dir, "headers.log");
  const env = {
    ...process.env,
    PATH: `${dir}:${process.env.PATH}`,
    STUB_MCP_MODE: mode,
    STUB_HEADER_LOG: headerLog,
  };
  // Without `secret`, cf_curl is a plain passthrough to the stub and no
  // X-Rivus-Edge-Verify header is injected; with it, the stub logs every -H
  // value to headerLog so the injection can be asserted.
  if (secret) env.RIVUS_EDGE_VERIFY_SECRET = secret;
  else delete env.RIVUS_EDGE_VERIFY_SECRET;
  if (allowChallenge) env.RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE = "1";
  else delete env.RIVUS_EDGE_VERIFY_ALLOW_CHALLENGE;
  const readHeaderLog = () => {
    try {
      return readFileSync(headerLog, "utf8");
    } catch {
      return "";
    }
  };
  try {
    const stdout = execFileSync("bash", [script], { env, encoding: "utf8" });
    return { status: 0, stdout, headers: readHeaderLog() };
  } catch (err) {
    return { status: err.status, stdout: (err.stdout || "").toString(), headers: readHeaderLog() };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("verify-edge: challenge 403 + flag -> WARN downgrade, overall VERIFY OK (exit 0)", () => {
  const { status, stdout } = runVerify(VERIFY_EDGE, {
    mode: "challenge403",
    allowChallenge: true,
  });
  assert.equal(status, 0, stdout);
  assert.match(stdout, /WARN {2}GET \/mcp -> 403 Cloudflare CHALLENGE/);
  assert.match(stdout, /::warning::verify-edge:/);
  assert.match(stdout, /VERIFY OK/);
});

test("verify-edge: challenge 403 without the flag stays a hard FAIL (exit 1)", () => {
  const { status, stdout } = runVerify(VERIFY_EDGE, {
    mode: "challenge403",
    allowChallenge: false,
  });
  assert.equal(status, 1, stdout);
  assert.match(stdout, /FAIL {2}GET \/mcp -> 403/);
  assert.match(stdout, /VERIFY FAILED/);
});

test("verify-edge: plain 403 (no challenge evidence) + flag still FAILs (exit 1)", () => {
  const { status, stdout } = runVerify(VERIFY_EDGE, {
    mode: "plain403",
    allowChallenge: true,
  });
  assert.equal(status, 1, stdout);
  assert.match(stdout, /FAIL {2}GET \/mcp -> 403/);
  assert.doesNotMatch(stdout, /WARN {2}GET \/mcp -> 403 Cloudflare CHALLENGE/);
  assert.match(stdout, /VERIFY FAILED/);
});

test("verify-edge: 401 baseline (no flag) passes (exit 0)", () => {
  const { status, stdout } = runVerify(VERIFY_EDGE, {
    mode: "401",
    allowChallenge: false,
  });
  assert.equal(status, 0, stdout);
  assert.match(stdout, /PASS {2}GET \/mcp -> 401/);
  assert.match(stdout, /VERIFY OK/);
});

test("verify-app-pages: challenge 403 + flag -> WARN downgrade, cf-ray still proves the edge (exit 0)", () => {
  const { status, stdout } = runVerify(VERIFY_APP_PAGES, {
    mode: "challenge403",
    allowChallenge: true,
  });
  assert.equal(status, 0, stdout);
  assert.match(stdout, /WARN {2}GET \/ -> 403 Cloudflare CHALLENGE/);
  assert.match(stdout, /PASS {2}cf-ray header present/);
  assert.match(stdout, /VERIFY OK/);
});

test("verify-app-pages: plain 403 (no challenge evidence) + flag still FAILs (exit 1)", () => {
  const { status, stdout } = runVerify(VERIFY_APP_PAGES, {
    mode: "plain403",
    allowChallenge: true,
  });
  assert.equal(status, 1, stdout);
  assert.doesNotMatch(stdout, /WARN {2}GET \/ -> 403 Cloudflare CHALLENGE/);
  assert.match(stdout, /VERIFY FAILED/);
});

test("cf_curl injects the X-Rivus-Edge-Verify header on every request when the secret is set", () => {
  const { status, stdout, headers } = runVerify(VERIFY_EDGE, {
    mode: "401",
    allowChallenge: false,
    secret: "test-secret-123",
  });
  assert.equal(status, 0, stdout);
  // 5 checks -> 5 requests, each carrying the exact header cf_curl builds.
  const lines = headers.split("\n").filter(Boolean);
  assert.equal(lines.length, 5, headers);
  for (const line of lines) {
    assert.equal(line, "X-Rivus-Edge-Verify: test-secret-123");
  }
});

test("no X-Rivus-Edge-Verify header is sent when the secret is unset", () => {
  const { status, headers } = runVerify(VERIFY_EDGE, {
    mode: "401",
    allowChallenge: false,
  });
  assert.equal(status, 0);
  assert.equal(headers, "");
});
