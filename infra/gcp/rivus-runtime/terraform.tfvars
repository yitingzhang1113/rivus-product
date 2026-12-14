project_id             = "rivus-498910"
region                 = "us-central1"
rivus_image_uri        = "us-central1-docker.pkg.dev/rivus-498910/rivus/rivus-server:b0dcef47c-cloudrun"
agent_worker_image_uri = "us-central1-docker.pkg.dev/rivus-498910/rivus/rivus-agent-worker:d944a6c61"
rivus_ui_image_uri     = "us-central1-docker.pkg.dev/rivus-498910/rivus/rivus-ui:b0dcef47c"
release_id             = "main-b0dcef47c"
git_sha                = "b0dcef47c73707577b217f48e806079d971f6464"
google_client_id       = "325126638344-m0f7ltucsb26292rm3s3b13d4muh6gl2.apps.googleusercontent.com"
rivus_s3_bucket        = "rivus-297195401577-artifacts"

worktree_filestore_enabled = true

staging_rivus_image_uri         = "us-central1-docker.pkg.dev/rivus-498910/rivus/rivus-server:staging-99954eff7-cloudrun-v2"
staging_agent_worker_image_uri  = "us-central1-docker.pkg.dev/rivus-498910/rivus/rivus-agent-worker:staging-99954eff7"
staging_rivus_ui_image_uri      = "us-central1-docker.pkg.dev/rivus-498910/rivus/rivus-ui:staging-b747a21cb"
staging_release_id              = "staging-99954eff7"
staging_git_sha                 = "99954eff74748ac41a78d15109e9f6b7fe188339"
staging_agent_worker_release_id = "staging-99954eff7"

datadog_enabled           = true
datadog_site              = "us5.datadoghq.com"
datadog_env               = "prod"
datadog_llmobs_ml_app     = "rivus-agent-system"
datadog_agentless_enabled = true
datadog_api_key_secret_id = "datadog-api-key"

datadog_agent_sidecar_staging_enabled = true
datadog_agent_sidecar_prod_enabled    = false
datadog_staging_secret_refresh_nonce  = "2026-06-25T10:11:54Z"
