locals {
  account_id      = data.aws_caller_identity.current.account_id
  partition       = data.aws_partition.current.partition
  resource_prefix = "${var.name_prefix}-${var.environment}"

  # Queue name is defined here as a plain string (not read off
  # module.batch_compute.job_queue_name) so it can be both passed into the
  # batch_compute module as the queue's name AND embedded in RIVUS_BATCH_JOB_QUEUE
  # below, which is fed back into the same module via runtime_environment.
  # Referencing the module output here would create a module self-reference cycle.
  batch_job_queue_name = "${local.resource_prefix}-compute-queue"

  # THE single source every market-data GetSecretValue allowlist in this module
  # derives from (batch.tf, compute_worker.tf, trading_worker.tf). Adding a vendor
  # here lands it on every role at once, instead of half-landing on some. Must
  # stay equal to rivus/secrets_loader.py::_MARKET_DATA_SECRET_TEMPLATES (bare
  # group names, without the "rivus/{env}/" prefix); that equality is enforced by
  # tests/infra/test_market_data_secret_allowlist_parity.py.
  #
  # This module does NOT create these secrets — they are operator-uploaded per
  # environment (rivus/secrets_loader.py), so the grants are ARN name patterns
  # rather than resolved resource ARNs.
  market_data_secret_names = [
    "tiingo",
    "alpaca",
    "twelve_data",
    "polygon",
    "sec_xbrl",
    "databento",
  ]

  market_data_secret_arns = [
    for name in local.market_data_secret_names :
    "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:rivus/${var.environment}/${name}-*"
  ]

  # Memory is sized against ECS *registered* capacity, never the instance spec
  # sheet: the ECS agent and OS reserve host memory, so a nominal 8 GiB m5.large
  # registers 7707 MiB and a nominal 32 GiB m5.2xlarge registers 31358 MiB
  # (both measured off live container instances, 2026-08-19). A "8192" spec
  # therefore fit NO m5.large and no c5.xlarge at all, silently collapsing the
  # four-family pool in var.batch_instance_types down to m5.2xlarge/m5.xlarge
  # and leaving every such job hostage to a single Spot pool -- which is exactly
  # how a capacity reclaim emptied the compute environment on 2026-08-19.
  # 7168 fits m5.large exactly (one task, 2 of 2 vCPU) and packs four per
  # m5.2xlarge.
  #
  # backtest-highmem is 15360, not 16384, for the same reason: 2 * 15360 =
  # 30720 fits a 31358 MiB host where 2 * 16384 does not, so it packs two per
  # m5.2xlarge instead of one and stops stranding half of every host it lands
  # on. 15679 (31358 // 2) is the hard ceiling if it ever needs to go back up
  # while still packing two. Know the risk before raising or lowering it:
  # high_memory is the TERMINAL tier of the OOM escalation ladder
  # (rivus/backtest_memory_profile.py:53 returns None for it, and
  # rivus/mcp/tools.py:857 turns that None into an un-retried terminal
  # failure), so a job needing more than this dies rather than escalating.
  # rivus/worker/db_dispatch.py logs batch_job_peak_rss on every backtest exit
  # path -- that is the evidence to resize from, not the instance spec sheet.
  batch_job_specs = {
    autoresearch = { vcpu = "4", memory = "7168" }
    ml_train     = { vcpu = "4", memory = "16384" }
    # Job definitions are the sole CPU/memory authority. Batch submissions may
    # override command and environment only. Backtests use fixed 4/7/15 GiB
    # job definitions selected from server-owned durable attempt metadata.
    backtest         = { vcpu = "2", memory = "4096" }
    backtest-medium  = { vcpu = "2", memory = "7168" }
    backtest-highmem = { vcpu = "4", memory = "15360" }
    tune             = { vcpu = "2", memory = "4096" }
    backfill         = { vcpu = "1", memory = "2048" }
    field_ingestion  = { vcpu = "1", memory = "2048" }
    # Vendor tick/depth backfill: one symbol x one UTC day per job, network-bound
    # like field_ingestion and on the same ingest queue.
    vendor_tick_ingest = { vcpu = "1", memory = "2048" }
    engine             = { vcpu = "2", memory = "4096" }
    compute_ic         = { vcpu = "2", memory = "4096" }
    ml_labels          = { vcpu = "2", memory = "7168" }
  }

  datadog_environment = var.datadog_enabled ? [
    { name = "RIVUS_DATADOG_ENABLED", value = "1" },
    { name = "DD_TRACE_ENABLED", value = "true" },
    { name = "DD_SITE", value = var.datadog_site },
    { name = "DD_ENV", value = var.datadog_env },
    { name = "DD_VERSION", value = local.resource_prefix },
    { name = "DD_TAGS", value = "team:rivus,app:rivus" },
    { name = "DD_LOGS_INJECTION", value = "true" },
    { name = "DD_LLMOBS_ENABLED", value = "1" },
    { name = "DD_LLMOBS_ML_APP", value = var.datadog_llmobs_ml_app },
    { name = "DD_LLMOBS_AGENTLESS_ENABLED", value = var.datadog_agentless_enabled ? "true" : "false" },
  ] : []

  datadog_no_agent_environment = var.datadog_enabled ? [
    { name = "DD_RUNTIME_METRICS_ENABLED", value = "false" },
  ] : []

  datadog_api_key_secret_environment = [
    for item in local.service_secret_environment : {
      name      = item.name
      valueFrom = item.value_from
    }
    if item.name == "DD_API_KEY"
  ]

  # ADR-060: restored for the trading worker's optional Datadog sidecar
  # container (trading_worker.tf). It configures the in-task Datadog agent for
  # ECS Fargate APM/DogStatsD; depends only on surviving var.datadog_* inputs
  # and local.resource_prefix.
  datadog_agent_environment = var.datadog_enabled ? [
    { name = "ECS_FARGATE", value = "true" },
    { name = "DD_SITE", value = var.datadog_site },
    { name = "DD_ENV", value = var.datadog_env },
    { name = "DD_HOSTNAME", value = local.resource_prefix },
    { name = "DD_APM_ENABLED", value = "true" },
    { name = "DD_APM_NON_LOCAL_TRAFFIC", value = "true" },
    { name = "DD_DOGSTATSD_NON_LOCAL_TRAFFIC", value = "true" },
  ] : []

  rivus_base_runtime_environment = concat(
    module.rivus_worker_env.base_environment,
    local.datadog_environment,
  )

  rivus_runtime_environment = concat(
    local.rivus_base_runtime_environment,
    local.datadog_no_agent_environment,
  )

  service_secret_environment = [
    for name, value_from in var.service_secrets : {
      name       = name
      value_from = value_from
    }
  ]

  # Underlying secret ARNs for the ECS/Batch container-injected secrets. Each
  # var.service_secrets value is "<secret-arn>[:json-key::]"; keeping the first 7
  # colon segments strips any ":json-key::" selector so execution roles (and the
  # Batch job-execution role) grant GetSecretValue on exactly the injected secrets
  # — RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN (secrets.tf), plus any
  # caller-provided extras such as DD_API_KEY. Runtimes fetch their own
  # rivus/{env}/* startup groups on the task roles (rivus/secrets_loader.py, PR
  # #626); these injected tokens arrive only as env vars.
  service_secret_arns = distinct([
    for value_from in values(var.service_secrets) :
    join(":", slice(split(":", value_from), 0, 7))
  ])

  mcp_public_url_environment = trimspace(var.rivus_mcp_public_url) != "" ? [
    {
      name  = "RIVUS_MCP_PUBLIC_URL"
      value = trimsuffix(trimspace(var.rivus_mcp_public_url), "/")
    }
  ] : []

  rivus_app_url_environment = trimspace(var.rivus_app_url) != "" ? [
    {
      name  = "RIVUS_APP_URL"
      value = trimsuffix(trimspace(var.rivus_app_url), "/")
    }
  ] : []

  # RIVUS_CORS_ORIGINS is injected only into the server (the only service that
  # runs the CORS middleware). An explicit rivus_cors_origins wins; otherwise it
  # falls back to trusting exactly rivus_app_url. When both are empty the var is
  # omitted and the server (RIVUS_ENV != local/validate here) yields an empty
  # allow-list — no cross-origin browser access.
  rivus_cors_origins_environment = trimspace(var.rivus_cors_origins) != "" ? [
    {
      name  = "RIVUS_CORS_ORIGINS"
      value = trimspace(var.rivus_cors_origins)
    }
    ] : (trimspace(var.rivus_app_url) != "" ? [
      {
        name  = "RIVUS_CORS_ORIGINS"
        value = trimsuffix(trimspace(var.rivus_app_url), "/")
      }
  ] : [])

  # ADR-060: the always-on staging trading worker (trading_worker.tf) is reached
  # server-side via TRADING_WORKER_URL on its internal ALB, wired the same way the
  # pre-teardown compute worker's URL var was. The var.trading_worker_enabled guard
  # means the aws_lb.trading_worker[0] index is only evaluated when the ALB exists;
  # an empty list when disabled leaves the var absent (prod/other roots keep it off).
  # docs/architecture/v3/30_rivus_service_architecture.md §5.2 lists
  # TRADING_WORKER_URL in the same allowlist row as the compute worker's URL.
  trading_worker_url_environment = var.trading_worker_enabled ? [
    {
      name  = "TRADING_WORKER_URL"
      value = "http://${aws_lb.trading_worker[0].dns_name}"
    }
  ] : []

  # ADR-061: COMPUTE_WORKER_URL for the server, the internal ALB endpoint of the
  # restored compute worker (compute_worker.tf). Same var.compute_worker_enabled
  # guard shape as trading_worker_url_environment.
  compute_worker_url_environment = var.compute_worker_enabled ? [
    {
      name  = "COMPUTE_WORKER_URL"
      value = "http://${aws_lb.compute_worker[0].dns_name}"
    }
  ] : []

  # ADR-072: derivation now owned by the shared rivus_worker_env module (see its
  # locals.tf for the ADR-061 rationale comment this local used to carry).
  rivus_internal_api_url = module.rivus_worker_env.rivus_internal_api_url

  # Agent worker runs the same runtime env as the server plus worker-only flags
  # (local agent runner; require internal-token auth on inbound calls).
  # COMPUTE_WORKER_URL is required too: ML campaigns dispatch the final
  # full-training run from the agent worker, which otherwise falls back to a
  # loopback default and dies with "All connection attempts failed" (staging
  # verified 2026-07-05, campaign b4868318).
  agent_worker_environment = concat(
    local.rivus_runtime_environment,
    local.compute_worker_url_environment,
    local.trading_worker_url_environment,
    [
      { name = "RIVUS_AGENT_RUNNER_BACKEND", value = "local" },
      { name = "RIVUS_AGENT_WORKER_REQUIRE_INTERNAL_AUTH", value = "true" },
      { name = "RIVUS_WORKTREE_ROOT", value = "/data/user-worktrees" },
      { name = "RIVUS_INTERNAL_API_URL", value = local.rivus_internal_api_url },
    ],
  )

  # AGENT_WORKER_URL for the server, derived from the agent worker's ECS Express
  # gateway endpoint. A for-comprehension over the (0 or 1) Express agent-worker
  # instances yields the env entry only when Express is enabled — no count[0]
  # hazard and one-directional dependency.
  agent_worker_url_environment = [
    for svc in aws_ecs_express_gateway_service.rivus_agent_worker : {
      name  = "AGENT_WORKER_URL"
      value = try(svc.ingress_paths[0].endpoint, "")
    }
  ]

  # Deliberately NOT injected into server_environment: the server sets its own
  # loopback RIVUS_INTERNAL_API_URL via os.environ.setdefault at startup
  # (rivus/__main__.py), and a container-env value would override loopback with
  # a public-endpoint hairpin (docs/architecture/v3/30_rivus_service_architecture.md
  # documents this var as the worker->server callback only).
  server_environment = concat(
    local.rivus_runtime_environment,
    local.agent_worker_url_environment,
    local.compute_worker_url_environment,
    local.trading_worker_url_environment,
    local.mcp_public_url_environment,
    local.rivus_app_url_environment,
    local.rivus_cors_origins_environment,
  )
}
