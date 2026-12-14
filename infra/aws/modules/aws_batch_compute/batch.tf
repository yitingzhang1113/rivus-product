resource "aws_security_group" "batch_jobs" {
  name = "${var.resource_name_prefix}-batch-jobs"
  # Description kept as "Fargate jobs" deliberately: an aws_security_group
  # description change forces replacement, which would also replace the EFS
  # ingress rule that sources this SG (efs_from_batch, in each caller) and
  # briefly break the /data mount. The SG is reused unchanged by the EC2
  # instances. The exact wording differs per caller, so it is passed in.
  description = var.batch_security_group_description
  vpc_id      = var.vpc_id

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = "${var.resource_name_prefix}-batch-jobs" } : {})
}

# EC2 instance role + profile for the Batch container instances. Required for an
# EC2 (SPOT) compute environment — the ECS agent on each instance uses this role
# to register with the cluster and pull tasks. Fargate needed no instance role;
# EC2 does. Managed policy AmazonEC2ContainerServiceforEC2Role grants exactly the
# ECS-agent permissions (register instance, poll tasks, push logs).
resource "aws_iam_role" "batch_instance" {
  name = "${var.resource_name_prefix}-batch-instance"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = merge(var.tags, var.name_tag_enabled ? { Name = "${var.resource_name_prefix}-batch-instance" } : {})
}

resource "aws_iam_role_policy_attachment" "batch_instance_ecs" {
  role       = aws_iam_role.batch_instance.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AmazonEC2ContainerServiceforEC2Role"
}

resource "aws_iam_instance_profile" "batch_instance" {
  name = "${var.resource_name_prefix}-batch-instance"
  role = aws_iam_role.batch_instance.name

  tags = merge(var.tags, var.name_tag_enabled ? { Name = "${var.resource_name_prefix}-batch-instance" } : {})
}

# EC2 Spot compute environment. Moved off FARGATE_SPOT because Fargate cannot
# grant CAP_SYS_ADMIN / namespace creation, which the ADR-031 §9 user-code
# sandbox needs for `unshare --net` (fail-closed net isolation in staging/prod).
# SPOT_PRICE_CAPACITY_OPTIMIZED lets Batch manage Spot without a spot-fleet role.
# min_vcpus = 0 keeps the environment scaled to zero when idle (no standing cost).
# The -compute-ec2 name + create_before_destroy lets terraform stand the EC2 CE
# up and re-point the job queue before tearing down the old (Fargate) CE, so the
# queue is never left without an attached compute environment — the proven
# staging cutover (PRs #288/#292) that prod adopts here.
resource "aws_batch_compute_environment" "compute" {
  name = "${var.resource_name_prefix}-compute-ec2"
  type = "MANAGED"

  compute_resources {
    type                = "SPOT"
    allocation_strategy = "SPOT_PRICE_CAPACITY_OPTIMIZED"
    min_vcpus           = 0
    max_vcpus           = var.batch_max_vcpus
    # General-purpose sizes that cover the 1-4 vCPU / 2-16 GiB job specs in
    # var.batch_job_specs. ECS reserves host memory for the agent and OS, so
    # every spec must be sized against REGISTERED capacity, not the spec sheet:
    # m5.large registers 7707 MiB of a nominal 8192, m5.2xlarge 31358 of 32768
    # (measured 2026-08-19). Two consequences, both load-bearing: the 16 GiB
    # jobs need m5.2xlarge because they do not fit a nominal 16 GiB host, and
    # the mid tier is 7168 rather than 8192 so it still fits m5.large/c5.xlarge
    # -- a spec that fits only one family is pinned to one Spot pool and goes to
    # zero capacity when that pool is reclaimed. Explicit family list (not
    # "optimal") keeps Spot capacity and pricing predictable.
    instance_type      = var.batch_instance_types
    instance_role      = aws_iam_instance_profile.batch_instance.arn
    subnets            = var.subnet_ids
    security_group_ids = [aws_security_group.batch_jobs.id]
  }

  lifecycle {
    create_before_destroy = true
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = "${var.resource_name_prefix}-compute-ec2" } : {})
}

resource "aws_batch_job_queue" "compute" {
  name     = var.job_queue_name
  state    = "ENABLED"
  priority = 1

  compute_environment_order {
    order               = 1
    compute_environment = aws_batch_compute_environment.compute.arn
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = var.job_queue_name } : {})
}

