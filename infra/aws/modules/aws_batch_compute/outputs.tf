output "batch_security_group_id" {
  description = "Security group attached to the Batch compute environment; each caller sources it in its own EFS ingress rule."
  value       = aws_security_group.batch_jobs.id
}

output "compute_environment_arn" {
  description = "ARN of the EC2 Spot Batch compute environment."
  value       = aws_batch_compute_environment.compute.arn
}

output "job_queue_name" {
  description = "Name of the Batch job queue."
  value       = aws_batch_job_queue.compute.name
}

output "job_queue_arn" {
  description = "ARN of the Batch job queue (consumed by caller IAM policies for batch:SubmitJob)."
  value       = aws_batch_job_queue.compute.arn
}

output "job_definition_arns" {
  description = "Map of job-spec key to job definition ARN."
  value       = { for k, v in aws_batch_job_definition.rivus : k => v.arn }
}

output "live_compute_environment_arn" {
  description = "ARN of the live-tier on-demand Batch compute environment, or null when live_queue_enabled is false."
  value       = try(aws_batch_compute_environment.live[0].arn, null)
}

output "live_job_queue_name" {
  description = "Name of the live-tier Batch job queue, or null when live_queue_enabled is false."
  value       = try(aws_batch_job_queue.live[0].name, null)
}

output "live_job_queue_arn" {
  description = "ARN of the live-tier Batch job queue (consumed by caller IAM policies for batch:SubmitJob), or null when live_queue_enabled is false."
  value       = try(aws_batch_job_queue.live[0].arn, null)
}

output "paper_compute_environment_arn" {
  description = "ARN of the paper-tier Spot Batch compute environment, or null when paper_queue_enabled is false."
  value       = try(aws_batch_compute_environment.paper[0].arn, null)
}

output "paper_job_queue_name" {
  description = "Name of the paper-tier Batch job queue, or null when paper_queue_enabled is false."
  value       = try(aws_batch_job_queue.paper[0].name, null)
}

output "paper_job_queue_arn" {
  description = "ARN of the paper-tier Batch job queue (consumed by caller IAM policies for batch:SubmitJob), or null when paper_queue_enabled is false."
  value       = try(aws_batch_job_queue.paper[0].arn, null)
}

output "ingest_compute_environment_arn" {
  description = "ARN of the ingest-tier Spot Batch compute environment, or null when ingest_queue_enabled is false."
  value       = try(aws_batch_compute_environment.ingest[0].arn, null)
}

output "ingest_job_queue_name" {
  description = "Name of the ingest-tier Batch job queue, or null when ingest_queue_enabled is false."
  value       = try(aws_batch_job_queue.ingest[0].name, null)
}

output "ingest_job_queue_arn" {
  description = "ARN of the ingest-tier Batch job queue (consumed by caller IAM policies for batch:SubmitJob), or null when ingest_queue_enabled is false."
  value       = try(aws_batch_job_queue.ingest[0].arn, null)
}
