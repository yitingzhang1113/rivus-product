#!/usr/bin/env node

const DOMAIN = process.env.CLOUDFLARE_ZONE_NAME || "rivus.global";
const TOKEN = process.env.CLOUDFLARE_API_TOKEN;
const API = "https://api.cloudflare.com/client/v4";

// Staging MCP stable-domain support. The proxied `mcp-staging.rivus.global` CNAME
// (infra/cloudflare/routing.tf) points at AWS staging's recreatable ECS Express
// host (ri-<hash>.ecs.<region>.on.aws). That gateway routes strictly on the HTTP
// Host header and 404s any host other than its own AWS name, so Cloudflare must
// rewrite the origin Host header to the gateway hostname. Set to the same bare
// hostname as `aws_staging_mcp_ecs_hostname` in infra/cloudflare/terraform.tfvars;
// leave unset to skip the origin rule (mirrors the count-gated CNAME).
const STAGING_MCP_HOST = `mcp-staging.${DOMAIN}`;
const STAGING_MCP_ECS_HOSTNAME = process.env.AWS_STAGING_MCP_ECS_HOSTNAME || "";

// Prod MCP stable-domain support. The proxied `mcp.rivus.global` CNAME
// (infra/cloudflare/routing.tf) points at prod's stable ECS Express host
// (ri-<hash>.ecs.<region>.on.aws). Same Host-header rewrite requirement as
// staging: the gateway 404s any Host other than its own AWS name, so Cloudflare
// must rewrite the origin Host to the ECS hostname. Set to the same bare
// hostname as `aws_prod_mcp_ecs_hostname` in infra/cloudflare/terraform.tfvars;
// leave unset to skip the prod origin rule (mirrors the count-gated CNAME).
const PROD_MCP_HOST = `mcp.${DOMAIN}`;
const PROD_MCP_ECS_HOSTNAME = process.env.AWS_PROD_MCP_ECS_HOSTNAME || "";

// Edge-verify bypass (Layer 2). When RIVUS_EDGE_VERIFY_SECRET is set, emit a WAF
// custom rule that skips the challenge-capable products for requests carrying the
// exact `X-Rivus-Edge-Verify: <secret>` header on the probed hosts, so CI can
// verify the edge at full strength instead of being challenged as a datacenter
// IP. Unset -> the firewall-custom phase is left untouched (mirrors the origin
// rule's hostname gating), so a run without the secret never creates or clobbers
// custom rules. app.rivus.global is one of the probed hosts (verify-app-pages.sh).
const APP_HOST = `app.${DOMAIN}`;
const EDGE_VERIFY_SECRET = process.env.RIVUS_EDGE_VERIFY_SECRET || "";

if (!TOKEN) {
  throw new Error("CLOUDFLARE_API_TOKEN is required");
}

// The secret is spliced verbatim into verifyBypassRules()'s WAF filter
// expression; an embedded `"` could restructure the boolean so the skip rule
// matches ALL traffic on the probed hosts. Restrict to the character class the
// runbook's `openssl rand -hex 32` produces (plus - and _) so that is
// impossible by construction.
if (EDGE_VERIFY_SECRET && !/^[A-Za-z0-9_-]+$/.test(EDGE_VERIFY_SECRET)) {
  throw new Error(
    "RIVUS_EDGE_VERIFY_SECRET must match ^[A-Za-z0-9_-]+$ — it is embedded in a WAF filter expression",
  );
}

