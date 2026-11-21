# The launcher supplies a job_id session tag when requesting worker credentials.
# AWS substitutes that tag into the worker's object paths at authorization time.
data "aws_iam_policy_document" "worker_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "AWS"
      identifiers = [var.create_launcher_user ? aws_iam_user.launcher[0].arn : var.launcher_principal_arn]
    }
    condition {
      test     = "Null"
      variable = "aws:RequestTag/job_id"
      values   = ["false"]
    }
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "aws:TagKeys"
      values   = ["job_id"]
    }
  }
}

resource "aws_iam_role" "worker" {
  name                 = "${var.name_prefix}-worker"
  assume_role_policy   = data.aws_iam_policy_document.worker_trust.json
  max_session_duration = 43200
}

data "aws_iam_policy_document" "worker" {
  statement {
    sid       = "JobArtifactsOnly"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.evaluations.arn}/jobs/&{aws:PrincipalTag/job_id}/*"]
  }
}

resource "aws_iam_role_policy" "worker" {
  name   = "job-artifacts"
  role   = aws_iam_role.worker.id
  policy = data.aws_iam_policy_document.worker.json
}

# Attach this managed policy to the existing launcher identity explicitly.
# Terraform does not change that identity's other permissions or credentials.
data "aws_iam_policy_document" "launcher" {
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.watchdog.arn]
  }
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
    resources = ["${aws_s3_bucket.evaluations.arn}/jobs/*"]
  }
  statement {
    actions   = ["sts:AssumeRole", "sts:TagSession"]
    resources = [aws_iam_role.worker.arn]
  }
}

resource "aws_iam_policy" "launcher" {
  name   = "${var.name_prefix}-launcher"
  policy = data.aws_iam_policy_document.launcher.json
}

resource "aws_iam_user" "launcher" {
  count = var.create_launcher_user ? 1 : 0
  name  = "${var.name_prefix}-launcher"
}

resource "aws_iam_user_policy_attachment" "launcher" {
  count      = var.create_launcher_user ? 1 : 0
  user       = aws_iam_user.launcher[0].name
  policy_arn = aws_iam_policy.launcher.arn
}
