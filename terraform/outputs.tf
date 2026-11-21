output "bucket_name" {
  value = aws_s3_bucket.evaluations.id
}

output "aws_region" {
  value = var.aws_region
}

output "worker_role_arn" {
  value = aws_iam_role.worker.arn
}

output "launcher_policy_arn" {
  description = "Attach this policy to the existing launcher IAM identity."
  value       = aws_iam_policy.launcher.arn
}

output "watchdog_function" {
  value = aws_lambda_function.watchdog.function_name
}

output "runpod_secret_arn" {
  value = aws_secretsmanager_secret.runpod.arn
}

output "launcher_user_name" {
  value = var.create_launcher_user ? aws_iam_user.launcher[0].name : null
}
