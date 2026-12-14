resource "aws_s3_bucket" "rivus" {
  # Bucket names must be globally unique. Use account-ID suffix.
  bucket = "${local.cluster_name}-${local.account_id}-artifacts"

  tags = merge(var.tags, { Name = "${local.cluster_name}-artifacts" })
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
      days          = 90
      storage_class = "STANDARD_IA"
    }
    expiration { days = 365 }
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

resource "aws_s3_bucket_cors_configuration" "rivus" {
  bucket = aws_s3_bucket.rivus.id

  cors_rule {
    allowed_headers = ["*"]
    allowed_methods = ["GET", "PUT", "POST"]
    allowed_origins = ["https://*"]
    max_age_seconds = 3000
  }
}
