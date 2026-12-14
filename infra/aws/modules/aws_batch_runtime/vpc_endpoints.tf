# VPC endpoints — keep high-volume AWS API traffic off the NAT gateway.
#
# Cost context (account 297195401577, us-east-1, July 2026): NatGateway-Bytes
# is the #1 line item, ~350-450 GB/day since Jul 12 (a ~$600/mo run-rate at
# $0.045/GB) plus a separate ECR DataTransfer-Out charge. Fargate + Batch jobs
# in the private subnets reach every AWS service through the single NAT gateway
# because this VPC had no endpoints at all. Each flow moved onto an endpoint
# leaves the NAT: S3/DynamoDB gateway endpoints are free; interface endpoints
# cost ~$0.01/hr per AZ (~$7.30/mo/AZ) + $0.01/GB, well below the $0.045/GB NAT
# byte rate, so they net-save on any non-trivial flow.
#
# NOT moved onto endpoints (must keep the NAT alive): external market-data and
# venue APIs (Polymarket, Tiingo, Alpaca, Polygon), git clones for user
# worktrees, and pip installs. This is why the NAT gateway itself stays.

# --- Free gateway endpoints (S3, DynamoDB) --------------------------------
# Attached to the private route tables. S3 also carries ECR image *layers*
# (ECR stores layers in a regional S3 bucket), so this single free endpoint
# captures both the S3 bar-cache traffic and the bulk of every Batch cold-pull.

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${var.aws_region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = module.vpc.private_route_table_ids

  tags = merge(var.tags, { Name = "${local.resource_prefix}-s3" })
}

resource "aws_vpc_endpoint" "dynamodb" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${var.aws_region}.dynamodb"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = module.vpc.private_route_table_ids

  tags = merge(var.tags, { Name = "${local.resource_prefix}-dynamodb" })
}

# Interface endpoints (ecr.api, ecr.dkr, logs, bedrock-runtime) were
# considered and deliberately deferred: the free S3 gateway endpoint already
# carries ECR image *layers*, so the paid endpoints (~$7.30/mo per AZ each)
# only net-save if the residual NAT byte volume justifies them. Re-measure
# NatGateway-Bytes in Cost Explorer a few days after the gateway endpoints
# land before adding any.
