# VPC endpoints for the prod VPC — free gateway endpoints only.
#
# This VPC (rivus-vpc, 10.0.0.0/16) has its own single NAT gateway. It carries
# less traffic than the staging stack today, so only the zero-cost gateway
# endpoints (S3, DynamoDB) are added here — they are always net-positive and
# risk-free. S3 also carries ECR image layers, so this captures the bulk of any
# Batch cold-pull byte volume for free.
#
# Interface endpoints (ecr.api/ecr.dkr/logs/bedrock-runtime) are intentionally
# NOT added here: each bills ~$7.30/mo per AZ, and this stack's NAT byte volume
# does not yet justify the fixed cost. Mirror the module's vpc_endpoints.tf set
# if/when this VPC becomes the active high-traffic stack.

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${var.aws_region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = module.vpc.private_route_table_ids

  tags = { Name = "${local.cluster_name}-s3" }
}

resource "aws_vpc_endpoint" "dynamodb" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${var.aws_region}.dynamodb"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = module.vpc.private_route_table_ids

  tags = { Name = "${local.cluster_name}-dynamodb" }
}
