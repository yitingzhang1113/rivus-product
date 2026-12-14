output "base_environment" {
  description = "Common ~24-entry non-secret environment list shared by every Rivus worker/server."
  value       = local.base_environment
}

output "rivus_internal_api_url" {
  description = "Derived Rivus server base URL for worker->server internal API calls."
  value       = local.rivus_internal_api_url
}
