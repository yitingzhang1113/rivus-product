# Japan broker egress (ap-northeast-1).
#
# Some brokers geoblock US source IPs. Rather than move compute to Tokyo — which
# would put a ~150ms Pacific round trip on every DynamoDB/S3 read in a per-bar
# trading loop — only the exchange adapter's HTTP session is routed through a
# forward proxy in Japan. Compute, state, and market data all stay in
# var.aws_region on their existing (free, in-region) path.
#
# Rejected alternatives:
#   - Inter-region VPC peering to a Tokyo egress VPC: not possible. AWS does not
#     support edge-to-edge routing — a peered VPC cannot use the other VPC's
#     internet gateway or NAT device to reach external networks.
#   - Transit Gateway centralized egress: works, but ~$150-200/mo standing
#     versus ~$10 here, and reroutes all egress rather than just broker calls.
#
# Gated off by default (count = 0) so an apply of this root is a no-op until
# egress_jp_enabled is deliberately set.

# Deliberately in var.aws_region (the DEFAULT provider), not ap-northeast-1:
# rivus.secrets_loader resolves every rivus/{env}/* secret from the job's own
# region, so a Tokyo-resident secret would be invisible to the Batch jobs that
# need the endpoint and credentials. The proxy instance reads it cross-region
# instead — one fetch at boot, versus one per job launch.
#
# Terraform creates the secret but never its VALUE: the credential is written
# out-of-band so it never appears in state, a plan, or a PR diff. The proxy
# fails to boot until it is populated, which is the intended fail-loud.
resource "aws_secretsmanager_secret" "egress_proxy_jp" {
  count = var.egress_jp_enabled ? 1 : 0

  name        = "rivus/prod/egress_proxy_jp"
  description = "endpoint + basic-auth credentials for the JP broker egress proxy"

  tags = var.tags
}

module "egress_proxy_jp" {
  count  = var.egress_jp_enabled ? 1 : 0
  source = "../modules/egress_proxy"

  providers = {
    aws = aws.egress_jp
  }

  resource_name_prefix = "${local.cluster_name}-egress-jp"
  azs                  = var.egress_jp_azs

  # The single source permitted to reach the proxy: the primary region's NAT
  # gateway, which is the one address every prod Batch job egresses from.
  #
  # Sourced from the live NAT gateway rather than hardcoded, so releasing and
  # reallocating that EIP cannot silently leave this rule pointing at an address
  # that now belongs to a different AWS customer. Proxy basic-auth is the second
  # layer guarding exactly that case.
  # Full splat, not [0]: prod runs single_nat_gateway today, but the moment that
  # flips to one NAT per AZ the [0] index silently denies every job egressing
  # through the other AZs' gateways.
  allowed_source_cidrs = [for ip in module.vpc.nat_public_ips : "${ip}/32"]

  allowed_destination_hosts       = var.egress_jp_broker_hosts
  allowed_destination_ports       = var.egress_jp_broker_ports
  proxy_credentials_secret_arn    = aws_secretsmanager_secret.egress_proxy_jp[0].arn
  proxy_credentials_secret_region = var.aws_region

  tags = var.tags
}
