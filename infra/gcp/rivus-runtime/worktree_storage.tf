# The google_filestore_instance.worktrees resource is defined in filestore.tf
# (with lifecycle.prevent_destroy). This file owns the worktree-root local plus
# the privileged share-root chown bootstrap job.

locals {
  worktree_root_path = var.worktree_filestore_enabled ? var.worktree_mount_path : "/tmp/rivus-user-worktrees"
}

# ---------------------------------------------------------------------------
# Filestore share root bootstrap (chown to uid 1000)
# ---------------------------------------------------------------------------
#
# Filestore creates the `worktrees` export root as `root:root 0755`.  The agent
# worker Cloud Run services run as `USER rivus` (uid 1000, see
# Dockerfile.agent-worker) and mount the share at var.worktree_mount_path
# (RIVUS_WORKTREE_ROOT).  At runtime
# `rivus.user_workspace.provision_user_workspace()` does
# `mkdir(<root>/<uid>)`, which fails with `PermissionError [Errno 13]` because
# uid 1000 cannot write the root-owned share root.  This broke
# `start_autoresearch` on 2026-06-24.
#
# A terraform-managed one-shot Cloud Run job runs as root (the busybox image's
# default USER), mounts the same NFS share, and `chown 1000:1000` + `chmod 0775`
# the export root so uid 1000 can create per-user subdirectories.  This is the
# durable equivalent of the manual one-time root job that did not survive a
# Filestore recreate.
#
# Why a separate root job (not an init step in the agent worker): the worker
# container is non-root and cannot chown its own mount.  GCP Filestore does not
# root-squash, so a root NFS client CAN chown/chmod the export root.
#
# The job is count-gated on var.worktree_filestore_enabled — when the Filestore
# is disabled there is no share to provision (the workers fall back to the
# ephemeral /tmp worktree root via local.worktree_root_path).
#
# Execution is declarative via the google-beta provider's `run_execution_token`:
# the job runs (and Terraform waits for successful completion) whenever the token
# changes.  The token is keyed on the live Filestore IP plus an
# operator-bumpable nonce, so a Filestore recreate (which yields a new server IP)
# re-runs the bootstrap automatically on the next apply, and an operator can
# force a re-run via var.worktree_bootstrap_nonce.  chown/chmod is idempotent.

# Dedicated, unprivileged SA for the bootstrap job.  It carries NO IAM bindings:
# the job only needs to launch + reach the private Filestore IP over the VPC, and
# the chown is an NFS-level operation (root client, no GCP IAM).  Do NOT reuse
# the agent worker SA (it holds Vertex / Cloud SQL / Rivus secret access) — least
# privilege for a root one-shot is the whole point.
resource "google_service_account" "worktree_bootstrap" {
  count        = var.worktree_filestore_enabled ? 1 : 0
  account_id   = "rivus-worktree-bootstrap-sa"
  display_name = "Rivus worktree share bootstrap (chown) service account"
}

resource "google_cloud_run_v2_job" "worktree_bootstrap" {
  # google-beta: NFS volumes + run_execution_token on Cloud Run jobs are not in
  # the GA provider at this version (see versions.tf).
  provider = google-beta

  # Resource-level count gate. When disabled (count=0) Terraform skips this
  # resource body entirely, so the bare google_filestore_instance.worktrees[0]
  # / google_service_account.worktree_bootstrap[0] references below (and in the
  # run_execution_token) are never evaluated and cannot index out of range.
  # services.tf / staging.tf express the same gate via dynamic blocks; a
  # one-shot job has no per-attribute block to wrap, so it gates at the resource
  # level instead.
  count    = var.worktree_filestore_enabled ? 1 : 0
  name     = "rivus-worktree-bootstrap"
  location = var.region

  # Re-run the chown whenever the backing share changes (recreate -> new IP) or
  # an operator bumps the nonce.  `run_execution_token` makes the resource ready
  # only after the execution COMPLETES successfully, so a failed chown fails the
  # apply loudly instead of silently leaving the share unwritable.
  run_execution_token = "bootstrap-${substr(md5("${google_filestore_instance.worktrees[0].networks[0].ip_addresses[0]}|${var.worktree_mount_path}|${var.worktree_bootstrap_nonce}"), 0, 12)}"

  template {
    template {
      # Minimal dedicated SA (see above) — no IAM bindings.
      service_account = google_service_account.worktree_bootstrap[0].email
      # NFS mount negotiation on a cold Cloud Run job can take several seconds and
      # occasionally races a just-recreated Filestore VM; retry the chown a couple
      # of times before failing the apply.  The chown is idempotent.
      max_retries = 3
      timeout     = "120s"

      # The Filestore server is a private IP, so the job needs VPC egress to reach
      # it — same network and egress policy as the agent worker mounts.
      vpc_access {
        egress = "PRIVATE_RANGES_ONLY"
        network_interfaces {
          network = var.worktree_filestore_network
        }
      }

      volumes {
        name = "worktrees"
        nfs {
          server = google_filestore_instance.worktrees[0].networks[0].ip_addresses[0]
          path   = "/worktrees"
        }
      }

      containers {
        # busybox runs as root (uid 0) by default, which is required to chown a
        # root-owned NFS export root.  Pulled from Google's public GCR mirror so
        # no Artifact Registry / Docker Hub credentials are needed.  Pinned by
        # digest for reproducibility (the run_execution_token is not sensitive to
        # image digest, so a floating tag could otherwise drift silently).
        image   = "mirror.gcr.io/library/busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662"
        command = ["/bin/sh", "-c"]
        # chown to uid:gid 1000 (the `rivus` user) and make the root
        # group-writable so the agent worker can mkdir per-user subdirectories.
        # `ls -ld` prints the resulting ownership into the job logs for audit.
        args = [
          "set -eux; chown 1000:1000 '${var.worktree_mount_path}'; chmod 0775 '${var.worktree_mount_path}'; ls -ld '${var.worktree_mount_path}'"
        ]

        volume_mounts {
          name       = "worktrees"
          mount_path = var.worktree_mount_path
        }

        resources {
          limits = {
            cpu    = "1"
            memory = "512Mi"
          }
        }
      }
    }
  }

  depends_on = [
    google_filestore_instance.worktrees,
    google_service_account.worktree_bootstrap,
  ]
}

output "worktree_bootstrap_job_name" {
  description = "Name of the Cloud Run job that chowns the agent worker worktree Filestore share root to uid 1000 (empty when the Filestore is disabled)."
  value       = var.worktree_filestore_enabled ? google_cloud_run_v2_job.worktree_bootstrap[0].name : ""
}
