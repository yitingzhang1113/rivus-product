resource "aws_iam_role" "batch_job_execution" {
  name = "${local.resource_prefix}-batch-job-execution"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-batch-job-execution" }
}

resource "aws_iam_role_policy_attachment" "batch_job_execution_ecs" {
  role       = aws_iam_role.batch_job_execution.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Batch job-execution (ECS agent) role: the job definitions inject the container
# secret map (secrets = local.service_secret_environment in the job-def
# containerProperties below), so the agent needs GetSecretValue on exactly those
# underlying secret ARNs (local.service_secret_arns — RIVUS_SERVER_SECRET /
# RIVUS_INTERNAL_SERVICE_TOKEN + any caller extras). The rivus/${var.environment}/*
# and resource_prefix/* wildcards are dropped; the job's own market-data startup
# fetch runs on the job task role (rivus/secrets_loader.py, PR #626).
resource "aws_iam_role_policy" "batch_job_execution_secrets" {
  name = "${local.resource_prefix}-batch-job-execution-secrets"
  role = aws_iam_role.batch_job_execution.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = local.service_secret_arns
    }]
  })

  lifecycle {
    precondition {
      # Unlike the ECS Express services (count-gated + precondition-checked),
      # the Batch job definitions always exist and always inject
      # local.service_secret_environment — an empty var.service_secrets would
      # produce an empty Resource list and fail apply with an opaque
      # MalformedPolicyDocument. Fail at plan time with the real cause instead.
      condition     = length(local.service_secret_arns) > 0
      error_message = "var.service_secrets must contain at least one secret ARN because the Batch job definitions inject it as container secrets (see local.service_secret_environment)."
    }
  }
}

resource "aws_iam_role" "batch_job" {
  name = "${local.resource_prefix}-batch-job"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Name = "${local.resource_prefix}-batch-job" }
}

