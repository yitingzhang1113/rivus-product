# AWS staging Workload Identity Federation for Google ADK/Vertex from ECS.
#
# The AWS credential configuration stored in Secrets Manager is not a Google
# private key. It lets Google Auth exchange the ECS task role's AWS identity for
# short-lived credentials on the agent-worker service account below.

resource "google_iam_workload_identity_pool" "aws_staging" {
  workload_identity_pool_id = var.aws_staging_wif_pool_id
  display_name              = "Rivus AWS staging"
  description               = "AWS staging workloads allowed to call Vertex through Rivus agent-worker."

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_iam_workload_identity_pool_provider" "aws_staging" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.aws_staging.workload_identity_pool_id
  workload_identity_pool_provider_id = var.aws_staging_wif_provider_id
  display_name                       = "AWS staging"
  description                        = "AWS account ${var.aws_staging_account_id} staging provider."

  aws {
    account_id = var.aws_staging_account_id
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_service_account_iam_member" "aws_staging_agent_worker_wif" {
  for_each = var.aws_staging_wif_role_names

  service_account_id = google_service_account.agent_worker.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.aws_staging.name}/attribute.aws_role/arn:aws:sts::${var.aws_staging_account_id}:assumed-role/${each.value}"
}
