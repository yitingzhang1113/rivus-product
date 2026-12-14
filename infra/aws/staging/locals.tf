locals {
  common_tags = merge(
    {
      Project     = var.name_prefix
      Environment = var.environment
      ManagedBy   = "terraform"
      Terraform   = "infra/aws/staging"
    },
    var.tags,
  )
}

# ADR-145: staging_topology_profile -> the 5-service enabled map (Decision 3
# table). express is true in every branch by construction — Decision 4 makes
# this unbypassable by also hardcoding the module's express_server_enabled
# input to a literal `true` in main.tf, independent of this map; that literal,
# not the check block below, is the actual guarantee. The map still carries
# `express` so the check block has something to assert against: Terraform
# `check` blocks only ever produce a Warning diagnostic (plan/apply still
# exit 0 on failure — verified against this repo's pinned Terraform), so this
# is defense-in-depth that surfaces a future map edit setting express = false
# in CI/operator output, not a build-blocking gate.
locals {
  staging_topology_service_map = {
    full = {
      express = true
      ui      = true
      trading = true
      agent   = true
      compute = true
    }
    scale_down = {
      express = true
      ui      = false
      trading = false
      agent   = false
      compute = false
    }
  }

  staging_topology_services = local.staging_topology_service_map[var.staging_topology_profile]
}

check "staging_express_server_always_enabled" {
  assert {
    condition     = local.staging_topology_services.express == true
    error_message = "ADR-145: express must be true in every staging_topology_profile branch — the Express MCP server is not a knob in any profile."
  }
}
