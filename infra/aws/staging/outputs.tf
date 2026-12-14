output "aws_region" {
  value = module.runtime.aws_region
}

output "release_id" {
  description = "Release identifier applied to staging; read by the deploy workflow to confirm the running server/UI have picked up this deploy."
  value       = module.runtime.release_id
}

output "git_sha" {
  description = "Git SHA applied to staging; read by the deploy workflow to confirm the running server/UI have picked up this deploy."
  value       = module.runtime.git_sha
}

output "resource_prefix" {
  value = module.runtime.resource_prefix
}

output "s3_bucket" {
  value = module.runtime.s3_bucket
}

output "dynamodb_store_table" {
  value = module.runtime.dynamodb_store_table
}

output "dynamodb_signals_table" {
  value = module.runtime.dynamodb_signals_table
}

output "efs_id" {
  value = module.runtime.efs_id
}

output "efs_root_access_point_id" {
  value = module.runtime.efs_root_access_point_id
}

output "batch_job_queue_name" {
  value = module.runtime.batch_job_queue_name
}

output "batch_job_definition_arns" {
  value = module.runtime.batch_job_definition_arns
}

output "rivus_staging_local_backtest_executor_role_arn" {
  description = "Optional staging-only executor role for make rivus-local-backtest; null until exact developer role allow-list is configured."
  value       = module.runtime.local_backtest_executor_role_arn
}

output "rivus_staging_dynamo_scoped_role_arn" {
  description = "Per-user DynamoDB role required by make rivus-local-backtest."
  value       = module.runtime.dynamo_scoped_role_arn
}

output "rivus_staging_server_url" {
  description = "Public AWS ECS Express URL for the always-on staging Rivus MCP server (ADR-056)."
  value       = module.runtime.rivus_server_url
}

output "rivus_runtime_environment" {
  description = "Non-secret Rivus runtime environment values managed by Terraform for Batch jobs."
  value       = module.runtime.rivus_runtime_environment
}

output "rivus_staging_ui_url" {
  description = "Public AWS ECS Express URL for the staging Rivus UI when ui_server_enabled=true."
  value       = module.runtime.rivus_ui_url
}

output "rivus_staging_trading_worker_url" {
  description = "Internal ALB URL for the always-on staging trading worker (ADR-060); consumed server-side via TRADING_WORKER_URL."
  value       = module.runtime.rivus_trading_worker_url
}

output "rivus_staging_agent_worker_url" {
  description = "ECS Express gateway URL for the always-on staging agent worker (ADR-061); consumed server-side via AGENT_WORKER_URL."
  value       = module.runtime.rivus_agent_worker_url
}

output "rivus_staging_compute_worker_url" {
  description = "Internal ALB URL for the always-on staging compute worker (ADR-061); consumed server-side via COMPUTE_WORKER_URL."
  value       = module.runtime.rivus_compute_worker_url
}
