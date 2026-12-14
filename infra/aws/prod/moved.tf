# State-address moves for the Batch resources relocated into the shared
# aws_batch_compute module. This root reconciles onto PR #911, which merged the
# prod FARGATE_SPOT -> EC2 Spot + privileged migration as inline resources but
# was NOT applied (prod's rivus-compute CE is still live FARGATE_SPOT). These
# moves therefore work against BOTH possible prod states:
#
#   * If prod is still on Fargate (the current reality): the addresses #911
#     introduced (compute_ec2, batch_instance role/profile/attachment) do not
#     exist in state, so those moves are no-ops; the live Fargate compute
#     environment (aws_batch_compute_environment.compute) has no move and is
#     destroyed while the module's EC2 compute environment is created — i.e. the
#     plan is the same EC2 migration #911 would apply, just sourced from the
#     module. The security group, job queue, and job definitions keep their
#     identities and are moved in place.
#   * If #911 is applied first: every resource it created/renamed at the root is
#     moved into the module with its identity preserved, so this root becomes a
#     pure move (no destroy/recreate) relative to #911's applied state.
#
# The old FARGATE_SPOT compute environment (aws_batch_compute_environment.compute)
# is intentionally NOT moved: AWS Batch cannot change a compute environment's
# type in place, so it is destroyed (create-before-destroy on the new EC2 CE
# stands the replacement up and re-points the queue first).

moved {
  from = aws_security_group.batch_jobs
  to   = module.batch_compute.aws_security_group.batch_jobs
}

moved {
  from = aws_iam_role.batch_instance
  to   = module.batch_compute.aws_iam_role.batch_instance
}

moved {
  from = aws_iam_role_policy_attachment.batch_instance_ecs
  to   = module.batch_compute.aws_iam_role_policy_attachment.batch_instance_ecs
}

moved {
  from = aws_iam_instance_profile.batch_instance
  to   = module.batch_compute.aws_iam_instance_profile.batch_instance
}

moved {
  from = aws_batch_compute_environment.compute_ec2
  to   = module.batch_compute.aws_batch_compute_environment.compute
}

moved {
  from = aws_batch_job_queue.compute
  to   = module.batch_compute.aws_batch_job_queue.compute
}

moved {
  from = aws_batch_job_definition.rivus
  to   = module.batch_compute.aws_batch_job_definition.rivus
}
