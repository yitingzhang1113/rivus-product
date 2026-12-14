# State-address moves for the Batch resources relocated into the shared
# aws_batch_compute submodule. Every resource keeps its identity and config, so
# these are pure in-place state renames (terraform plan shows no changes).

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
