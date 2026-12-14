# Minimal public-subnet VPC for a single egress proxy instance.
#
# No NAT gateway and no private subnets: the one instance here IS the egress
# point, so it sits in a public subnet with a public IP and routes via the IGW.
# Adding a NAT gateway would cost ~$45/mo to route the proxy's own traffic
# through a second hop to reach the same internet it is already attached to.

resource "aws_vpc" "egress" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = merge(var.tags, { Name = "${var.resource_name_prefix}-vpc" })
}

resource "aws_internet_gateway" "egress" {
  vpc_id = aws_vpc.egress.id

  tags = merge(var.tags, { Name = "${var.resource_name_prefix}-igw" })
}

resource "aws_subnet" "public" {
  for_each = { for idx, az in var.azs : az => idx }

  vpc_id            = aws_vpc.egress.id
  availability_zone = each.key
  cidr_block        = cidrsubnet(var.vpc_cidr, 8, each.value)

  # The proxy instance needs a routable address to egress via the IGW. The
  # security group below is ingress-deny-by-default except the single
  # allowed_source_cidrs entry, so a public IP is not an exposure here.
  map_public_ip_on_launch = true

  tags = merge(var.tags, { Name = "${var.resource_name_prefix}-public-${each.key}" })
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.egress.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.egress.id
  }

  tags = merge(var.tags, { Name = "${var.resource_name_prefix}-public" })
}

resource "aws_route_table_association" "public" {
  for_each = aws_subnet.public

  subnet_id      = each.value.id
  route_table_id = aws_route_table.public.id
}

# Stable egress address. The instance associates this EIP on boot, so the proxy
# endpoint is a constant the application can be configured with, rather than a
# discovery problem that changes on every ASG replacement.
resource "aws_eip" "egress" {
  domain = "vpc"

  tags = merge(var.tags, { Name = "${var.resource_name_prefix}-eip" })
}

resource "aws_security_group" "proxy" {
  name        = "${var.resource_name_prefix}-proxy"
  description = "Forward proxy for broker order egress"
  vpc_id      = aws_vpc.egress.id

  tags = merge(var.tags, { Name = "${var.resource_name_prefix}-proxy" })
}

# Ingress is the primary control: only the primary region's NAT egress IP may
# reach the proxy port. Declared as a standalone rule (not inline) so the count
# of permitted sources is assertable in tests and any widening shows up as a
# discrete resource in the plan rather than an edit buried in a SG block.
resource "aws_vpc_security_group_ingress_rule" "proxy_from_allowed" {
  for_each = toset(var.allowed_source_cidrs)

  security_group_id = aws_security_group.proxy.id
  cidr_ipv4         = each.value
  from_port         = var.proxy_port
  to_port           = var.proxy_port
  ip_protocol       = "tcp"
  description       = "Proxy port from permitted source"
}

resource "aws_vpc_security_group_egress_rule" "proxy_all" {
  security_group_id = aws_security_group.proxy.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
  description       = "Broker destinations (restricted to an allowlist in the proxy config)"
}