# On-demand (never Spot) compute environment for live-tier trading engines only.
# type = "EC2" with no `spot_iam_fleet_role`/allocation strategy override defaults
# Batch to plain on-demand EC2 — there is no SPOT/SPOT_PRICE_CAPACITY_OPTIMIZED
# setting here, unlike aws_batch_compute_environment.compute above, so an
# instance backing this CE can never be Spot-reclaimed. Reuses the same
# batch-instance IAM profile and batch-jobs security group as the Spot CE: both
# are pure EC2/ECS-agent plumbing, not job-specific, so duplicating them here
# would only add drift risk with no isolation benefit.
resource "aws_batch_compute_environment" "live" {
  count = var.live_queue_enabled ? 1 : 0
  name  = "${var.resource_name_prefix}-compute-live-ondemand"
  type  = "MANAGED"

  compute_resources {
    type                = "EC2"
    allocation_strategy = "BEST_FIT_PROGRESSIVE"
    # Non-zero min_vcpus (var.live_min_vcpus default 2, i.e. one m5.large) keeps
    # baseline on-demand capacity always warm: a live engine launch must not wait
    # on EC2 provisioning latency any more than it may wait behind another job in
    # the queue. This is a real, deliberate cost tradeoff — a small always-on EC2
    # instance, unlike the shared Spot CE's min_vcpus=0 (scale-to-zero, cheaper,
    # acceptable for research/backtest where a few minutes of cold-start is fine).
    min_vcpus = var.live_min_vcpus
    max_vcpus = var.live_max_vcpus
    # Deliberately small/single-family instance_type list (default ["m5.large"]):
    # live engines are 2 vCPU / 4 GiB each (var.batch_job_specs["engine"]), so this
    # CE never needs the larger sizes the research Spot CE carries.
    instance_type      = var.live_instance_types
    instance_role      = aws_iam_instance_profile.batch_instance.arn
    subnets            = var.subnet_ids
    security_group_ids = [aws_security_group.batch_jobs.id]
  }

  lifecycle {
    create_before_destroy = true
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = "${var.resource_name_prefix}-compute-live-ondemand" } : {})
}

# Dedicated queue for live-tier jobs ONLY — pointed at the on-demand CE above and
# nothing else, so a live engine's submission can never sit behind a
# research/backtest job queued on aws_batch_job_queue.compute. Priority is set
# higher than the shared queue's (1) as defense in depth: Batch consults
# priority when more than one queue feeds the same compute environment, which
# these two never do, but a higher number here still documents "this queue's
# jobs matter more" if that ever changes.
resource "aws_batch_job_queue" "live" {
  count    = var.live_queue_enabled ? 1 : 0
  name     = var.live_job_queue_name
  state    = "ENABLED"
  priority = 10

  compute_environment_order {
    order               = 1
    compute_environment = aws_batch_compute_environment.live[0].arn
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = var.live_job_queue_name } : {})
}

# Dedicated on-demand compute environment for paper-tier trading engines only.
#
# Moved SPOT -> EC2 (on-demand) 2026-08-19, superseding the original Spot
# rationale. Two reasons, in order of weight:
#
#   1. Quota contention. The research CE, ingest CE and staging CE all draw the
#      same regional "All Standard Spot Instance Requests" quota (L-34B43A08,
#      500 in us-east-1, and 500 is the maximum AWS will grant this account).
#      Batch has no arbitration ACROSS compute environments — job-queue priority
#      only orders queues that share one CE — so a paper engine's dedicated CE
#      bought head-of-line isolation from the research QUEUE while still losing
#      to research at the EC2 quota layer. On 2026-08-19 the account sat at
#      500/500 consumed by research and Spot launches were rejected outright
#      ("Max spot instance count exceeded"). On-demand draws a different quota
#      (L-1216C47A), so paper is now genuinely isolated rather than nominally.
#   2. Reclaim. Paper engines are long-running services. Spot reclaim was
#      survivable via the ADR-115 auto-restart backoff, but it was never free.
#
# min_vcpus = 0 (var.paper_min_vcpus) is retained and is still the deliberate
# asymmetry with the live CE's non-zero min_vcpus: paper tolerates cold-start
# latency, so unlike live there is no case for standing warm capacity. Paper
# therefore costs nothing while idle — this move is not the live tier's
# always-warm standing cost, only the on-demand rate while an engine runs.
#
# Deliberately still a SEPARATE CE from live rather than folding paper into
# aws_batch_compute_environment.live: live's warm buffer (live_min_vcpus) exists
# to guarantee a live engine never waits on provisioning, and a paper engine
# sharing that CE could occupy exactly that capacity.
#
# NOTE: this moves paper's binding constraint from a 500-vCPU quota to a 32-vCPU
# one. live_max_vcpus (16) + paper_max_vcpus (16) = 32 = the entire On-Demand
# Standard quota, with no headroom. Real usage is ~2 + ~2 today, so this is not
# currently binding, but raise L-1216C47A before raising either ceiling.
resource "aws_batch_compute_environment" "paper" {
  count = var.paper_queue_enabled ? 1 : 0
  name  = "${var.resource_name_prefix}-compute-paper-ondemand"
  type  = "MANAGED"

  compute_resources {
    type                = "EC2"
    allocation_strategy = "BEST_FIT_PROGRESSIVE"
    min_vcpus           = var.paper_min_vcpus
    max_vcpus           = var.paper_max_vcpus
    instance_type       = var.paper_instance_types
    instance_role       = aws_iam_instance_profile.batch_instance.arn
    subnets             = var.subnet_ids
    security_group_ids  = [aws_security_group.batch_jobs.id]
  }

  # The CE is replaced (compute_resources.type is immutable), so this is what
  # keeps aws_batch_job_queue.paper attached to a VALID CE throughout: the new
  # on-demand CE is created and the queue re-pointed before the old Spot CE is
  # torn down — the same cutover the shared CE used for Fargate -> EC2.
  lifecycle {
    create_before_destroy = true
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = "${var.resource_name_prefix}-compute-paper-ondemand" } : {})
}