resource "aws_iam_role_policy" "batch_job_permissions" {
  name = "${local.resource_prefix}-batch-job-permissions"
  role = aws_iam_role.batch_job.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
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
        # Action set is scoped to what S3StorageBackend, RivusS3Client, and
        # store_dynamodb call: single-PUT put_object, get_object, head_object (covered
        # by GetObject), list_objects_v2 (covered by ListBucket). No managed-transfer /
        # multipart path exists and GetBucketLocation is never called, so those were
        # dropped. See docs/infra/sandbox-batch-isolation-followup.md for the trace.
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
        #                  deletes tuple. Found live in prod: every backtest for
        #                  this worldview failed with AccessDenied on this exact
        #                  key until this prefix was added (2026-08-15) in
        #                  prod's non-module copy (infra/aws/prod/batch.tf);
        #                  mirrored here so staging's user-code sandbox stays
        #                  in sync with the same allowlist.
        # Everything else on the bucket is read+write but NOT delete under this role, so a
        # classifier bypass or sandbox escape cannot destroy shared caches, catalogs, ML
        # artifacts, or per-user results. Staging runs user-submitted strategies on the
        # EC2+privileged sandbox, so this reduction matters here too. Accidental deletion
        # of the four granted prefixes is backstopped by S3 versioning
        # (aws_s3_bucket_versioning.rivus).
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
        # Batch job task role → the 5 market-data secrets only (the four vendor
        # keys plus sec_xbrl, the SEC EDGAR fair-access contact header), mirroring the
        # prod batch.tf precedent. Batch job code (compute_ic, backtest, tune, ml_train,
        # backfill, ...) reads exactly what rivus/secrets_loader.py load_market_data_secrets
        # fetches for cache-miss backfill (PR #626) and field prewarm; it never requests
        # the broker/AI/admin groups. Name patterns derived from
        # local.market_data_secret_arns (locals.tf); resource_prefix/* dropped
        # (nothing creates secrets under it).
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = local.market_data_secret_arns
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/aws/batch/${local.resource_prefix}/*"
      },
      {
        Effect   = "Allow"
        Action   = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"]
        Resource = aws_efs_file_system.rivus.arn
      },
    ]
  })
}

# Per-user-scoped role assumed by application code (rivus/aws_scoped_credentials.py)
# before touching a user's rivus-store partition. Trusted by the Batch job role,
# the optional trading-worker task role (ADR-060), the optional agent- and
# compute-worker task roles (ADR-061), and the optional local-backtest
# executor (not the ecs-tasks.amazonaws.com service principal
# directly). The trusted process performs an explicit sts:AssumeRole +
# sts:TagSession into this role, carrying the owning user's encoded partition
# key (encode_user_id_for_pk(user_id)) as the "rivus_user" session tag. See
# ADR-038 decision 5 for the full mechanism and why Batch/ECS submission-time
# session tagging is not available. Mirror of the prod role.
resource "aws_iam_role" "batch_job_scoped_dynamodb" {
  name = "${local.resource_prefix}-batch-job-scoped-dynamodb"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [
        # Batch job role does not have a principal session tag. Preserve its
        # established second-hop behavior while limiting submitted tag keys to
        # the sole partition tag. (The trading-worker task role was restored by
        # ADR-060; the agent- and compute-worker task roles were restored by
        # ADR-061, both below.)
        {
          Effect    = "Allow"
          Principal = { AWS = aws_iam_role.batch_job.arn }
          Action    = ["sts:AssumeRole", "sts:TagSession"]
          Condition = {
            "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
          }
        },
      ],
      var.trading_worker_enabled ? [
        # The trading worker (ADR-060) reads/writes engine-job records for
        # potentially many users from a single always-on task, so it cannot
        # carry a fixed principal session tag the way local_backtest_executor
        # does — it tags each second-hop assume-role call with the specific
        # user it is currently acting for, same shape as the Batch job role.
        {
          Effect    = "Allow"
          Principal = { AWS = aws_iam_role.trading_worker_task[0].arn }
          Action    = ["sts:AssumeRole", "sts:TagSession"]
          Condition = {
            "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
          }
        },
      ] : [],
      var.agent_worker_enabled ? [
        # The agent worker (ADR-061) reads/writes research-campaign records for
        # potentially many users from a single always-on task, same second-hop
        # shape as the trading worker's ADR-060 statement above.
        {
          Effect    = "Allow"
          Principal = { AWS = aws_iam_role.express_agent_worker_task[0].arn }
          Action    = ["sts:AssumeRole", "sts:TagSession"]
          Condition = {
            "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
          }
        },
      ] : [],
      var.compute_worker_enabled ? [
        # The compute worker (ADR-061) reads/writes ML/backtest evaluation
        # records for potentially many users from a single always-on task, same
        # second-hop shape as the trading worker's ADR-060 statement above.
        {
          Effect    = "Allow"
          Principal = { AWS = aws_iam_role.compute_worker_task[0].arn }
          Action    = ["sts:AssumeRole", "sts:TagSession"]
          Condition = {
            "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
          }
        },
      ] : [],
      length(var.local_backtest_executor_principal_user_ids) > 0 ? [
        # A local executor is itself tagged at its first assume-role hop. It may
        # only carry that exact user partition through the scoped second hop.
        {
          Effect    = "Allow"
          Principal = { AWS = aws_iam_role.local_backtest_executor[*].arn }
          Action    = ["sts:AssumeRole", "sts:TagSession"]
          Condition = {
            StringEquals                = { "aws:RequestTag/rivus_user" = "$${aws:PrincipalTag/rivus_user}" }
            "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
          }
        },
      ] : [],
      # Non-prod developer convenience: a local Rivus process running under an
      # admin developer identity assumes this scoped role DIRECTLY (the app's
      # single-hop RIVUS_DYNAMO_SCOPED_ROLE_ARN path), so it needs the same
      # AssumeRole + TagSession the Batch job role has. Mirrors the batch_job
      # statement's TagKeys restriction. Empty (prod) adds nothing.
      #
      # SECURITY: this statement restricts the tag KEY (rivus_user) but not its
      # VALUE, so a trusted principal here can assume with ANY user's partition
      # tag. That is acceptable ONLY because every listed principal is a
      # full-account-admin identity that already has table-wide DynamoDB access,
      # so no isolation is lost. Entries MUST remain full-admin identities. To
      # trust a lower-privilege principal (CI role, narrow service account,
      # non-admin user), use the tag-VALUE-bound local_backtest_executor
      # two-hop pattern above instead — never add it here.
      [for principal_arn in var.scoped_dynamodb_dev_trusted_principal_arns : {
        Effect    = "Allow"
        Principal = { AWS = principal_arn }
        Action    = ["sts:AssumeRole", "sts:TagSession"]
        Condition = {
          "ForAllValues:StringEquals" = { "aws:TagKeys" = ["rivus_user"] }
        }
      }],
    )
  })

  tags = { Name = "${local.resource_prefix}-batch-job-scoped-dynamodb" }
}

resource "aws_iam_role_policy" "batch_job_scoped_dynamodb_permissions" {
  name = "${local.resource_prefix}-batch-job-scoped-dynamodb-permissions"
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
      {
        # Per-user storage overflows and backtest reports are scoped by the
        # same session tag as DynamoDB. DynamoDBBackend now uses its scoped
        # session for S3 overflow instead of ambient credentials.
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject"]
        Resource = [
          "${aws_s3_bucket.rivus.arn}/db/$${aws:PrincipalTag/rivus_user}/*",
          "${aws_s3_bucket.rivus.arn}/backtest_results/$${aws:PrincipalTag/rivus_user}/*",
          "${aws_s3_bucket.rivus.arn}/alpha-sources/$${aws:PrincipalTag/rivus_user}/*",
          "${aws_s3_bucket.rivus.arn}/models/$${aws:PrincipalTag/rivus_user}/*",
        ]
      },
      {
        # Historical contract resolution uses the scoped second-hop session.
        # Allow the single immutable catalog object only; do not grant the
        # broader prediction_markets prefix or any write permission.
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${aws_s3_bucket.rivus.arn}/prediction_markets/spec_catalog.parquet"]
      },
      {
        # Local polymarket materialization resolves its S3 backend through this
        # scoped second-hop session. A durable-cache probe calls HeadObject
        # (covered by GetObject) and a cache miss replaces exactly the parquet
        # + coverage sidecar under this one versioned prefix. Do
        # not grant the general bar/ prefix or DeleteObject: this cache never
        # lists or deletes objects.
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject"]
        Resource = [
          "${aws_s3_bucket.rivus.arn}/bar/polymarket_durable/polymarket-trade-ohlcv-v1/*",
        ]
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "batch_jobs" {
  name              = "/aws/batch/${local.resource_prefix}/job"
  retention_in_days = 14

  tags = { Name = "${local.resource_prefix}-batch-jobs" }
}

resource "aws_security_group_rule" "efs_from_batch" {
  type                     = "ingress"
  security_group_id        = aws_security_group.efs.id
  source_security_group_id = module.batch_compute.batch_security_group_id
  protocol                 = "tcp"
  from_port                = 2049
  to_port                  = 2049
  description              = "NFS from staging Batch Fargate jobs"
}

# Batch compute environment, job queue, job definitions, batch-instance IAM
# role/profile, and the batch-jobs security group live in the shared module so
# staging and prod cannot drift apart again (they did once: staging moved to
# EC2 Spot + privileged in PRs #288/#292 while prod stayed FARGATE_SPOT). The
# job execution/job/scoped-DynamoDB roles, the log group, and the EFS ingress
# rule stay here because they depend on staging-local resources.
module "batch_compute" {
  source = "../aws_batch_compute"

  resource_name_prefix = local.resource_prefix
  vpc_id               = module.vpc.vpc_id
  subnet_ids           = module.vpc.private_subnets
  aws_region           = var.aws_region
  batch_max_vcpus      = var.batch_max_vcpus
  batch_instance_types = var.batch_instance_types
  job_queue_name       = local.batch_job_queue_name

  job_execution_role_arn = aws_iam_role.batch_job_execution.arn
  job_role_arn           = aws_iam_role.batch_job.arn
  efs_file_system_id     = aws_efs_file_system.rivus.id
  efs_access_point_id    = aws_efs_access_point.rivus_root.id
  log_group_name         = aws_cloudwatch_log_group.batch_jobs.name

  rivus_image                      = var.rivus_image
  batch_job_specs                  = local.batch_job_specs
  runtime_environment              = local.rivus_runtime_environment
  secrets_environment              = local.service_secret_environment
  batch_security_group_description = "Rivus staging Batch Fargate jobs"

  # depends_on lives on the module block (not inside the module) so the job
  # definitions' DD_API_KEY secret contract is validated before they register,
  # matching the previous resource-level depends_on.
  depends_on = [terraform_data.datadog_secret_contract]
}

module "rivus_worker_env" {
  source = "../rivus_worker_env"

  aws_region                    = var.aws_region
  environment                   = var.environment
  rivus_image                   = var.rivus_image
  git_sha                       = var.git_sha
  release_id                    = var.release_id
  rivus_mcp_public_url          = var.rivus_mcp_public_url
  agent_worker_internal_api_url = var.agent_worker_internal_api_url

  batch_job_definition_name = "${local.resource_prefix}-autoresearch"
  batch_job_queue_name      = local.batch_job_queue_name
  dynamo_scoped_role_arn    = aws_iam_role.batch_job_scoped_dynamodb.arn
  dynamo_table_name         = aws_dynamodb_table.rivus_store.name
  signals_table_name        = aws_dynamodb_table.rivus_signals.name
  s3_bucket_name            = aws_s3_bucket.rivus.bucket
}
