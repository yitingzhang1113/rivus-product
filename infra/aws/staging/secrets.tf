# Staging Batch job + Express MCP server secrets — auto-managed so Batch job
# definitions and the always-on Express server (ADR-056) can inject
# RIVUS_SERVER_SECRET and RIVUS_INTERNAL_SERVICE_TOKEN without any manual pre-step.
#
# Names live under `rivus/${var.environment}/*`, which the module's Batch
# execution and task IAM policies already grant secretsmanager:GetSecretValue on.

# special = false keeps the value base62 so it is safe as a bare env var / bearer
# token without shell-quoting; length 48 (~285 bits) is ample for signing.
resource "random_password" "rivus_server_secret" {
  length  = 48
  special = false
}

resource "random_password" "rivus_internal_service_token" {
  length  = 48
  special = false
}

# recovery_window_in_days = 0: staging secrets hard-delete on destroy so the
# names can be re-created immediately (no 30-day soft-delete collision).
resource "aws_secretsmanager_secret" "rivus_server_secret" {
  name                    = "rivus/${var.environment}/server-secret"
  description             = "Durable token-signing secret for the staging Rivus ECS Express server (RIVUS_SERVER_SECRET)."
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "rivus_server_secret" {
  secret_id     = aws_secretsmanager_secret.rivus_server_secret.id
  secret_string = random_password.rivus_server_secret.result
}

resource "aws_secretsmanager_secret" "rivus_internal_service_token" {
  name                    = "rivus/${var.environment}/internal-service-token"
  description             = "Service-to-service auth token for staging Rivus (RIVUS_INTERNAL_SERVICE_TOKEN)."
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "rivus_internal_service_token" {
  secret_id     = aws_secretsmanager_secret.rivus_internal_service_token.id
  secret_string = random_password.rivus_internal_service_token.result
}

resource "aws_secretsmanager_secret" "google_application_credentials" {
  name                    = "rivus/${var.environment}/google_application_credentials"
  description             = "External-account Google ADC config for AWS staging agent workers via Workload Identity Federation."
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "google_application_credentials" {
  secret_id = aws_secretsmanager_secret.google_application_credentials.id
  secret_string = jsonencode({
    type                              = "external_account"
    audience                          = "//iam.googleapis.com/projects/${var.google_wif_project_number}/locations/global/workloadIdentityPools/${var.google_wif_pool_id}/providers/${var.google_wif_provider_id}"
    subject_token_type                = "urn:ietf:params:aws:token-type:aws4_request"
    token_url                         = "https://sts.googleapis.com/v1/token"
    service_account_impersonation_url = "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${var.google_wif_service_account_email}:generateAccessToken"
    credential_source = {
      environment_id = "aws1"
      region_url     = "http://169.254.169.254/latest/meta-data/placement/availability-zone"
      url            = "http://169.254.169.254/latest/meta-data/iam/security-credentials"
      regional_cred_verification_url = (
        "https://sts.{region}.amazonaws.com?Action=GetCallerIdentity&Version=2011-06-15"
      )
      imdsv2_session_token_url = "http://169.254.169.254/latest/api/token"
    }
  })
}

locals {
  # Secrets Manager ARNs wired into the ECS Express services as `secret{}` refs.
  # Merged with any caller-provided service_secrets (var.service_secrets) so the
  # two required keys are always present.
  managed_service_secrets = {
    RIVUS_SERVER_SECRET          = aws_secretsmanager_secret.rivus_server_secret.arn
    RIVUS_INTERNAL_SERVICE_TOKEN = aws_secretsmanager_secret.rivus_internal_service_token.arn
  }
}
