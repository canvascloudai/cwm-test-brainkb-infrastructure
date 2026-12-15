resource "aws_iam_role" "app" {
  name = "${local.name}-app"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Service = "ec2.amazonaws.com"
      }
      Action = "sts:AssumeRole"
    }]
  })

  tags = local.tags
}

# SSM Session Manager access — lets us reach the host without SSH, and
# lets the host talk back to Systems Manager. This is what makes the
# empty ssh_allowed_cidrs default workable: connect via SSM instead of
# opening :22. Matches decisions.md §5's phased plan.
resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.app.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# Nightly graph backups: the server holding the graph writes them to
# backups/ in the data bucket, and can read them back for a restore. Nothing
# else in the bucket. That's the graph server when there is one (graph.tf),
# otherwise the app server.
locals {
  backups_policy = local.data_bucket_enabled ? jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject"]
        Resource = "${aws_s3_bucket.data[0].arn}/backups/*"
      },
      {
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = aws_s3_bucket.data[0].arn
        Condition = { StringLike = { "s3:prefix" = ["backups/*"] } }
      },
    ]
  }) : null
}

resource "aws_iam_role_policy" "backups" {
  count = local.data_bucket_enabled && !var.enable_graph_server ? 1 : 0

  name   = "${local.name}-backups"
  role   = aws_iam_role.app.id
  policy = local.backups_policy
}

resource "aws_iam_role_policy" "graph_backups" {
  count = local.data_bucket_enabled && var.enable_graph_server ? 1 : 0

  name   = "${local.graph_name}-backups"
  role   = aws_iam_role.graph[0].id
  policy = local.backups_policy
}

resource "aws_iam_instance_profile" "app" {
  name = "${local.name}-app"
  role = aws_iam_role.app.name
  tags = local.tags
}