# Dedicated queue for paper-tier jobs ONLY — pointed at the paper on-demand CE above
# and nothing else, so a paper engine's submission can never sit behind a
# research/backtest job queued on aws_batch_job_queue.compute. Priority sits
# between the shared queue (1) and the live queue (10) for the same
# defense-in-depth documentation purpose as the live queue's priority — these
# three queues never share a compute environment, so Batch priority does not
# actually arbitrate between them today.
resource "aws_batch_job_queue" "paper" {
  count    = var.paper_queue_enabled ? 1 : 0
  name     = var.paper_job_queue_name
  state    = "ENABLED"
  priority = 5

  compute_environment_order {
    order               = 1
    compute_environment = aws_batch_compute_environment.paper[0].arn
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = var.paper_job_queue_name } : {})
}

# Dedicated Spot compute environment for field-ingestion jobs only. The reason
# for a separate CE is NOT "we needed Spot" — aws_batch_compute_environment.compute
# above is already SPOT with min_vcpus = 0. It is head-of-line isolation: a
# field_ingestion job is network-bound and vendor-rate-limited, and on the shared
# queue it can sit indefinitely behind multi-hour autoresearch/backtest jobs. The
# second reason is sizing — var.ingest_instance_types is one small family matched
# to the 1 vCPU / 2048 MB var.batch_job_specs["field_ingestion"] spec, rather than
# the larger research family in var.batch_instance_types (ADR-151). Reuses the same
# batch-instance IAM profile and batch-jobs security group as every other CE here,
# for the reason already stated on the live CE above.
resource "aws_batch_compute_environment" "ingest" {
  count = var.ingest_queue_enabled ? 1 : 0
  name  = "${var.resource_name_prefix}-compute-ingest-spot"
  type  = "MANAGED"

  compute_resources {
    type                = "SPOT"
    allocation_strategy = "SPOT_PRICE_CAPACITY_OPTIMIZED"
    min_vcpus           = var.ingest_min_vcpus
    max_vcpus           = var.ingest_max_vcpus
    instance_type       = var.ingest_instance_types
    instance_role       = aws_iam_instance_profile.batch_instance.arn
    subnets             = var.subnet_ids
    security_group_ids  = [aws_security_group.batch_jobs.id]
  }

  lifecycle {
    create_before_destroy = true
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = "${var.resource_name_prefix}-compute-ingest-spot" } : {})
}

# Dedicated queue for ingest-tier jobs ONLY — pointed at the ingest Spot CE above
# and nothing else. Priority 1 (equal to the shared queue, below paper's 5 and
# live's 10) is deliberate: ingestion is not more urgent than research, and these
# queues never share a compute environment, so Batch priority does not arbitrate
# between them anyway. The isolation this tier buys comes entirely from the
# separate compute environment, not from priority.
resource "aws_batch_job_queue" "ingest" {
  count    = var.ingest_queue_enabled ? 1 : 0
  name     = var.ingest_job_queue_name
  state    = "ENABLED"
  priority = 1

  compute_environment_order {
    order               = 1
    compute_environment = aws_batch_compute_environment.ingest[0].arn
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = var.ingest_job_queue_name } : {})
}

