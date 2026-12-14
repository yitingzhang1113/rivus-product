locals {
  base_environment = concat([
    { name = "AWS_DEFAULT_REGION", value = var.aws_region },
    { name = "AWS_REGION", value = var.aws_region },
    { name = "AWS_SECRETS_ENABLED", value = "true" },
    { name = "AWS_SECRETS_ENV", value = var.environment },
    # RIVUS_ENV drives the user-code sandbox's fail-closed network-isolation gate
    # (ADR-031 §9). The Batch jobs now run on EC2 with CAP_SYS_ADMIN granted (see
    # batch.tf linuxParameters), so `unshare --net` succeeds and the sandbox
    # creates the empty net namespace. Without this var the runtime default
    # ("local") would let a user-submitted strategy run WITHOUT network isolation.
    # var.environment is a deployed env name ("staging"/"prod") here, which
    # _requires_network_isolation() treats as a deployed env → fail closed.
    { name = "RIVUS_ENV", value = var.environment },
    { name = "RIVUS_BACKEND", value = "dynamodb" },
    { name = "RIVUS_BATCH_JOB_DEFINITION", value = var.batch_job_definition_name },
    { name = "RIVUS_BATCH_JOB_QUEUE", value = var.batch_job_queue_name },
    { name = "RIVUS_CLOUD_BACKEND", value = "aws" },
    { name = "RIVUS_DATA_ROOT", value = "/data" },
    { name = "RIVUS_BAR_CACHE_ROOT", value = "/data/bar" },
    { name = "RIVUS_DYNAMO_SCOPED_ROLE_ARN", value = var.dynamo_scoped_role_arn },
    { name = "RIVUS_DYNAMO_TABLE", value = var.dynamo_table_name },
    { name = "RIVUS_GIT_SHA", value = var.git_sha },
    { name = "RIVUS_LOG_LEVEL", value = "info" },
    { name = "RIVUS_PYTHON_BIN", value = "python3" },
    { name = "RIVUS_RELEASE_ID", value = var.release_id },
    { name = "RIVUS_S3_BUCKET", value = var.s3_bucket_name },
    { name = "RIVUS_SIGNALS_TABLE", value = var.signals_table_name },
    { name = "RIVUS_STORE_BACKEND", value = "dynamodb" },
    { name = "RIVUS_BACKEND_IMAGE", value = trimspace(var.rivus_image) },
    { name = "RIVUS_AGENT_WORKER_IMAGE", value = trimspace(var.rivus_image) },
    { name = "S3_BUCKET", value = var.s3_bucket_name },
    { name = "WORKER_BACKEND", value = "aws_batch" },
    ],
    # Omitted entirely (not emitted as an empty string) when the caller has not
    # provisioned the live-tier queue — see variables.tf on batch_live_job_queue_name.
    trimspace(var.batch_live_job_queue_name) != "" ? [
      { name = "RIVUS_BATCH_LIVE_JOB_QUEUE", value = var.batch_live_job_queue_name },
    ] : [],
    # Same conditional-omission pattern as the live queue above, for the paper-tier
    # queue — see variables.tf on batch_paper_job_queue_name.
    trimspace(var.batch_paper_job_queue_name) != "" ? [
      { name = "RIVUS_BATCH_PAPER_JOB_QUEUE", value = var.batch_paper_job_queue_name },
    ] : [],
    # Same conditional-omission pattern again, for the ingest-tier queue — see
    # variables.tf on batch_ingest_job_queue_name. Unlike the two above, this tier
    # is selected by workload class (field_ingestion) rather than engine mode.
    trimspace(var.batch_ingest_job_queue_name) != "" ? [
      { name = "RIVUS_BATCH_INGEST_JOB_QUEUE", value = var.batch_ingest_job_queue_name },
    ] : []
  )

  # ADR-061: Rivus server base URL the agent worker calls for internal APIs
  # (worldview, auth, ML training readiness, campaign persistence). Explicit
  # override first; otherwise derived from the public MCP URL (server base +
  # /mcp), which every hosted deploy already requires. An empty value silently
  # breaks agent tools: get_ml_training_setup and friends return "not available
  # right now" and ML campaigns stall at propose_experiment (staging verified
  # 2026-07-05, pre-teardown).
  rivus_internal_api_url = (
    trimspace(var.agent_worker_internal_api_url) != ""
    ? trimspace(var.agent_worker_internal_api_url)
    : trimsuffix(trimsuffix(trimspace(var.rivus_mcp_public_url), "/"), "/mcp")
  )
}
