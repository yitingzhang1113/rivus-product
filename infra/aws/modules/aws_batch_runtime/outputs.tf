output "aws_region" {
  value = var.aws_region
}

output "release_id" {
  description = "Non-sensitive release identifier injected into this environment's Batch job definitions; used post-deploy to verify the running server/UI serve the release that was just applied."
  value       = var.release_id
}

output "git_sha" {
  description = "Git SHA injected into this environment's Batch job definitions; used post-deploy to verify the running server/UI serve the commit that was just applied."
  value       = var.git_sha
}

output "resource_prefix" {
  value = local.resource_prefix
}

output "s3_bucket" {
  value = aws_s3_bucket.rivus.bucket
}

output "dynamodb_store_table" {
  value = aws_dynamodb_table.rivus_store.name
}

output "dynamodb_signals_table" {
  value = aws_dynamodb_table.rivus_signals.name
}

output "efs_id" {
  value = aws_efs_file_system.rivus.id
}

output "efs_root_access_point_id" {
  value = aws_efs_access_point.rivus_root.id
}

output "batch_job_queue_name" {
  value = module.batch_compute.job_queue_name
}

output "batch_job_definition_arns" {
  value = module.batch_compute.job_definition_arns
}

output "local_backtest_executor_role_arn" {
  description = "Optional staging-only role for local compute against real staging data; null until an exact trusted-principal allow-list is configured."
  value       = try(aws_iam_role.local_backtest_executor[0].arn, null)
}

output "dynamo_scoped_role_arn" {
  description = "Per-user DynamoDB role that the local executor assumes with a user session tag."
  value       = aws_iam_role.batch_job_scoped_dynamodb.arn
}

output "rivus_runtime_environment" {
  description = "Non-secret environment values that Terraform wires into Batch job definitions."
  value       = { for item in local.rivus_runtime_environment : item.name => item.value }
}

output "rivus_server_url" {
  description = "Public ECS Express endpoint for the Rivus server when express_server_enabled=true."
  value = (
    var.express_server_enabled
    ? aws_ecs_express_gateway_service.rivus_server[0].ingress_paths[0].endpoint
    : null
  )
}

output "rivus_ui_url" {
  description = "Public ECS Express endpoint for the Rivus UI when ui_server_enabled=true."
  value = (
    var.ui_server_enabled
    ? aws_ecs_express_gateway_service.rivus_ui[0].ingress_paths[0].endpoint
    : null
  )
}

output "rivus_trading_worker_url" {
  description = "Internal ALB endpoint for the staging trading worker when trading_worker_enabled=true."
  value = (
    var.trading_worker_enabled
    ? "http://${aws_lb.trading_worker[0].dns_name}"
    : null
  )
}

output "rivus_agent_worker_url" {
  description = "ECS Express gateway endpoint for the staging agent worker when agent_worker_enabled=true."
  value = (
    var.agent_worker_enabled
    ? aws_ecs_express_gateway_service.rivus_agent_worker[0].ingress_paths[0].endpoint
    : null
  )
}

output "rivus_compute_worker_url" {
  description = "Internal ALB endpoint for the staging compute worker when compute_worker_enabled=true."
  value = (
    var.compute_worker_enabled
    ? "http://${aws_lb.compute_worker[0].dns_name}"
    : null
  )
}
