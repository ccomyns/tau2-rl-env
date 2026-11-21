# Secret value is populated separately, never stored in Terraform state.
resource "aws_secretsmanager_secret" "runpod" {
  name_prefix             = "${var.name_prefix}-runpod-"
  recovery_window_in_days = 7
}

data "archive_file" "watchdog" {
  type        = "zip"
  source_file = "${path.module}/watchdog.py"
  output_path = "${path.module}/.terraform/watchdog.zip"
}

data "aws_iam_policy_document" "watchdog_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "watchdog" {
  name               = "${var.name_prefix}-watchdog"
  assume_role_policy = data.aws_iam_policy_document.watchdog_trust.json
}

data "aws_iam_policy_document" "watchdog" {
  statement {
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.evaluations.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["jobs/", "jobs/*"]
    }
  }
  statement {
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.evaluations.arn}/jobs/*/control.json", "${aws_s3_bucket.evaluations.arn}/jobs/*/status.json", "${aws_s3_bucket.evaluations.arn}/jobs/*/cancel.json"]
  }
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.runpod.arn]
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.watchdog.arn}:*"]
  }
}

resource "aws_iam_role_policy" "watchdog" {
  role   = aws_iam_role.watchdog.id
  policy = data.aws_iam_policy_document.watchdog.json
}

resource "aws_cloudwatch_log_group" "watchdog" {
  name              = "/aws/lambda/${var.name_prefix}-watchdog"
  retention_in_days = 14
}

resource "aws_lambda_function" "watchdog" {
  function_name    = "${var.name_prefix}-watchdog"
  role             = aws_iam_role.watchdog.arn
  runtime          = "python3.13"
  handler          = "watchdog.handler"
  filename         = data.archive_file.watchdog.output_path
  source_code_hash = data.archive_file.watchdog.output_base64sha256
  timeout          = 60
  environment {
    variables = {
      BUCKET            = aws_s3_bucket.evaluations.id
      RUNPOD_SECRET_ARN = aws_secretsmanager_secret.runpod.arn
    }
  }
  depends_on = [aws_iam_role_policy.watchdog]
}

resource "aws_cloudwatch_event_rule" "watchdog" {
  name                = "${var.name_prefix}-watchdog"
  schedule_expression = "rate(1 minute)"
}

resource "aws_cloudwatch_event_target" "watchdog" {
  rule = aws_cloudwatch_event_rule.watchdog.name
  arn  = aws_lambda_function.watchdog.arn
}

resource "aws_lambda_permission" "watchdog" {
  statement_id  = "EventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.watchdog.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.watchdog.arn
}