async function cf(path, options = {}) {
  const res = await fetch(`${API}${path}`, {
    ...options,
    headers: {
      Authorization: `Bearer ${TOKEN}`,
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  const body = await res.json();
  if (!body.success) {
    const msg = body.errors?.map((err) => `${err.code}: ${err.message}`).join("; ");
    throw new Error(`${options.method || "GET"} ${path} failed: ${msg}`);
  }
  return body.result;
}

async function getZoneId() {
  const zones = await cf(`/zones?name=${encodeURIComponent(DOMAIN)}`);
  const zone = zones.find((candidate) => candidate.name === DOMAIN);
  if (!zone) throw new Error(`Cloudflare zone not found: ${DOMAIN}`);
  return zone.id;
}

async function getRuleset(zoneId, phase) {
  const rulesets = await cf(`/zones/${zoneId}/rulesets`);
  return rulesets.find((ruleset) => ruleset.kind === "zone" && ruleset.phase === phase);
}

async function upsertPhaseRuleset(zoneId, phase, name, description, desiredRules, opts = {}) {
  // `prepend` puts the managed rules BEFORE the preserved unmanaged ones, so a
  // `skip` rule runs first (custom-firewall rules evaluate top-down). Default
  // false keeps cache/ratelimit/origin ordering byte-identical.
  const { prepend = false } = opts;
  const existing = await getRuleset(zoneId, phase);
  if (!existing) {
    const created = await cf(`/zones/${zoneId}/rulesets`, {
      method: "POST",
      body: JSON.stringify({
        name,
        description,
        kind: "zone",
        phase,
        rules: desiredRules,
      }),
    });
    return { id: created.id, created: true, rules: created.rules?.length || 0 };
  }

  const existingFull = await cf(`/zones/${zoneId}/rulesets/${existing.id}`);
  const managedRef = "rivus-edge-hardening";
  const preservedRules = (existingFull.rules || []).filter(
    (rule) => !String(rule.description || "").includes(managedRef),
  );
  const updated = await cf(`/zones/${zoneId}/rulesets/${existing.id}`, {
    method: "PUT",
    body: JSON.stringify({
      name: existingFull.name || name,
      description: existingFull.description || description,
      kind: existingFull.kind,
      phase: existingFull.phase,
      rules: prepend
        ? [...desiredRules, ...preservedRules]
        : [...preservedRules, ...desiredRules],
    }),
  });
  return { id: updated.id, created: false, rules: updated.rules?.length || 0 };
}

function cacheRules() {
  return [
    {
      ref: "rivus_cache_app_assets",
      description: "rivus-edge-hardening: cache immutable app assets",
      expression: `(http.host eq "${DOMAIN}" and starts_with(http.request.uri.path, "/app/assets/"))`,
      action: "set_cache_settings",
      action_parameters: {
        cache: true,
        edge_ttl: { mode: "override_origin", default: 31536000 },
        browser_ttl: { mode: "override_origin", default: 31536000 },
      },
      enabled: true,
    },
    {
      ref: "rivus_bypass_dynamic_paths",
      description: "rivus-edge-hardening: bypass cache for dynamic API and websocket paths",
      expression: `(http.host eq "${DOMAIN}" and (starts_with(http.request.uri.path, "/api/") or starts_with(http.request.uri.path, "/ws/") or starts_with(http.request.uri.path, "/auth/")))`,
      action: "set_cache_settings",
      action_parameters: { cache: false },
      enabled: true,
    },
  ];
}

function rateLimitRules() {
  return [
    {
      ref: "rivus_auth_rate_limit",
      description: "rivus-edge-hardening: challenge abusive auth traffic",
      expression: `(http.host eq "${DOMAIN}" and (starts_with(http.request.uri.path, "/auth/") or starts_with(http.request.uri.path, "/api/auth/")))`,
      action: "managed_challenge",
      ratelimit: {
        characteristics: ["ip.src", "http.request.uri.path"],
        period: 60,
        requests_per_period: 30,
        mitigation_timeout: 0,
      },
      enabled: true,
    },
    {
      ref: "rivus_expensive_api_rate_limit",
      description: "rivus-edge-hardening: challenge bursts on expensive research endpoints",
      expression: `(http.host eq "${DOMAIN}" and (starts_with(http.request.uri.path, "/api/research/") or starts_with(http.request.uri.path, "/api/alpha/") or starts_with(http.request.uri.path, "/api/ml/")))`,
      action: "managed_challenge",
      ratelimit: {
        characteristics: ["ip.src", "http.request.uri.path"],
        period: 60,
        requests_per_period: 120,
        mitigation_timeout: 0,
      },
      enabled: true,
    },
    {
      // Bounds the MCP server's unbounded in-memory OAuth state (a DoS the
      // security review flagged on the single prod MCP task). The state-creating
      // endpoints are dynamic client registration (/register), the authorization
      // endpoint (/authorize), and the device flow (/device/*, incl.
      // device_records + user_code_index in rivus/mcp/oauth.py). The MCP SDK
      // mounts these inside the /mcp sub-app AND advertises them at the issuer
      // path (issuer = https://host/mcp), so the canonical, metadata-driven
      // endpoints a compliant client uses are /mcp/register, /mcp/authorize,
      // /mcp/device/* — the root-level forms are additive aliases. We match BOTH
      // forms, but NOT the bare /mcp (or /mcp/) streamable tool surface a normal
      // client hammers during a session, which is left untouched. Per-IP (not
      // per-path) so a flood spreading across the OAuth endpoints still
      // aggregates to one counter. 60/60s is generous headroom over a legitimate
      // handshake (each of these is called ~once per login; device-token polling
      // stays ~12/min at the RFC 5s interval) while capping a
      // registration/device-code flood. Covers both prod and staging MCP hosts.
      ref: "rivus_mcp_oauth_rate_limit",
      description:
        "rivus-edge-hardening: challenge abusive MCP OAuth traffic to bound in-memory OAuth state",
      expression: `(http.host in {"${PROD_MCP_HOST}" "${STAGING_MCP_HOST}"} and (starts_with(http.request.uri.path, "/register") or starts_with(http.request.uri.path, "/authorize") or starts_with(http.request.uri.path, "/device") or starts_with(http.request.uri.path, "/mcp/register") or starts_with(http.request.uri.path, "/mcp/authorize") or starts_with(http.request.uri.path, "/mcp/device")))`,
      action: "managed_challenge",
      ratelimit: {
        characteristics: ["ip.src"],
        period: 60,
        requests_per_period: 60,
        mitigation_timeout: 0,
      },
      enabled: true,
    },
  ];
}

function originRules() {
  // Each override is emitted only when its ECS hostname is configured, so a rule
  // never references an empty host_header. main() runs this phase whenever EITHER
  // hostname is set.
  const rules = [];
  if (STAGING_MCP_ECS_HOSTNAME) {
    rules.push({
      ref: "rivus_mcp_staging_host_override",
      description:
        "rivus-edge-hardening: rewrite Host to the ECS Express origin so mcp-staging reaches the gateway",
      expression: `(http.host eq "${STAGING_MCP_HOST}")`,
      action: "route",
      action_parameters: { host_header: STAGING_MCP_ECS_HOSTNAME },
      enabled: true,
    });
  }
  if (PROD_MCP_ECS_HOSTNAME) {
    rules.push({
      ref: "rivus_mcp_prod_host_override",
      description:
        "rivus-edge-hardening: rewrite Host to the ECS Express origin so mcp reaches the gateway",
      expression: `(http.host eq "${PROD_MCP_HOST}")`,
      action: "route",
      action_parameters: { host_header: PROD_MCP_ECS_HOSTNAME },
      enabled: true,
    });
  }
  return rules;
}

function verifyBypassRules() {
  // Skip the challenge-capable products for edge-verify probes that prove
  // themselves with the exact secret header, on the three hosts the verify
  // scripts hit. Scoped to that exact header match so it NEVER relaxes security
  // for real clients — a request without the secret is unaffected.
  //
  // `ruleset: "current"` skips the remaining rules in this custom-firewall phase;
  // `phases: ["http_ratelimit"]` skips the managed_challenge OAuth limiter; the
  // `products` are the challenge-capable products valid on the Free plan
  // (securityLevel, bic = browser integrity check, uaBlock, zoneLockdown, hot).
  // `waf` / `bot_management` are deliberately absent — they are paid-plan only.
  // Free-tier Bot Fight Mode is NOT skippable by a WAF custom rule; if that is
  // the challenging product, Layer 1 (the verify-script downgrade) is the
  // operative CI fix and this rule helps only for the products listed here.
  return [
    {
      ref: "rivus_edge_verify_bypass",
      description:
        "rivus-edge-hardening: skip challenge products for authenticated edge-verify probes (exact X-Rivus-Edge-Verify header)",
      expression:
        `(http.host in {"${PROD_MCP_HOST}" "${STAGING_MCP_HOST}" "${APP_HOST}"} and ` +
        `http.request.headers["x-rivus-edge-verify"][0] eq "${EDGE_VERIFY_SECRET}")`,
      action: "skip",
      action_parameters: {
        ruleset: "current",
        phases: ["http_ratelimit"],
        products: ["securityLevel", "bic", "uaBlock", "zoneLockdown", "hot"],
      },
      enabled: true,
    },
  ];
}

async function main() {
  const zoneId = await getZoneId();
  const cache = await upsertPhaseRuleset(
    zoneId,
    "http_request_cache_settings",
    "Rivus cache hardening",
    "Cache static app assets and bypass dynamic API paths.",
    cacheRules(),
  );
  const rateLimit = await upsertPhaseRuleset(
    zoneId,
    "http_ratelimit",
    "Rivus rate limiting",
    "Protect auth and expensive research endpoints from bursts.",
    rateLimitRules(),
  );

  // Origin Host override for the staging and/or prod MCP stable domains. Managed
  // when EITHER ECS Express hostname is provided; otherwise the phase is left
  // untouched so unset values never tear down or empty an unrelated origin
  // ruleset. originRules() emits only the override(s) whose hostname is set.
  const originHostOverride =
    STAGING_MCP_ECS_HOSTNAME || PROD_MCP_ECS_HOSTNAME
      ? await upsertPhaseRuleset(
          zoneId,
          "http_request_origin",
          "Rivus origin overrides",
          "Rewrite the origin Host header for stable MCP domains.",
          originRules(),
        )
      : { skipped: "AWS_STAGING_MCP_ECS_HOSTNAME and AWS_PROD_MCP_ECS_HOSTNAME unset" };

  // Edge-verify bypass, gated exactly like the origin rule: touch the
  // firewall-custom phase ONLY when the secret is set. Prepended so the skip
  // rule runs before any unmanaged custom rule; the managed-ref preservation in
  // upsertPhaseRuleset keeps unmanaged rules across re-runs.
  const verifyBypass = EDGE_VERIFY_SECRET
    ? await upsertPhaseRuleset(
        zoneId,
        "http_request_firewall_custom",
        "Rivus edge verify bypass",
        "Skip challenge products for authenticated edge-verify probes.",
        verifyBypassRules(),
        { prepend: true },
      )
    : { skipped: "RIVUS_EDGE_VERIFY_SECRET unset" };

  console.log(
    JSON.stringify(
      {
        zone: DOMAIN,
        cache,
        rateLimit,
        originHostOverride,
        verifyBypass,
      },
      null,
      2,
    ),
  );
}

main().catch((err) => {
  console.error(err.message);
  process.exit(1);
});