resource "aws_batch_job_definition" "rivus" {
  for_each              = var.batch_job_specs
  name                  = "${var.resource_name_prefix}-${each.key}"
  type                  = "container"
  platform_capabilities = ["EC2"]

  container_properties = jsonencode(merge({
    image            = trimspace(var.rivus_image)
    executionRoleArn = var.job_execution_role_arn
    jobRoleArn       = var.job_role_arn
    # No runtimePlatform: AWS rejects it on EC2-platform job definitions
    # ("runtimePlatform is only applicable for Fargate", verified live on the
    # 2026-07-07 staging apply). Architecture is pinned by the x86_64 instance
    # types on the compute environment instead.
    # ADR-031 §9 user-code sandbox: the strategy child is launched under
    # `unshare --net`, which requires CAP_SYS_ADMIN to create the network
    # namespace. Fargate could not grant it; EC2 can. The AWS Batch API has NO
    # granular capabilities field (linuxParameters.capabilities is ECS-only —
    # Batch silently dropped it, verified live on job-def rev 256), so the only
    # Batch-supported grant is container-level `privileged`. Accepted because
    # the container runs trusted first-party parent code on a single-tenant
    # EC2 CE; the privilege exists solely so the sandbox can *create* the
    # (empty) net namespace — the untrusted child still runs with no network
    # and a scrubbed environment, preserving the fail-closed isolation design.
    privileged = true
    resourceRequirements = [
      { type = "VCPU", value = each.value.vcpu },
      { type = "MEMORY", value = each.value.memory },
    ]
    mountPoints = [{ containerPath = "/data", readOnly = false, sourceVolume = "shared-data" }]
    environment = [
      for item in var.runtime_environment : {
        name  = item.name
        value = item.value
      }
    ]
    volumes = [{
      name = "shared-data"
      efsVolumeConfiguration = {
        fileSystemId      = var.efs_file_system_id
        transitEncryption = "ENABLED"
        authorizationConfig = {
          accessPointId = var.efs_access_point_id
          iam           = "ENABLED"
        }
      }
    }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = var.log_group_name
        "awslogs-region"        = var.aws_region
        "awslogs-stream-prefix" = "${var.job_log_stream_prefix}${each.key}"
      }
    }
    command = ["echo", "override-me"]
    },
    # Secrets injection is optional: an empty list omits the block entirely
    # rather than emitting `secrets = []`, which AWS normalizes back to absent
    # and would otherwise show as a perpetual diff.
    length(concat(var.secrets_environment, lookup(var.per_job_secrets_environment, each.key, []))) > 0 ? {
      secrets = [
        for item in concat(var.secrets_environment, lookup(var.per_job_secrets_environment, each.key, [])) : {
          name      = item.name
          valueFrom = item.value_from
        }
      ]
    } : {},
  ))

  # The compute environment is EC2 Spot only (no on-demand fallback, see
  # aws_batch_compute_environment.compute above). Without a retry strategy, a
  # Spot reclaim ("Host EC2 ... terminated") kills the job outright and loses
  # all in-progress compute. Batch reports that exit with onStatusReason
  # "Host EC2*" — retry automatically on that reason only; every other exit
  # (real code/data bugs) falls through to the catch-all EXIT rule and fails
  # immediately rather than being silently retried. "Host EC2*" is this repo's
  # only production-verified EC2 Spot reclaim status reason (staging), so both
  # callers use it now that they share the EC2 Spot mechanism.
  #
  # attempts = 10 (was 3): a live/paper engine job (var.batch_job_specs["engine"])
  # that gets Spot-reclaimed repeatedly stopped permanently and silently after 3
  # retries — durable state kept reading "running" (fixed separately) while the
  # engine was actually dead. 10 gives an engine more headroom to ride out a bad
  # Spot capacity window instead of dying outright.
  #
  # NOTE: 10 is the AWS Batch API's hard ceiling for retry_strategy.attempts
  # ("expected retry_strategy.0.attempts to be in the range (1 - 10)" —
  # confirmed live via `terraform validate` against provider hashicorp/aws
  # 6.57.1). A value of 100 was requested but is not achievable through this
  # field; 10 is the maximum this mechanism can express. Riding out a longer
  # reclaim streak than 10 attempts would need a different mechanism entirely
  # (e.g. an external resubmission loop), which is out of scope for this
  # change.
  #
  # This job definition is for_each'd over every entry in var.batch_job_specs
  # (autoresearch/ml_train/backtest*/tune/backfill/engine/compute_ic/ml_labels),
  # so the retry_strategy block is shared with non-engine (backtest/research)
  # jobs too — there is no per-key override, and one wasn't added for this
  # change. That's safe here specifically because retries are scoped by
  # evaluate_on_exit to onStatusReason "Host EC2*" only: a genuinely broken
  # backtest/tune/ml job fails with a real (non-reclaim) exit reason and falls
  # straight through to the catch-all EXIT rule below on attempt 1 — it is
  # never retried at all, let alone repeatedly. Raising attempts only extends
  # how long a job (engine or not) can keep surviving Spot reclaims, which
  # just re-queues it until capacity is available; it does not change how
  # broken jobs are handled. A split job definition/queue is unnecessary.
  retry_strategy {
    attempts = 10

    evaluate_on_exit {
      action           = "RETRY"
      on_status_reason = "Host EC2*"
    }

    evaluate_on_exit {
      action    = "EXIT"
      on_reason = "*"
    }
  }

  tags = merge(var.tags, var.name_tag_enabled ? { Name = "${var.resource_name_prefix}-${each.key}" } : {})
}
