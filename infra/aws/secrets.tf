# Only a dedicated namespaced External Secrets identity can read these three
# workload credentials. The RDS bootstrap password is deliberately excluded.
resource "aws_iam_role" "secret_reader" {
  name_prefix          = "${var.stack}-eso-"
  permissions_boundary = var.boundary_arn
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = module.eks.oidc_provider_arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "${module.eks.oidc_provider}:aud" = "sts.amazonaws.com"
          "${module.eks.oidc_provider}:sub" = "system:serviceaccount:${var.stack}:secret-reader"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "secret_reader" {
  role = aws_iam_role.secret_reader.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      Resource = [for s in aws_secretsmanager_secret.workload : s.arn]
    }]
  })
}

output "reader_role_arn" {
  value = aws_iam_role.secret_reader.arn
}
