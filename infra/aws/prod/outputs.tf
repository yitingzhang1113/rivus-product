/*
 * EKS / EC2 / Karpenter outputs — commented out alongside those resources.

output "cluster_name" {
  value = module.eks.cluster_name
}

output "cluster_endpoint" {
  value     = module.eks.cluster_endpoint
  sensitive = true
}

output "rivus_server_role_arn" {
  value = module.irsa_rivus_server.iam_role_arn
}

output "rivus_agent_role_arn" {
  value = module.irsa_rivus_agent.iam_role_arn
}

output "karpenter_node_role_name" {
  value = local.karpenter_node_iam_role_name
}

output "configure_kubectl" {
  value       = "aws eks update-kubeconfig --region ${var.aws_region} --name ${module.eks.cluster_name}"
  description = "Run this after apply to configure kubectl."
}

output "server_public_ip" {
  value = aws_instance.rivus_server.public_ip
}

output "server_public_dns" {
  value = aws_instance.rivus_server.public_dns
}

*/

output "s3_bucket" {
  value = aws_s3_bucket.rivus.bucket
}

output "efs_id" {
  value = aws_efs_file_system.rivus.id
}

output "efs_root_access_point_id" {
  value = aws_efs_access_point.rivus_root.id
}

output "aws_region" {
  value = var.aws_region
}

output "rivus_service_user_arn" {
  value       = aws_iam_user.rivus_service.arn
  description = "ARN of the rivus-service IAM user. Create access keys manually via AWS console or CLI."
}

output "rivus_service_user_name" {
  value       = aws_iam_user.rivus_service.name
  description = "Name of the rivus-service IAM user."
}

output "batch_job_queue_name" {
  value = module.batch_compute.job_queue_name
}

output "batch_job_definition_arns" {
  value = module.batch_compute.job_definition_arns
}

/* ECS outputs — commented out alongside ecs.tf
output "ecs_cluster_name" {
  value       = var.ecs_enabled ? aws_ecs_cluster.rivus[0].name : null
  description = "ECS Fargate cluster name when ecs_enabled=true."
}

output "ecs_api_url" {
  value       = var.ecs_enabled ? "http://${aws_lb.rivus[0].dns_name}" : null
  description = "Public Rivus API URL behind the ECS Application Load Balancer."
}

output "ecs_service_names" {
  value = var.ecs_enabled ? merge(
    { api = aws_ecs_service.api[0].name },
    { for k, v in aws_ecs_service.worker : k => v.name }
  ) : {}
  description = "ECS service names for the Rivus API and worker services."
}

output "ecs_cloudmap_namespace" {
  value       = var.ecs_enabled ? aws_service_discovery_private_dns_namespace.rivus[0].name : null
  description = "Private Cloud Map namespace used for Rivus service-to-service URLs."
}
*/

output "ecs_express_agent_worker_service_arn" {
  value       = try(aws_ecs_express_gateway_service.agent_worker[0].service_arn, null)
  description = "ARN of the ECS Express Mode Rivus agent worker service when ecs_express_agent_worker_enabled=true."
}

output "ecs_express_agent_worker_url" {
  value       = try(aws_ecs_express_gateway_service.agent_worker[0].ingress_paths[0].endpoint, null)
  description = "Public HTTPS endpoint for the ECS Express Mode Rivus agent worker when available."
}

output "rivus_server_url" {
  value       = try(aws_ecs_express_gateway_service.rivus_server[0].ingress_paths[0].endpoint, null)
  description = "Public HTTPS endpoint for the ECS Express Mode Rivus server when express_server_enabled=true."
}

output "rivus_trading_worker_url" {
  value       = try(aws_ecs_express_gateway_service.trading_worker[0].ingress_paths[0].endpoint, null)
  description = "Public HTTPS endpoint for the ECS Express Mode Rivus trading worker when trading_worker_enabled=true."
}

output "rivus_compute_worker_url" {
  value       = try(aws_ecs_express_gateway_service.compute_worker[0].ingress_paths[0].endpoint, null)
  description = "Public HTTPS endpoint for the ECS Express Mode Rivus compute worker when compute_worker_enabled=true."
}

output "egress_jp_ip" {
  description = "Public IP that JP-geo broker order traffic originates from. Empty when egress_jp_enabled=false."
  value       = var.egress_jp_enabled ? module.egress_proxy_jp[0].egress_ip : ""
}

output "egress_jp_proxy_endpoint" {
  description = "host:port for RIVUS_EGRESS_PROXY_JP_ENDPOINT. Empty when egress_jp_enabled=false."
  value       = var.egress_jp_enabled ? module.egress_proxy_jp[0].proxy_endpoint : ""
}
