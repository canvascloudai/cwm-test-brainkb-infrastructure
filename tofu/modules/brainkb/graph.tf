# A separate server for the graph database (decided 2026-12-15): Oxigraph
# now, with QLever on a server of its own later, so the two can be compared
# and the site can fall back to Oxigraph. Only the app server reaches it,
# through Oxigraph's nginx (password-protected) on graph_port. No public
# hostname and no load balancer; admin access is SSM, as for the app server.

locals {
  graph_name = "${local.name}-graph"
  # arm64 for Graviton types (r8g, ...), x86_64 otherwise.
  graph_arch   = var.enable_graph_server ? (contains(data.aws_ec2_instance_type.graph[0].supported_architectures, "arm64") ? "arm64" : "x86_64") : null
  graph_ami_id = var.enable_graph_server ? coalesce(var.graph_ami_id, data.aws_ami.ubuntu_graph[0].id) : null
}

data "aws_ec2_instance_type" "graph" {
  count         = var.enable_graph_server ? 1 : 0
  instance_type = var.graph_instance_type
}

# The same Ubuntu release as the app server (main.tf), in the graph
# server's architecture.
data "aws_ami" "ubuntu_graph" {
  count       = var.enable_graph_server ? 1 : 0
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd*/ubuntu-jammy-22.04-${local.graph_arch == "arm64" ? "arm64" : "amd64"}-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

# The server and its data volume share this subnet's zone. Taking the zone
# from the subnet, not from the instance, keeps a replaced instance from
# looking like a reason to replace the volume (which prevent_destroy forbids).
data "aws_subnet" "graph" {
  count = var.enable_graph_server ? 1 : 0
  id    = var.subnet_ids[0]
}

# AWS can't move an instance between Intel and Graviton in place, and the
# image is in ignore_changes below, so a change of architecture replaces the
# server through this. The data volume stays and is attached to the new one.
resource "terraform_data" "graph_arch" {
  count = var.enable_graph_server ? 1 : 0
  input = local.graph_arch
}

resource "aws_security_group" "graph" {
  count = var.enable_graph_server ? 1 : 0

  name        = local.graph_name
  description = "BrainKB ${var.environment} graph database server. Ingress: the Oxigraph nginx from the app server only."
  vpc_id      = var.vpc_id

  tags = merge(local.tags, { Name = local.graph_name })
}

resource "aws_vpc_security_group_ingress_rule" "graph_from_app" {
  count = var.enable_graph_server ? 1 : 0

  security_group_id            = aws_security_group.graph[0].id
  referenced_security_group_id = aws_security_group.app.id
  ip_protocol                  = "tcp"
  from_port                    = var.graph_port
  to_port                      = var.graph_port
  description                  = "The Oxigraph nginx, from the app server"
  tags                         = local.tags
}

resource "aws_vpc_security_group_egress_rule" "graph_egress_all" {
  count = var.enable_graph_server ? 1 : 0

  security_group_id = aws_security_group.graph[0].id
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
  description       = "All outbound (package installs, image pulls, S3 backups)"
  tags              = local.tags
}

resource "aws_iam_role" "graph" {
  count = var.enable_graph_server ? 1 : 0

  name = local.graph_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
  tags = local.tags
}

resource "aws_iam_role_policy_attachment" "graph_ssm" {
  count = var.enable_graph_server ? 1 : 0

  role       = aws_iam_role.graph[0].name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "graph" {
  count = var.enable_graph_server ? 1 : 0

  name = local.graph_name
  role = aws_iam_role.graph[0].name
  tags = local.tags
}

resource "aws_instance" "graph" {
  count = var.enable_graph_server ? 1 : 0

  ami                    = local.graph_ami_id
  instance_type          = var.graph_instance_type
  subnet_id              = var.subnet_ids[0]
  vpc_security_group_ids = [aws_security_group.graph[0].id]
  iam_instance_profile   = aws_iam_instance_profile.graph[0].name
  key_name               = var.ssh_key_name

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required" # IMDSv2 required
  }

  # The OS and Docker images only; the graph is on its own volume below.
  root_block_device {
    volume_type = "gp3"
    volume_size = var.graph_root_volume_size_gb
    encrypted   = true
  }

  tags = merge(local.tags, { Name = local.graph_name })

  lifecycle {
    # As for the app server (compute.tf): keep the image it was launched with.
    ignore_changes       = [ami]
    replace_triggered_by = [terraform_data.graph_arch]
  }
}

# The graph store's own disk, so it outlives the server: replacing the
# instance (a new AMI, say) leaves the data where it is. PyInfra formats it
# on first use and mounts it at /data/oxigraph.
resource "aws_ebs_volume" "graph_data" {
  count = var.enable_graph_server ? 1 : 0

  availability_zone = data.aws_subnet.graph[0].availability_zone
  type              = "gp3"
  size              = var.graph_data_volume_size_gb
  encrypted         = true

  tags = merge(local.tags, { Name = "${local.graph_name}-data" })

  lifecycle {
    # Holds the live graph. To delete it on purpose (enable_graph_server =
    # false), remove this line first.
    prevent_destroy = true
  }
}

resource "aws_volume_attachment" "graph_data" {
  count = var.enable_graph_server ? 1 : 0

  device_name = "/dev/sdf" # shows up as an NVMe device; PyInfra finds it by volume ID
  volume_id   = aws_ebs_volume.graph_data[0].id
  instance_id = aws_instance.graph[0].id
}
