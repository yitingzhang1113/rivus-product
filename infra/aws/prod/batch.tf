# ECS container-agent role: ECR pull + CloudWatch Logs infrastructure only.
resource "aws_iam_role" "batch_job_execution" {
  name = "${local.cluster_name}-batch-job-execution"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy_attachment" "batch_job_execution_ecs" {
  role       = aws_iam_role.batch_job_execution.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Application role: S3, DynamoDB, SecretsManager, EFS, and CloudWatch Logs.
# Separate from executionRoleArn so the ECS agent and the container process
# have distinct trust boundaries.
resource "aws_iam_role" "batch_job" {
  name = "${local.cluster_name}-batch-job"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy" "batch_job_permissions" {
  name = "rivus-batch-job-permissions"
  role = aws_iam_role.batch_job.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        # S3 read/write/list, bucket-wide. These credentials belong to the trusted
        # PARENT worker process — the network-isolated strategy child runs with a
        # scrubbed env and no bucket/creds (it writes to a filesystem-local
        # LocalStorageBackend and the parent uploads via persist_strategy_manifest),
        # so nothing here is exposed to untrusted code. GetObject/PutObject/ListBucket
        # stay bucket-wide because the parent legitimately reads and writes across
        # every data-class prefix: bar-cache backfill ("bar/"), prediction-catalog
        # prewarm ("prediction_markets/"), tick archive ("tick_archive/"), alpha
        # signal/timeseries catalogs ("signals/", "diagnostics/"), per-user result
        # manifests ("backtest_results/"), and DynamoDB >300 KiB overflow ("db/").
        # Scoping PUT per-prefix would enumerate every store and regress the moment a
        # new store prefix is added; PUT is not the destructive action DeleteObject
        # is, so the ADR-038 blast-radius reduction is applied to DeleteObject below.
        # Action set is scoped to what the code actually calls: single-PUT put_object,
        # get_object, head_object (covered by GetObject), list_objects_v2 (covered by
        # ListBucket). No multipart / managed-transfer path exists and
        # GetBucketLocation is never called, so those unused actions were dropped.
        # Mirror of the module change. See docs/infra/sandbox-batch-isolation-followup.md.
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:ListBucket",
        ]
        Resource = [
          aws_s3_bucket.rivus.arn,
          "${aws_s3_bucket.rivus.arn}/*",
        ]
      },
      {
        # DeleteObject (ADR-038 decision 5: "no blanket DeleteObject on shared/market
        # prefixes"). Least-privilege: granted ONLY on the three prefixes with a real
        # s3:DeleteObject caller reachable under this role. Verified by grepping every
        # `delete_object` / storage-backend `.delete(` call site repo-wide — these three
        # are the complete set; every other store either never deletes or is DynamoDB-
        # backed (DynamoDBBackend.delete calls delete_item only and never removes its S3
        # overflow blob, so "db/" / "sessions/" need no S3 grant; "temp/" has no app-code
        # caller — only the server-side S3 lifecycle rule expires it; report_writer never
        # deletes "backtest_results/").
        #   - "bar/*"      corrupt/empty bar-cache self-healing: on an unreadable cached
        #                  bar file the trusted parent removes it before refetching
        #                  (flow_framework/v3/data/historical_data_fetcher.py:375, prefix
        #                  "bar" at :153). NOTE: that call's `except OSError` does NOT
        #                  catch a botocore ClientError, so an AccessDenied here would
        #                  raise mid-fetch rather than degrade — must stay granted.
        #   - "signals/*"  alpha-signal overwrite/re-run: overwrite_existing=True deletes
        #                  the prior .parquet + meta sidecar before rewrite
        #                  (flow_framework/v3/cli/alpha_eval_cli.py:314; prefix
        #                  signal_store._SIGNALS_PREFIX="signals").
        #   - "labels/*"   label-cache invalidation deletes stale parquet+meta on a
        #                  config-hash mismatch (flow_framework/v3/ml/label_store.py
        #                  _invalidate:102-103; PREFIX="labels").
        #   - "polymarket-intraday-backfill/*"  ADR-166 §7's generalized
        #                  companion-delete write ordering (added after this
        #                  policy's original ADR-038 audit, so it was missed):
        #                  PolymarketIntradayBackfillSource deletes the stale
        #                  `.disposition` sidecar before rewriting it
        #                  (flow_framework/v3/prediction/discovery/
        #                  polymarket_intraday_backfill_source.py:248,267;
        #                  SOURCE_ID="polymarket-intraday-backfill" at :60).
        #                  Verified by grepping every `companion_deletes=`/
        #                  `CompanionWritePlan(` call site repo-wide — this
        #                  source is the only caller; every other
        #                  PeriodFetchSource implementation (SEC/FMP/Intrinio/
        #                  FINRA field-ingestion jobs) always passes an empty
        #                  deletes tuple. Found live: every backtest for this
        #                  worldview failed with AccessDenied on this exact
        #                  key until this prefix was added (2026-08-15).
        # Everything else on the bucket is read+write but NOT delete under this role, so a
        # classifier bypass or sandbox escape cannot destroy shared caches, catalogs, ML
        # artifacts, or per-user results. Accidental deletion of the four granted prefixes
        # is backstopped by S3 versioning (aws_s3_bucket_versioning.rivus).
        Effect = "Allow"
        Action = ["s3:DeleteObject"]
        Resource = [
          "${aws_s3_bucket.rivus.arn}/bar/*",
          "${aws_s3_bucket.rivus.arn}/signals/*",
          "${aws_s3_bucket.rivus.arn}/labels/*",
          "${aws_s3_bucket.rivus.arn}/polymarket-intraday-backfill/*",
        ]
      },
      {
        # rivus-store base-table item actions. UNCONDITIONED (no LeadingKeys) —
        # this grant exists solely so the shared control-plane partition
        # (pk="rivus-jobstore-control", used by RivusJobStore.from_env's
        # ``shared`` backend for driver-epoch leases / GSI probes) keeps working
        # on ambient (ECS-vended) credentials. Per-user item access is hardened
        # separately: application code now performs a per-user sts:AssumeRole
        # (aws_iam_role.batch_job_scoped_dynamodb below) before touching a
        # user's partition, and the LeadingKeys condition lives on THAT role's
        # policy, not here (see the comment there for why — this role's own
        # session never carries the aws:PrincipalTag/rivus_user variable a
        # condition here would need, so a condition on this statement would
        # deny 100% of base-table calls, including the control-plane ones that
        # must keep working). Residual risk: any code path that constructs a
        # per-user DynamoDBBackend WITHOUT the new assumed_role_arn/
        # session_tag_value params silently falls back to this unconditioned
        # base-role grant instead of erroring — documented in ADR-038.
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:BatchGetItem",
        ]
        Resource = [aws_dynamodb_table.rivus_store.arn]
      },
      {
        # rivus-store GSI Query + DescribeTable. dynamodb:LeadingKeys does not
        # apply to GSI queries in AWS's IAM model, and both GSIs are
        # legitimately cross-user by design: gsi_job_owner resolves job_id ->
        # owner (job:{job_id} hash key) and gsi_job_scan powers namespace-wide
        # scans (list_jobs, restore_into_memory) — neither's hash key is
        # enc_user_id, so a per-user condition can never apply here. Kept on
        # its own statement, scoped to /index/* only, so it can never share a
        # statement with a LeadingKeys-conditioned base-table grant (a
        # condition referencing dynamodb:LeadingKeys on a statement whose
        # Resource includes /index/* would deny every GSI Query outright).
        Effect = "Allow"
        Action = [
          "dynamodb:Query",
          "dynamodb:DescribeTable",
        ]
        Resource = [
          aws_dynamodb_table.rivus_store.arn,
          "${aws_dynamodb_table.rivus_store.arn}/index/*",
        ]
      },
      {
        # rivus-signals: a SHARED catalog keyed by worldview_id/alpha_id (NOT
        # per-user; ADR-022 explicitly scopes it out of per-user
        # partitioning) — legitimately cross-user, exempt from any
        # LeadingKeys condition. Unchanged in substance from before the
        # rivus-store restructuring; split into its own statement only
        # because it can no longer share one with the now-conditioned-
        # elsewhere rivus-store grants.
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:DescribeTable",
          "dynamodb:BatchGetItem",
        ]
        Resource = [
          aws_dynamodb_table.rivus_signals.arn,
          "${aws_dynamodb_table.rivus_signals.arn}/index/*",
        ]
      },
      {
        # Lets the base batch_job role assume the new per-user-scoped role
        # (ADR-038 decision 5 follow-up). No restricting Condition here: the
        # isolation guarantee comes from the TARGET role's own LeadingKeys
        # condition (a session that mis-sets its rivus_user tag is denied by
        # the target role's policy, not by this grant), and the base role is
        # already trusted with the application logic that resolves the
        # correct owning user_id in the first place — every per-user backend
        # construction call site already has the correct, resolved user_id in
        # hand (verified: no code path lets one job's write target another
        # user's partition).
        Effect   = "Allow"
        Action   = ["sts:AssumeRole", "sts:TagSession"]
        Resource = [aws_iam_role.batch_job_scoped_dynamodb.arn]
      },
      {
        # Bug fix: this previously read "secret:rivus-*" (hyphen), which never
        # matches the actual slash-delimited secret names this account uses
        # (rivus/prod/tiingo, rivus/prod/alpaca, ...) -- see
        # aws_secretsmanager_secret.rivus in secretsmanager.tf. Every
        # GetSecretValue call from a Batch job (compute_ic, backtest, tune,
        # ml_train, ...) against a real rivus/prod/* secret was silently
        # denied. Scoped to exactly the 5 market-data vendor secrets
        # rivus.secrets_loader.load_market_data_secrets() actually reads
        # (tiingo/alpaca/twelve_data/polygon plus sec_xbrl, the SEC EDGAR
        # fair-access contact header), derived from
        # local.market_data_secret_names in secretsmanager.tf. Batch job code
        # never requests the broker/AI/admin secret groups
        # aws_iam_policy.rivus_secrets grants the server/agent-worker roles,
        # so the Batch job role gets its own narrower list here instead of
        # reusing that broader policy.
        Effect = "Allow"
        Action = ["secretsmanager:GetSecretValue"]
        Resource = [
          for k, s in aws_secretsmanager_secret.rivus : s.arn
          if contains(local.market_data_secret_names, k)
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/aws/batch/*"
      },
      {
        Effect   = "Allow"
        Action   = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"]
        Resource = aws_efs_file_system.rivus.arn
      },
      ],
      # Broker-egress proxy endpoint + credentials, read by a live engine job
      # whose strategy carries a non-default egress geo.
      #
      # Appended CONDITIONALLY rather than written as a plain statement holding
      # an `egress_proxy_jp[*].arn` splat. The secret is count-gated on
      # var.egress_jp_enabled, so with the geo off that splat renders
      # "Resource": [] — which IAM ACCEPTS (verified: `accessanalyzer
      # validate-policy` returns SUGGESTION/EMPTY_ARRAY_RESOURCE, "this
      # statement includes no resources and does not affect the policy"; the
      # ERROR/MISSING_RESOURCE that does reject a policy needs the Resource key
      # to be absent entirely, not empty). So this is dead weight in the policy
      # every Batch job assumes, not a correctness bug — concat drops the
      # statement rather than emitting one that grants nothing.
      #
      # The [0] index is safe because Terraform does not evaluate the untaken
      # branch of a conditional; a plan at egress_jp_enabled=false confirms it.
      var.egress_jp_enabled ? [
        {
          Effect   = "Allow"
          Action   = ["secretsmanager:GetSecretValue"]
          Resource = [aws_secretsmanager_secret.egress_proxy_jp[0].arn]
        },
    ] : [])
  })
}

# Per-user-scoped role assumed by application code (rivus/aws_scoped_credentials.py)
# before touching a user's rivus-store partition. Trusted only by aws_iam_role.batch_job
# (not the ecs-tasks.amazonaws.com service principal directly) — a Batch job's ECS task
# first assumes the static batch_job role as usual, then that trusted process code
# performs a second, explicit sts:AssumeRole + sts:TagSession into this role, carrying
# the owning user's encoded partition key (encode_user_id_for_pk(user_id)) as the
# "rivus_user" session tag. See ADR-038 decision 5 for the full mechanism and why
# Batch/ECS submission-time session tagging (which would avoid this second role
# entirely) is not available.
resource "aws_iam_role" "batch_job_scoped_dynamodb" {
  name = "${local.cluster_name}-batch-job-scoped-dynamodb"

  # Trusted by the static batch_job role (Batch jobs assume it, then their code
  # performs the second scoped AssumeRole) AND by the trading worker task role
  # when trading_worker_enabled=true AND by the compute worker task role when
  # compute_worker_enabled=true — both workers persist user-owned records the
  # same way (paper/live records; ML/backtest/autoresearch evaluation metadata),
  # so each needs the same scoped-role hop (mirrors staging #798, ADR-069). Each
  # [*].arn splat yields an empty list when its worker is disabled, so the trust
  # degrades to batch_job alone with no count[0] hazard.
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = concat([aws_iam_role.batch_job.arn], aws_iam_role.trading_worker_task[*].arn, aws_iam_role.compute_worker_task[*].arn) }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy" "batch_job_scoped_dynamodb_permissions" {
  name = "rivus-batch-job-scoped-dynamodb-permissions"
  role = aws_iam_role.batch_job_scoped_dynamodb.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # The actual per-user LeadingKeys hardening (ADR-038 decision 5 follow-up).
        # Table-ARN only — never /index/* (a LeadingKeys condition does not apply to
        # GSI queries, and this role is never used for GSI access: RivusJobStore's two
        # GSI queries always run through the SHARED control-plane backend, never a
        # per-user backend — confirmed by reading every call site). Any session
        # assumed into this role can only touch the one rivus-store partition matching
        # whatever "rivus_user" tag value it was assumed with.
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:BatchGetItem",
          "dynamodb:Query",
        ]
        Resource  = [aws_dynamodb_table.rivus_store.arn]
        Condition = { "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["$${aws:PrincipalTag/rivus_user}"] } }
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "batch_jobs" {
  name              = "/aws/batch/job"
  retention_in_days = 30

  tags = var.tags
}

# Use aws_security_group_rule (not aws_vpc_security_group_ingress_rule) to avoid
# mixing inline and standalone rules on aws_security_group.efs in efs.tf. The
# batch-jobs security group it sources now lives in the shared batch_compute
# module (below).
resource "aws_security_group_rule" "efs_from_batch" {
  type                     = "ingress"
  security_group_id        = aws_security_group.efs.id
  source_security_group_id = module.batch_compute.batch_security_group_id
  protocol                 = "tcp"
  from_port                = 2049
  to_port                  = 2049
  description              = "NFS from Batch Fargate jobs"
}

# Job definitions are the sole CPU/memory authority. Batch submissions may
# override command and environment only; resource overrides are forbidden.
locals {
  # Memory is sized against ECS *registered* capacity, never the instance spec
  # sheet: the ECS agent and OS reserve host memory, so a nominal 8 GiB m5.large
  # registers 7707 MiB and a nominal 32 GiB m5.2xlarge registers 31358 MiB
  # (both measured off live container instances, 2026-08-19). A "8192" spec
  # therefore fit NO m5.large and no c5.xlarge at all, silently collapsing the
  # four-family pool in var.batch_instance_types down to m5.2xlarge/m5.xlarge
  # and leaving every such job hostage to a single Spot pool -- which is exactly
  # how a capacity reclaim emptied the compute environment on 2026-08-19.
  # 7168 fits m5.large exactly (one task, 2 of 2 vCPU) and packs four per
  # m5.2xlarge.
  #
  # backtest-highmem is 15360, not 16384, for the same reason: 2 * 15360 =
  # 30720 fits a 31358 MiB host where 2 * 16384 does not, so it packs two per
  # m5.2xlarge instead of one and stops stranding half of every host it lands
  # on. 15679 (31358 // 2) is the hard ceiling if it ever needs to go back up
  # while still packing two. Know the risk before raising or lowering it:
  # high_memory is the TERMINAL tier of the OOM escalation ladder
  # (rivus/backtest_memory_profile.py:53 returns None for it, and
  # rivus/mcp/tools.py:857 turns that None into an un-retried terminal
  # failure), so a job needing more than this dies rather than escalating.
  # rivus/worker/db_dispatch.py logs batch_job_peak_rss on every backtest exit
  # path -- that is the evidence to resize from, not the instance spec sheet.
  batch_job_specs = {
    autoresearch     = { vcpu = "4", memory = "7168" }
    ml_train         = { vcpu = "4", memory = "16384" }
    backtest         = { vcpu = "2", memory = "4096" }
    backtest-medium  = { vcpu = "2", memory = "7168" }
    backtest-highmem = { vcpu = "4", memory = "15360" }
    tune             = { vcpu = "2", memory = "4096" }
    backfill         = { vcpu = "1", memory = "2048" }
    field_ingestion  = { vcpu = "1", memory = "2048" }
    # Vendor tick/depth backfill: one symbol x one UTC day per job, network-bound
    # like field_ingestion and on the same ingest queue.
    vendor_tick_ingest = { vcpu = "1", memory = "2048" }
    engine             = { vcpu = "2", memory = "4096" }
    compute_ic         = { vcpu = "2", memory = "4096" }
    ml_labels          = { vcpu = "2", memory = "7168" }
  }

  # Queue names as plain strings (not module.batch_compute outputs), fed into
  # BOTH module.batch_compute (as the queue names it creates) and
  # module.rivus_worker_env (as the RIVUS_BATCH_*_QUEUE env values) below.
  # Sourcing rivus_worker_env's queue inputs from batch_compute's outputs
  # instead would create a module self-reference cycle, since batch_compute's
  # own runtime_environment input now comes from rivus_worker_env.base_environment
  # (RV-engine-build-hash-mismatch-5c39) — see aws_batch_compute/variables.tf's
  # job_queue_name doc for this exact hazard.
  batch_job_queue_name        = "${local.cluster_name}-compute-queue"
  batch_live_job_queue_name   = "${local.cluster_name}-live-compute-queue"
  batch_paper_job_queue_name  = "${local.cluster_name}-paper-compute-queue"
  batch_ingest_job_queue_name = "${local.cluster_name}-ingest-compute-queue"
}

# Batch compute environment, job queue, job definitions, batch-instance IAM
# role/profile, and the batch-jobs security group come from the shared module so
# prod and staging stay on one config. This call migrates prod off FARGATE_SPOT
# onto the same EC2 Spot + privileged=true sandbox target staging already runs
# (ADR-031 §9; PRs #288/#292): the compute environment is replaced (Fargate CEs
# cannot become EC2 in place), the job definitions gain privileged=true /
# platform_capabilities=["EC2"] and drop the Fargate-only blocks, and the
# batch-instance IAM role/profile is added. The security group, job queue, and
# job definitions keep their identities via moved blocks (see moved.tf).
#
# prod keeps its per-resource tags via provider default_tags and never set a
# Name tag on these resources, so name_tag_enabled=false preserves that; the
# RIVUS_ENV=prod-only job environment, the "rivus-" log-stream prefix, and the
# absence of container secrets are all passed through unchanged from prod's
# previous job definitions.
module "batch_compute" {
  source = "../modules/aws_batch_compute"

  resource_name_prefix = local.cluster_name
  vpc_id               = module.vpc.vpc_id
  subnet_ids           = module.vpc.private_subnets
  aws_region           = var.aws_region
  batch_max_vcpus      = var.batch_max_vcpus
  batch_instance_types = var.batch_instance_types
  job_queue_name       = local.batch_job_queue_name

  # Dedicated on-demand (never Spot) queue + compute environment for live-tier
  # trading engines (rivus/worker/job_api.py RIVUS_BATCH_LIVE_JOB_QUEUE /
  # rivus/worker/batch_registry.py BatchRegistry._resolve_job_queue): a live
  # engine must never queue behind research/backtest jobs on the shared Spot
  # queue above, and must never be Spot-reclaimed.
  #
  # Sizing (module defaults, made explicit here for visibility):
  #   live_min_vcpus = 2  -> one m5.large kept always warm, so a live engine
  #                          launch never waits on EC2 provisioning latency —
  #                          a deliberate small standing cost (~one m5.large,
  #                          on the order of $70/mo on-demand), unlike the
  #                          shared Spot CE's min_vcpus=0 scale-to-zero, which
  #                          is fine for research/backtest but not acceptable
  #                          for live capital.
  #   live_max_vcpus = 16 -> headroom for ~8 concurrent 2-vCPU engine jobs
  #                          (var.batch_job_specs["engine"]). Only 1 strategy
  #                          is LIVE today (list_strategies, 2026-08-03), so
  #                          this is conservative headroom, not sized to
  #                          current load — intentionally, per the "never
  #                          queue" requirement.
  live_queue_enabled  = true
  live_job_queue_name = local.batch_live_job_queue_name

  # Dedicated on-demand queue + compute environment for paper-tier trading
  # engines (rivus/worker/job_api.py RIVUS_BATCH_PAPER_JOB_QUEUE / rivus/worker/
  # batch_registry.py BatchRegistry._resolve_job_queue via rivus/worker/
  # job_queue_tier.py): a paper engine must never queue behind research/backtest
  # submissions on the shared queue above — observed directly 2026-08-05.
  #
  # Moved SPOT -> on-demand 2026-08-19. The separate-CE isolation added after
  # 2026-08-05 fixed queue contention but not QUOTA contention: paper's Spot CE
  # still drew the same 500-vCPU regional Spot quota as research, and Batch does
  # not arbitrate across compute environments, so a saturated research fanout
  # could still deny paper capacity — which is exactly what happened on
  # 2026-08-19 at 500/500. On-demand uses a different quota, so the isolation is
  # now real. Full reasoning in aws_batch_compute/batch.tf's paper CE comment.
  #
  # Still deliberately NOT the live on-demand CE: paper_min_vcpus=0 (module
  # default) keeps this at zero standing cost, unlike live's always-warm buffer,
  # which a paper engine sharing that CE would otherwise consume.
  paper_queue_enabled  = true
  paper_job_queue_name = local.batch_paper_job_queue_name

  # Dedicated Spot queue + compute environment for field-ingestion jobs
  # (rivus/worker/job_api.py RIVUS_BATCH_INGEST_JOB_QUEUE -> rivus/worker/
  # job_queue_tier.py JobQueueTier.INGEST). Unlike the two tiers above this is
  # keyed on workload class, not capital mode: field_ingestion is network-bound
  # and vendor-rate-limited, and on the shared queue it can starve behind
  # multi-hour autoresearch/backtest jobs. The separate CE also lets ingestion
  # run on an instance family sized for its real 1 vCPU / 2048 MB job spec
  # instead of the research family. Explicitly NOT motivated by wanting Spot —
  # the shared CE is already Spot/scale-to-zero. See ADR-151.
  ingest_queue_enabled  = true
  ingest_job_queue_name = local.batch_ingest_job_queue_name

  job_execution_role_arn = aws_iam_role.batch_job_execution.arn
  job_role_arn           = aws_iam_role.batch_job.arn
  efs_file_system_id     = aws_efs_file_system.rivus.id
  efs_access_point_id    = aws_efs_access_point.rivus_root.id
  log_group_name         = aws_cloudwatch_log_group.batch_jobs.name
  job_log_stream_prefix  = "rivus-"

  rivus_image     = var.rivus_server_image
  batch_job_specs = local.batch_job_specs

  # RIVUS_ENV=prod makes the user-code sandbox's fail-closed network-isolation
  # gate actually engage. With prod now on EC2 with CAP_SYS_ADMIN (privileged),
  # `unshare --net` succeeds and the sandbox creates the empty net namespace;
  # without this var the runtime default ("local") would let
  # bounded_strategy_backtest.run_strategy_bounded degrade silently to NO
  # network isolation for user-submitted strategy code (ADR-031 §9). Do not
  # remove.
  #
  # RV-engine-build-hash-mismatch-5c39: this used to be a hand-rolled literal
  # list that carried RIVUS_ENV plus a hand-picked subset of vars, and silently
  # diverged from module.rivus_worker_env's base_environment (which the ECS
  # express server, agent worker, compute worker, and trading worker all
  # already consume) on exactly the 4 env vars
  # rivus/backtest_batch_identity.py::_ENGINE_BUILD_ENV_FIELDS hashes into
  # engine_build_hash -- RIVUS_BATCH_JOB_DEFINITION most consequentially,
  # since the ECS server set it and no Batch job definition did, producing a
  # deterministic 100% mismatch between every dispatch-time freeze and
  # execution-time verify (ValueError: backtest job strategy/runtime build
  # identity drift, rivus/worker/runner.py:872). Sourcing straight from the
  # module makes this whole class of drift structurally impossible instead of
  # re-auditing a second hand-maintained copy by hand (that already happened
  # once, see the historical RIVUS_ENV-was-the-only-var incident this comment
  # used to describe).
  runtime_environment = module.rivus_worker_env.base_environment

  batch_security_group_description = "Rivus Batch Fargate jobs"

  # prod set tags = var.tags explicitly on these Batch resources (redundant with
  # provider default_tags but part of the existing state), so pass it through to
  # keep the security group a pure move with no tag diff. name_tag_enabled=false
  # because prod never set per-resource Name tags.
  tags             = var.tags
  name_tag_enabled = false
}

module "rivus_worker_env" {
  source = "../modules/rivus_worker_env"

  aws_region                    = var.aws_region
  environment                   = "prod"
  rivus_image                   = var.rivus_server_image
  git_sha                       = var.git_sha
  release_id                    = var.release_id
  rivus_mcp_public_url          = var.rivus_mcp_public_url
  agent_worker_internal_api_url = var.agent_worker_internal_api_url

  # Sourced from the same locals module.batch_compute's queue names are built
  # from (not module.batch_compute's own outputs) -- module.batch_compute's
  # runtime_environment now comes FROM module.rivus_worker_env.base_environment
  # above, so referencing module.batch_compute outputs here would be a module
  # self-reference cycle (aws_batch_compute/variables.tf's job_queue_name doc
  # names this exact hazard).
  batch_job_definition_name   = "${local.cluster_name}-autoresearch"
  batch_job_queue_name        = local.batch_job_queue_name
  batch_live_job_queue_name   = local.batch_live_job_queue_name
  batch_paper_job_queue_name  = local.batch_paper_job_queue_name
  batch_ingest_job_queue_name = local.batch_ingest_job_queue_name

  dynamo_scoped_role_arn = aws_iam_role.batch_job_scoped_dynamodb.arn
  dynamo_table_name      = aws_dynamodb_table.rivus_store.name
  signals_table_name     = aws_dynamodb_table.rivus_signals.name
  s3_bucket_name         = aws_s3_bucket.rivus.bucket
}
