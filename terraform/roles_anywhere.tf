variable "roles_anywhere_ca_certificate" {
  description = "Public X.509 certificate of the Jenkins certificate authority"
  type        = string
  nullable    = false
}

resource "aws_rolesanywhere_trust_anchor" "jenkins" {
  name    = "${var.project_name}-${var.environment}-jenkins-trust-anchor"
  enabled = true

  source {
    source_type = "CERTIFICATE_BUNDLE"

    source_data {
      x509_certificate_data = var.roles_anywhere_ca_certificate
    }
  }

  tags = {
    Project     = var.project_name
    environment = var.environment
    ManagedBy   = "Terraform"
  }
}

resource "aws_rolesanywhere_profile" "jenkins" {
  name             = "${var.project_name}-${var.environment}-jenkins-profile"
  enabled          = true
  duration_seconds = 3600

  role_arns = [
    aws_iam_role.jenkins_deployer.arn
  ]

  tags = {
    Project     = var.project_name
    environment = var.environment
    ManagedBy   = "Terraform"
  }
}

output "jenkins_trust_anchor_arn" {
  description = "IAM Roles Anywhere trust anchor ARN"
  value       = aws_rolesanywhere_trust_anchor.jenkins.arn
}

output "jenkins_roles_anywhere_profile_arn" {
  description = "IAM Roles Anywhere profile ARN"
  value       = aws_rolesanywhere_profile.jenkins.arn
}

output "jenkins_deployer_role_arn" {
  description = "Jenkins deployment IAM role ARN"
  value       = aws_iam_role.jenkins_deployer.arn
}
