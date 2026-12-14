# Azure Batch — the Azure analog of infra/aws/prod/batch.tf's
# module.batch_compute call: an account + 4 VM pools mirroring the AWS
# root's 4 compute-environment tiers (compute/live/paper/ingest), sized from
# the SAME 12 job-type spec map. Azure Batch pools support privileged
# containers, the direct analog of AWS Batch's EC2 (not Fargate) compute
# environments needed for `unshare --net` strategy-code sandboxing
# (ADR-031 §9) — this is why AWS moved off Fargate onto EC2 Spot, and why
# this root's pools are VM-backed rather than the (privileged-incompatible)
# Container Apps Jobs.
#
# Job DISPATCH (rivus/worker/batch_registry.py's Azure equivalent) is
# explicit follow-up work, not part of this build — see ADR-175 and the
# BatchRegistryProtocol seam extracted there. Unlike AWS Batch, Azure Batch
# has no persistent "job definition" resource Terraform manages ahead of
# submission; jobs/tasks are created at submission time against a pool. This
# file therefore documents the 12 job types' sizing intent as a locals map
# (the same authority infra/aws/prod/batch.tf's local.batch_job_specs is for
# AWS) for the future Azure dispatch client to read, rather than
# provisioning 12 live per-type resources that Azure's model has no
# persistent equivalent for.
locals {
  # vcpu/memory_mb mirror infra/aws/prod/batch.tf's local.batch_job_specs
  # exactly — same 12 job types, same relative sizing.
  batch_job_specs = {
    autoresearch       = { vcpu = 4, memory_mb = 7168 }
    ml_train           = { vcpu = 4, memory_mb = 16384 }
    backtest           = { vcpu = 2, memory_mb = 4096 }
    backtest_medium    = { vcpu = 2, memory_mb = 7168 }
    backtest_highmem   = { vcpu = 4, memory_mb = 15360 }
    tune               = { vcpu = 2, memory_mb = 4096 }
    backfill           = { vcpu = 1, memory_mb = 2048 }
    field_ingestion    = { vcpu = 1, memory_mb = 2048 }
    vendor_tick_ingest = { vcpu = 1, memory_mb = 2048 }
    engine             = { vcpu = 2, memory_mb = 4096 }
    compute_ic         = { vcpu = 2, memory_mb = 4096 }
    ml_labels          = { vcpu = 2, memory_mb = 7168 }
  }

  batch_pool_tiers = {
    compute = { max_nodes = var.batch_pool_max_nodes["compute"], min_nodes = 0 }
    # live is always-warm (never scale-to-zero), mirroring AWS's
    # live_min_vcpus=2 on-demand-only tier — a live engine must never wait on
    # node provisioning or be Spot-reclaimed.
    live   = { max_nodes = var.batch_pool_max_nodes["live"], min_nodes = 1 }
    paper  = { max_nodes = var.batch_pool_max_nodes["paper"], min_nodes = 0 }
    ingest = { max_nodes = var.batch_pool_max_nodes["ingest"], min_nodes = 0 }
  }
}

resource "azurerm_batch_account" "rivus" {
  name                                = "${replace(var.cluster_name, "-", "")}batch"
  resource_group_name                 = azurerm_resource_group.rivus.name
  location                            = azurerm_resource_group.rivus.location
  pool_allocation_mode                = "BatchService"
  storage_account_id                  = azurerm_storage_account.rivus.id
  storage_account_authentication_mode = "StorageKeys"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.batch_pool.id]
  }

  tags = var.tags
}

resource "azurerm_batch_pool" "tier" {
  for_each = local.batch_pool_tiers

  name                = "${var.cluster_name}-${each.key}-pool"
  resource_group_name = azurerm_resource_group.rivus.name
  account_name        = azurerm_batch_account.rivus.name
  display_name        = "Rivus ${each.key} tier"
  vm_size             = var.batch_pool_vm_size
  node_agent_sku_id   = "batch.node.ubuntu 22.04"

  storage_image_reference {
    publisher = "canonical"
    offer     = "0001-com-ubuntu-server-jammy"
    sku       = "22_04-lts"
    version   = "latest"
  }

  # privileged containers, the ADR-031 §9 requirement AWS's EC2-not-Fargate
  # choice exists for. Azure Batch VM pools support this natively via the
  # container configuration's run options; the actual task-level
  # `--privileged` flag is set at job/task submission time (the future
  # Azure dispatch client), not here.
  container_configuration {
    type = "DockerCompatible"
  }

  network_configuration {
    subnet_id = azurerm_subnet.batch.id
  }

  auto_scale {
    evaluation_interval = "PT5M"
    formula             = <<-EOT
      minNodes = ${each.value.min_nodes};
      maxNodes = ${each.value.max_nodes};
      pendingTaskSamplePercent = $PendingTasks.GetSamplePercent(TimeInterval_Minute * 5);
      pendingTaskCount = pendingTaskSamplePercent < 70 ? 0 : avg($PendingTasks.GetSample(TimeInterval_Minute * 5));
      $TargetDedicatedNodes = min(maxNodes, max(minNodes, pendingTaskCount));
      $NodeDeallocationOption = taskcompletion;
    EOT
  }
}
