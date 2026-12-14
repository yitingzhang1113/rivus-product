resource "aws_efs_file_system" "rivus" {
  encrypted        = true
  performance_mode = "generalPurpose"
  throughput_mode  = "bursting"

  lifecycle_policy {
    transition_to_ia = "AFTER_30_DAYS"
  }

  tags = merge(var.tags, { Name = "${local.cluster_name}-efs" })
}

# Automatic EFS backups — ADR-038 decision 5 backstop ("S3 versioning, DynamoDB
# PITR, EFS backups"). S3 versioning (s3.tf) and DynamoDB PITR (dynamodb.tf) were
# already enabled; EFS — the shared /data volume holding the bar cache, models,
# labels, and per-user artifacts — was the only backstop missing. aws_efs_backup_policy
# turns on AWS Backup's default EFS plan (daily backup to the default vault,
# incremental after the first snapshot). Cost scales with the changed-data delta,
# not full volume size, and is accepted because /data is the crown-jewel volume a
# sandbox escape (ADR-038 threat model) could still damage via the writable mount,
# and the recompute cost of the full bar cache dwarfs incremental backup storage.
# Not added to the staging module: staging /data is reproducible test data where
# backup storage is cost without recovery value.
resource "aws_efs_backup_policy" "rivus" {
  file_system_id = aws_efs_file_system.rivus.id

  backup_policy {
    status = "ENABLED"
  }
}

resource "aws_security_group" "efs" {
  name        = "${local.cluster_name}-efs"
  description = "Allow NFS from Batch Fargate jobs"
  vpc_id      = module.vpc.vpc_id

  # EKS node ingress removed (EKS commented out).
  # Batch ingress is added via aws_security_group_rule.efs_from_batch in batch.tf.

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  lifecycle {
    ignore_changes = [ingress]
  }
}

resource "aws_efs_mount_target" "rivus" {
  # The VPC module builds private_subnets in var.azs order; keep one mount target
  # per AZ and fail plan if that generated subnet list ever stops matching.
  for_each = { for idx, az in var.azs : az => module.vpc.private_subnets[idx] }

  file_system_id  = aws_efs_file_system.rivus.id
  subnet_id       = each.value
  security_groups = [aws_security_group.efs.id]
}

/*
 * EFS CSI driver IRSA — requires EKS OIDC provider; commented out with EKS.
 * Restore alongside eks.tf.

module "irsa_efs_csi" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks"
  version = "~> 5.0"

  role_name             = "${local.cluster_name}-efs-csi"
  attach_efs_csi_policy = true

  oidc_providers = {
    main = {
      provider_arn               = module.eks.oidc_provider_arn
      namespace_service_accounts = ["kube-system:efs-csi-controller-sa"]
    }
  }
}

*/

resource "aws_efs_access_point" "rivus_root" {
  file_system_id = aws_efs_file_system.rivus.id

  root_directory {
    path = "/rivus"
    creation_info {
      owner_gid   = 1000
      owner_uid   = 1000
      permissions = "755"
    }
  }

  posix_user {
    gid = 1000
    uid = 1000
  }

  tags = merge(var.tags, { Name = "${local.cluster_name}-efs-root" })
}
