module "runtime" {
  source = "../modules/aws_batch_runtime"

  aws_region                                 = var.aws_region
  environment                                = var.environment
  name_prefix                                = var.name_prefix
  vpc_cidr                                   = var.vpc_cidr
  azs                                        = var.azs
  rivus_image                                = var.rivus_server_image
  rivus_mcp_public_url                       = var.rivus_mcp_public_url
  rivus_app_url                              = var.rivus_app_url
  release_id                                 = var.release_id
  git_sha                                    = var.git_sha
  batch_max_vcpus                            = var.batch_max_vcpus
  local_backtest_executor_principal_user_ids = var.local_backtest_executor_principal_user_ids
  scoped_dynamodb_dev_trusted_principal_arns = var.scoped_dynamodb_dev_trusted_principal_arns
  # Terraform-managed server secrets (secrets.tf) always take precedence so the
  # required keys (RIVUS_SERVER_SECRET, RIVUS_INTERNAL_SERVICE_TOKEN) are
  # guaranteed to resolve to valid ARNs; var.service_secrets may add extra keys.
  service_secrets = merge(var.service_secrets, local.managed_service_secrets)
  tags            = var.tags

  datadog_enabled           = var.datadog_enabled
  datadog_site              = var.datadog_site
  datadog_env               = var.datadog_env
  datadog_agent_image       = var.datadog_agent_image
  datadog_llmobs_ml_app     = var.datadog_llmobs_ml_app
  datadog_agentless_enabled = var.datadog_agentless_enabled

  # Always-on Express MCP server (ADR-056). Staging mirrors prod's single hosted
  # server; Redis/worker fleet stays deprovisioned (ADR-055). Literal `true` —
  # not a topology-profile-derived value — so the Express server cannot be
  # toggled off by any profile, tfvars, or -var (ADR-145 Decision 4).
  express_server_enabled              = true
  express_server_service_name         = var.express_server_service_name
  express_server_cpu                  = var.express_server_cpu
  express_server_memory               = var.express_server_memory
  express_server_min_tasks            = var.express_server_min_tasks
  express_server_max_tasks            = var.express_server_max_tasks
  express_server_scaling_metric       = var.express_server_scaling_metric
  express_server_scaling_target_value = var.express_server_scaling_target_value

  # Rivus UI server (restored; narrows ADR-055 like ADR-056 did for the MCP
  # server). Serves the React bundle and reverse-proxies /api /auth /mcp /ws to
  # the Express MCP server above, so hosted MCP OAuth login has a page to land on.
  rivus_ui_image                 = var.rivus_ui_image
  ui_server_enabled              = local.staging_topology_services.ui
  ui_server_service_name         = var.ui_server_service_name
  ui_server_cpu                  = var.ui_server_cpu
  ui_server_memory               = var.ui_server_memory
  ui_server_min_tasks            = var.ui_server_min_tasks
  ui_server_max_tasks            = var.ui_server_max_tasks
  ui_server_scaling_metric       = var.ui_server_scaling_metric
  ui_server_scaling_target_value = var.ui_server_scaling_target_value

  # Always-on trading worker (ADR-018 fourth service, restored by ADR-060 —
  # narrows ADR-055 like ADR-056/058 did for the MCP/UI servers). Behind an
  # internal ALB; the server reaches it via TRADING_WORKER_URL. Stands alone,
  # independent of ui_server_enabled and the still-deleted worker flags.
  trading_worker_enabled   = local.staging_topology_services.trading
  trading_worker_cpu       = var.trading_worker_cpu
  trading_worker_memory    = var.trading_worker_memory
  trading_worker_min_tasks = var.trading_worker_min_tasks

  # Always-on agent + compute workers (ADR-018 second/third services, restored
  # by ADR-061 — narrows ADR-055 like ADR-056/058/060 did for the other three
  # services). The agent worker is an ECS Express gateway service; the compute
  # worker is behind an internal ALB, same shape as the trading worker.
  agent_worker_enabled              = local.staging_topology_services.agent
  agent_worker_service_name         = var.agent_worker_service_name
  agent_worker_internal_api_url     = var.agent_worker_internal_api_url
  agent_worker_cpu                  = var.agent_worker_cpu
  agent_worker_memory               = var.agent_worker_memory
  agent_worker_min_tasks            = var.agent_worker_min_tasks
  agent_worker_max_tasks            = var.agent_worker_max_tasks
  agent_worker_scaling_metric       = var.agent_worker_scaling_metric
  agent_worker_scaling_target_value = var.agent_worker_scaling_target_value

  compute_worker_enabled   = local.staging_topology_services.compute
  compute_worker_cpu       = var.compute_worker_cpu
  compute_worker_memory    = var.compute_worker_memory
  compute_worker_min_tasks = var.compute_worker_min_tasks
}
