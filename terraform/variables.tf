variable "aws_region" {
  description = "AWS region for evaluation artifacts."
  type        = string
  default     = "us-east-1"
}

variable "name_prefix" {
  description = "Prefix for the bucket and IAM resources; account ID and region make the bucket name unique."
  type        = string
  default     = "tau2-evaluations"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,23}$", var.name_prefix))
    error_message = "Use 3–24 lowercase letters, digits, or hyphens, starting with a letter."
  }
}

variable "launcher_principal_arn" {
  description = "Existing IAM user or role ARN used by the local dashboard (not an STS session ARN or account root)."
  type        = string

  validation {
    condition     = can(regex("^arn:[a-z-]+:iam::[0-9]{12}:(user|role)/.+$", var.launcher_principal_arn))
    error_message = "Provide an IAM user or role ARN, not an assumed-role session ARN or root ARN."
  }
}

variable "create_launcher_user" {
  description = "Create a dedicated local launcher user when the provisioning profile uses SSO. Keys are created outside Terraform state."
  type        = bool
  default     = false
}
