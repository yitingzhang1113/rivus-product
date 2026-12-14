resource "aws_s3_bucket" "rivus" {
  bucket = "${local.resource_prefix}-${local.account_id}-artifacts"

  tags = { Name = "${local.resource_prefix}-artifacts" }
}

resource "aws_s3_bucket_versioning" "rivus" {
  bucket = aws_s3_bucket.rivus.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "rivus" {
  bucket = aws_s3_bucket.rivus.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "rivus" {
  bucket = aws_s3_bucket.rivus.id

  rule {
    id     = "archive-old-sessions"
    status = "Enabled"
    filter { prefix = "sessions/" }
    transition {
      days          = 30
      storage_class = "STANDARD_IA"
    }
    expiration { days = 180 }
  }

  rule {
    id     = "expire-temp"
    status = "Enabled"
    filter { prefix = "temp/" }
    expiration { days = 7 }
  }
}

resource "aws_s3_bucket_public_access_block" "rivus" {
  bucket                  = aws_s3_bucket.rivus.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_dynamodb_table" "rivus_store" {
  name         = "${local.resource_prefix}-store"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  attribute {
    name = "gsi_job_pk"
    type = "S"
  }

  attribute {
    name = "gsi_job_sk"
    type = "S"
  }

  attribute {
    name = "gsi_scan_pk"
    type = "S"
  }

  attribute {
    name = "gsi_scan_sk"
    type = "S"
  }

  global_secondary_index {
    name            = "gsi_job_owner"
    hash_key        = "gsi_job_pk"
    range_key       = "gsi_job_sk"
    projection_type = "KEYS_ONLY"
  }

  global_secondary_index {
    name            = "gsi_job_scan"
    hash_key        = "gsi_scan_pk"
    range_key       = "gsi_scan_sk"
    projection_type = "ALL"
  }

  server_side_encryption {
    enabled = true
  }

  point_in_time_recovery {
    enabled = true
  }

  tags = { Name = "${local.resource_prefix}-store" }
}

resource "aws_dynamodb_table" "rivus_signals" {
  name         = "${local.resource_prefix}-signals"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "worldview_id"
  range_key    = "alpha_id"

  attribute {
    name = "worldview_id"
    type = "S"
  }

  attribute {
    name = "alpha_id"
    type = "S"
  }

  attribute {
    name = "pool_status"
    type = "S"
  }

  attribute {
    name = "peak_ic"
    type = "N"
  }

  global_secondary_index {
    name            = "gsi_pool_status"
    hash_key        = "pool_status"
    range_key       = "peak_ic"
    projection_type = "ALL"
  }

  server_side_encryption {
    enabled = true
  }

  point_in_time_recovery {
    enabled = true
  }

  tags = { Name = "${local.resource_prefix}-signals" }
}

resource "aws_efs_file_system" "rivus" {
  encrypted        = true
  performance_mode = "generalPurpose"
  throughput_mode  = "bursting"

  lifecycle_policy {
    transition_to_ia = "AFTER_30_DAYS"
  }

  tags = { Name = "${local.resource_prefix}-efs" }
}

resource "aws_security_group" "efs" {
  name        = "${local.resource_prefix}-efs"
  description = "Allow NFS from staging Batch Fargate jobs"
  vpc_id      = module.vpc.vpc_id

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  lifecycle {
    ignore_changes = [ingress]
  }

  tags = { Name = "${local.resource_prefix}-efs" }
}

resource "aws_efs_mount_target" "rivus" {
  for_each = { for idx, az in var.azs : az => module.vpc.private_subnets[idx] }

  file_system_id  = aws_efs_file_system.rivus.id
  subnet_id       = each.value
  security_groups = [aws_security_group.efs.id]
}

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

  tags = { Name = "${local.resource_prefix}-efs-root" }
}
