resource "google_filestore_instance" "worktrees" {
  count    = var.worktree_filestore_enabled ? 1 : 0
  name     = "rivus-worktrees"
  project  = var.project_id
  location = var.worktree_filestore_location
  tier     = var.worktree_filestore_tier

  file_shares {
    name        = "worktrees"
    capacity_gb = var.worktree_filestore_capacity_gb
  }

  networks {
    network = var.worktree_filestore_network
    modes   = ["MODE_IPV4"]
  }

  labels = {
    app         = "rivus"
    environment = "staging"
    purpose     = "agent-worktrees"
  }

  lifecycle {
    prevent_destroy = true
  }
}
