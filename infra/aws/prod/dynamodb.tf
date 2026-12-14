resource "aws_dynamodb_table" "rivus_store" {
  name         = "rivus-store"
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

  # GSI-A attributes (ADR-022): owner lookup by job_id
  attribute {
    name = "gsi_job_pk"
    type = "S"
  }

  attribute {
    name = "gsi_job_sk"
    type = "S"
  }

  # GSI-B attributes (ADR-022): tenant-scoped scan at startup/reaper
  attribute {
    name = "gsi_scan_pk"
    type = "S"
  }

  attribute {
    name = "gsi_scan_sk"
    type = "S"
  }

  # GSI-A: owner lookup (KEYS_ONLY — enough to retrieve user_id from job_id)
  # gsi_job_pk = "job:{job_id}", gsi_job_sk = "{namespace}"
  global_secondary_index {
    name            = "gsi_job_owner"
    hash_key        = "gsi_job_pk"
    range_key       = "gsi_job_sk"
    projection_type = "KEYS_ONLY"
  }

  # GSI-B: tenant-scoped scan at startup/reaper (ALL projection so restore can read full meta)
  # gsi_scan_pk = "{namespace}", gsi_scan_sk = "{status}#{started_at}#{job_id}"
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

  tags = merge(var.tags, { Name = "rivus-store" })
}

resource "aws_dynamodb_table" "rivus_signals" {
  name         = "rivus-signals"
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

  tags = merge(var.tags, { Name = "rivus-signals" })
}
