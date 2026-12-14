# Amazon Linux 2023 arm64 — matches the t4g (Graviton) default instance type.
data "aws_ssm_parameter" "al2023_arm64" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_iam_role" "proxy" {
  name = "${var.resource_name_prefix}-proxy"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy" "proxy" {
  name = "${var.resource_name_prefix}-proxy"
  role = aws_iam_role.proxy.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # Claim the stable egress address on boot, scoped to this module's own
        # EIP so a compromised proxy cannot steal an address from another
        # service in the account.
        #
        # Scoped by explicit resource ARN, NOT by an ec2:ResourceTag condition:
        # AssociateAddress authorizes against the elastic-ip AND the instance in
        # the same call, so a tag condition naming the EIP can never be
        # satisfied by the instance resource and denies the whole call.
        # Verified live — the first apply produced `implicitDeny` from
        # iam simulate-principal-policy and the instance booted on its
        # auto-assigned public IP instead of the EIP.
        #
        Effect   = "Allow"
        Action   = ["ec2:AssociateAddress"]
        Resource = ["arn:${data.aws_partition.current.partition}:ec2:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:elastic-ip/${aws_eip.egress.allocation_id}"]
      },
      {
        # The instance side of the same call, split into its own statement so a
        # tag condition CAN apply here. IAM authorizes each resource in the call
        # against the whole policy, not one statement — so splitting is what lets
        # the EIP be pinned by ARN while the instance is pinned by tag. Keeps a
        # compromised proxy from re-pointing the JP egress address at anything
        # else that later lands in this account and region.
        #
        # BOTH resource types below must actually carry the Name tag or this
        # condition is unsatisfiable and denies the whole call — the same class
        # of silent failure the elastic-ip comment above records. The instance
        # is tagged by the launch template AND by ASG propagation; the ENI is
        # tagged by the launch template's network-interface tag_specifications,
        # which exists solely to satisfy this condition (ASG tag propagation
        # covers instances and volumes only, NOT network interfaces).
        Effect = "Allow"
        Action = ["ec2:AssociateAddress"]
        Resource = [
          "arn:${data.aws_partition.current.partition}:ec2:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:instance/*",
          "arn:${data.aws_partition.current.partition}:ec2:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:network-interface/*",
        ]
        Condition = {
          StringEquals = { "aws:ResourceTag/Name" = "${var.resource_name_prefix}-proxy" }
        }
      },
      {
        # Self-marking unhealthy on a failed boot so the ASG replaces this
        # instance. set-instance-health takes no resource-level permissions.
        Effect   = "Allow"
        Action   = ["autoscaling:SetInstanceHealth"]
        Resource = "*"
      },
      {
        # The proxy's own basic-auth credentials, and nothing else. This role
        # deliberately has no access to the broker API secrets — the proxy
        # relays an encrypted tunnel and never needs them.
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [var.proxy_credentials_secret_arn]
      },
    ]
  })
}

# SSM Session Manager for debugging, so the instance needs no SSH key and the
# security group needs no port 22 ingress.
resource "aws_iam_role_policy_attachment" "proxy_ssm" {
  role       = aws_iam_role.proxy.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "proxy" {
  name = "${var.resource_name_prefix}-proxy"
  role = aws_iam_role.proxy.name

  tags = var.tags
}

resource "aws_launch_template" "proxy" {
  name_prefix   = "${var.resource_name_prefix}-"
  image_id      = data.aws_ssm_parameter.al2023_arm64.value
  instance_type = var.instance_type

  iam_instance_profile {
    arn = aws_iam_instance_profile.proxy.arn
  }

  vpc_security_group_ids = [aws_security_group.proxy.id]

  metadata_options {
    http_tokens                 = "required"
    http_endpoint               = "enabled"
    http_put_response_hop_limit = 1
  }

  user_data = base64encode(templatefile("${path.module}/user_data.sh.tftpl", {
    aws_region                      = data.aws_region.current.region
    eip_allocation_id               = aws_eip.egress.allocation_id
    proxy_credentials_secret_arn    = var.proxy_credentials_secret_arn
    proxy_credentials_secret_region = var.proxy_credentials_secret_region
    proxy_port                      = var.proxy_port
    allowed_destination_hosts       = join(" ", var.allowed_destination_hosts)
    allowed_destination_ports       = join(" ", var.allowed_destination_ports)
  }))

  tag_specifications {
    resource_type = "instance"
    tags          = merge(var.tags, { Name = "${var.resource_name_prefix}-proxy" })
  }

  # ec2:AssociateAddress authorizes against the network-interface as well as the
  # instance, and aws_iam_role_policy.proxy gates both on aws:ResourceTag/Name.
  # NOTHING else tags the primary ENI — ASG propagate_at_launch reaches instances
  # and volumes only — so without this block that condition is unsatisfiable and
  # the associate call is denied. With the ERR trap in user-data that denial is
  # not a degraded boot but a permanent replacement loop: deny -> mark unhealthy
  # -> ASG replaces -> deny again.
  tag_specifications {
    resource_type = "network-interface"
    tags          = merge(var.tags, { Name = "${var.resource_name_prefix}-proxy" })
  }

  lifecycle {
    create_before_destroy = true
  }
}

# Exactly one instance. This is a known single point of failure on the order
# path: if it is down, geo-tagged strategies cannot submit orders and will fail
# loudly rather than silently egress from the wrong country. The ASG replaces a
# failed instance (across two AZs) and the replacement reclaims the EIP on boot.
# Revisit with a second instance and client-side failover if this proves flaky.
resource "aws_autoscaling_group" "proxy" {
  name                = "${var.resource_name_prefix}-proxy"
  min_size            = 1
  max_size            = 1
  desired_capacity    = 1
  vpc_zone_identifier = [for s in aws_subnet.public : s.id]
  health_check_type   = "EC2"

  launch_template {
    id      = aws_launch_template.proxy.id
    version = "$Latest"
  }

  instance_refresh {
    strategy = "Rolling"
    preferences {
      # min_healthy_percentage = 0 is required at max_size = 1: with only one
      # instance permitted, a refresh must terminate before it can launch.
      min_healthy_percentage = 0
    }
  }

  tag {
    key                 = "Name"
    value               = "${var.resource_name_prefix}-proxy"
    propagate_at_launch = true
  }

  dynamic "tag" {
    for_each = var.tags
    content {
      key                 = tag.key
      value               = tag.value
      propagate_at_launch = true
    }
  }
}
