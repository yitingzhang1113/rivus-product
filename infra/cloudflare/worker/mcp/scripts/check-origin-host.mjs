#!/usr/bin/env node
// Origin-host drift check for the rivus-mcp-router Worker.
//
// The prod MCP ECS Express origin host (ri-<hash>.ecs.us-east-1.on.aws) is
// referenced in several places that must stay in lock-step, or the edge silently
// half-applies (Worker fetches host A while the CNAME/metadata assume host B).
// This asserts the committed sources agree. Run from anywhere — paths resolve
// from this file's location, not cwd.
//
// Committed sources compared:
//   1. infra/cloudflare/worker/mcp/wrangler.toml   -> RIVUS_MCP_ORIGIN_HOST
//      (the Worker's fetch target — the functional value)
//   2. infra/cloudflare/terraform.tfvars.example   -> aws_prod_mcp_ecs_hostname
//      (documents the CNAME target)
//   3. infra/aws/prod/terraform.tfvars             -> rivus_mcp_public_url host
//      (only while it still advertises the ri-hash host; after the cutover it
//      becomes https://mcp.rivus.global/mcp and no longer carries the origin
//      host, so this comparison is skipped — noted, not failed)
//
// KNOWN LIMITATION: the live CNAME target lives in infra/cloudflare/terraform.tfvars,
// which is gitignored (operator-owned), so it cannot be checked in CI. The
// .example is the committed stand-in. Keep the two in sync by hand when the host
// changes; this check catches worker/doc/prod-tfvars drift, not the gitignored
// CNAME. A stronger single-source model (a committed host file both terraform
// and wrangler read) is noted in the worker README as a possible follow-up.

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "../../../../.."); // scripts/ -> mcp -> worker -> cloudflare -> infra -> repo

function read(relPath) {
  return readFileSync(resolve(REPO_ROOT, relPath), "utf8");
}

// Match `KEY = "value"` (HCL/TOML string assignment), first occurrence.
function matchAssignment(text, key) {
  const re = new RegExp(`^\\s*${key}\\s*=\\s*"([^"]+)"`, "m");
  const m = text.match(re);
  return m ? m[1] : null;
}

function hostFromUrl(url) {
  return new URL(url).host;
}

const sources = [];

const wranglerHost = matchAssignment(
  read("infra/cloudflare/worker/mcp/wrangler.toml"),
  "RIVUS_MCP_ORIGIN_HOST",
);
if (!wranglerHost) {
  console.error("FAIL: RIVUS_MCP_ORIGIN_HOST not found in wrangler.toml");
  process.exit(1);
}
sources.push(["wrangler.toml RIVUS_MCP_ORIGIN_HOST", wranglerHost]);

const exampleHost = matchAssignment(
  read("infra/cloudflare/terraform.tfvars.example"),
  "aws_prod_mcp_ecs_hostname",
);
if (!exampleHost) {
  console.error(
    "FAIL: aws_prod_mcp_ecs_hostname not found in infra/cloudflare/terraform.tfvars.example",
  );
  process.exit(1);
}
sources.push(["terraform.tfvars.example aws_prod_mcp_ecs_hostname", exampleHost]);

const prodPublicUrl = matchAssignment(
  read("infra/aws/prod/terraform.tfvars"),
  "rivus_mcp_public_url",
);
if (!prodPublicUrl) {
  console.error(
    "FAIL: rivus_mcp_public_url not found in infra/aws/prod/terraform.tfvars",
  );
  process.exit(1);
}
const prodHost = hostFromUrl(prodPublicUrl);
const CUTOVER_HOST = "mcp.rivus.global";
const preCutover = prodHost !== CUTOVER_HOST;
if (preCutover) {
  sources.push(["infra/aws/prod/terraform.tfvars rivus_mcp_public_url host", prodHost]);
}

const expected = sources[0][1];
const mismatches = sources.filter(([, host]) => host !== expected);

for (const [label, host] of sources) {
  console.log(`  ${host === expected ? "ok " : "BAD"}  ${host}   (${label})`);
}
if (!preCutover) {
  console.log(
    `  --   ${prodHost}   (infra/aws/prod/terraform.tfvars rivus_mcp_public_url — post-cutover, origin host not carried; comparison skipped)`,
  );
}

if (mismatches.length > 0) {
  console.error(
    `\nFAIL: origin-host drift — ${sources.length} committed sources must all equal ` +
      `"${expected}" but ${mismatches.length} differ. Update every reference together ` +
      `(and the gitignored infra/cloudflare/terraform.tfvars CNAME) before deploying.`,
  );
  process.exit(1);
}

console.log(
  `\nPASS: origin host consistent across ${sources.length} committed source(s): ${expected}`,
);
