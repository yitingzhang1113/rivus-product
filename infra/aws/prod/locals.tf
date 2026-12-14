locals {
  account_id   = data.aws_caller_identity.current.account_id
  partition    = data.aws_partition.current.partition
  cluster_name = var.cluster_name

  # Underlying secret ARNs for the ECS container-injected secrets. Each
  # var.ecs_secret_environment value is "<secret-arn>[:json-key::]"; keeping the
  # first 7 colon segments strips any ":json-key::" selector so the execution
  # roles grant GetSecretValue on exactly the injected secrets (today
  # RIVUS_SERVER_SECRET / RIVUS_INTERNAL_SERVICE_TOKEN, both JSON-key selectors
  # on rivus/prod/rivus; stays correct if e.g. a Datadog key ARN is added later).
  # These are container-injected only — the runtime never fetches them itself
  # (rivus/secrets_loader.py loads rivus/{env}/* groups; the tokens arrive as env
  # vars). See PR #626.
  ecs_injected_secret_arns = distinct([
    for value_from in values(var.ecs_secret_environment) :
    join(":", slice(split(":", value_from), 0, 7))
  ])

  ecs_datadog_environment = var.datadog_enabled ? [
    { name = "RIVUS_DATADOG_ENABLED", value = "1" },
    { name = "DD_TRACE_ENABLED", value = "true" },
    { name = "DD_SITE", value = var.datadog_site },
    { name = "DD_ENV", value = var.datadog_env },
    { name = "DD_VERSION", value = local.cluster_name },
    { name = "DD_TAGS", value = "team:rivus,app:rivus" },
    { name = "DD_RUNTIME_METRICS_ENABLED", value = "true" },
    { name = "DD_LOGS_INJECTION", value = "true" },
    { name = "DD_LLMOBS_ENABLED", value = "1" },
    { name = "DD_LLMOBS_ML_APP", value = var.datadog_llmobs_ml_app },
    { name = "DD_LLMOBS_AGENTLESS_ENABLED", value = var.datadog_agentless_enabled ? "true" : "false" },
  ] : []

  # karpenter_node_iam_role_name commented out alongside karpenter.tf
  # karpenter_node_iam_role_name = "${local.cluster_name}-karpenter-node"
}
