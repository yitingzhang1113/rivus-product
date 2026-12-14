output "egress_ip" {
  description = "Stable public IP broker traffic originates from. Safe to log and to share with a broker for allowlisting."
  value       = aws_eip.egress.public_ip
}

output "proxy_endpoint" {
  description = "host:port for RIVUS_EGRESS_PROXY_<GEO>_ENDPOINT. Carries no credentials — those are vended separately from Secrets Manager."
  value       = "${aws_eip.egress.public_ip}:${var.proxy_port}"
}

output "security_group_id" {
  description = "Proxy security group id."
  value       = aws_security_group.proxy.id
}

output "vpc_id" {
  description = "Egress VPC id."
  value       = aws_vpc.egress.id
}
