variable "environment" {
  description = "Environment name (e.g., \"sandbox\", \"production\"). Used in resource names and tags."
  type        = string
}

variable "vpc_id" {
  description = "ID of an existing VPC to place resources in. v1 reuses the account's default VPC (see discovery.md); a dedicated VPC is a v2 direction."
  type        = string
}

variable "subnet_ids" {
  description = "Existing subnet IDs. Must cover at least two AZs — the ALB spans them all for multi-AZ resilience. The EC2 lands in subnet_ids[0]."
  type        = list(string)

  validation {
    condition     = length(var.subnet_ids) >= 2
    error_message = "At least two subnets are required (ALB is multi-AZ)."
  }
}

variable "instance_type" {
  description = "EC2 instance type for the BrainKB host."
  type        = string
  default     = "t3.medium"
}

variable "ami_id" {
  description = "Explicit AMI ID. If null, the module looks up the latest Ubuntu 22.04 LTS (Canonical, hvm-ssd-gp3, amd64)."
  type        = string
  default     = null
}

variable "ssh_key_name" {
  description = "Name of an existing EC2 key pair used for SSH access. Confirmed present in the account per discovery.md (e.g., \"rabbit-mq-server\")."
  type        = string
}

variable "ssh_allowed_cidrs" {
  description = "CIDR blocks allowed inbound to port 22. Empty by default — SSM Session Manager is the recommended access path (decisions.md §5). Do NOT set to 0.0.0.0/0."
  type        = list(string)
  default     = []

  validation {
    condition     = !contains(var.ssh_allowed_cidrs, "0.0.0.0/0")
    error_message = "0.0.0.0/0 is not an allowed value for ssh_allowed_cidrs. Use SSM Session Manager, a bastion, or a specific operator IP."
  }
}

variable "ssh_user" {
  description = "OS user for SSH login. Ubuntu AMIs default to \"ubuntu\"."
  type        = string
  default     = "ubuntu"
}

variable "hosted_zone_id" {
  description = "Route 53 hosted zone ID for brainkb.org. Used by dns.tf for the ACM validation CNAMEs and per-hostname A-ALIAS records."
  type        = string
}

variable "ui_port" {
  description = "Port the Next.js UI listens on."
  type        = number
  default     = 3000
}

variable "backend_port" {
  description = "Port the primary backend service listens on."
  type        = number
  default     = 8000
}

variable "root_volume_size_gb" {
  description = "Size of the EC2 root EBS volume in GB."
  type        = number
  default     = 30
}

variable "alb_targets" {
  description = "ALB routing targets. Each entry creates a target group + HTTPS listener rule that forwards its hostname to the given port on the EC2 host. At least one entry is required."
  type = list(object({
    name              = string
    hostname          = string
    port              = number
    health_check_path = optional(string, "/")
  }))

  validation {
    condition     = length(var.alb_targets) >= 1
    error_message = "At least one alb_targets entry is required."
  }
}

variable "acm_certificate_arn" {
  description = "ARN of an existing ACM certificate covering all alb_targets hostnames. If null (default), the module creates one and DNS-validates it via Route 53."
  type        = string
  default     = null
}

variable "create_app_dns_records" {
  description = "If true, create an A-ALIAS record per alb_targets hostname pointing at the ALB. Set false to build the stack without moving any hostname onto it; the ACM cert and its validation records are created either way."
  type        = bool
  default     = true
}

variable "dns_allow_overwrite" {
  description = "If true, Route 53 records may replace existing records with the same name+type. Appropriate for sandbox where records already exist from the manual setup (see sandbox/notes.md); never set true for production — import existing records into state before apply instead."
  type        = bool
  default     = false
}

variable "enable_fsx" {
  description = "If true, provision FSx for Lustre + a linked S3 data-repo bucket. Sandbox defaults to false (Oxigraph uses a Docker named volume per bootstrap.md); production sets true."
  type        = bool
  default     = false
}

variable "enable_data_bucket" {
  description = "If true, create the S3 data bucket (nightly graph backups go there) even without FSx. The bucket is also created whenever enable_fsx is true."
  type        = bool
  default     = false
}

variable "backup_retention_days" {
  description = "Days the nightly graph backups (objects under backups/ in the data bucket) are kept before S3 deletes them."
  type        = number
  default     = 30

  validation {
    condition     = var.backup_retention_days >= 1
    error_message = "backup_retention_days must be at least 1."
  }
}

variable "fsx_storage_capacity_gb" {
  description = "FSx for Lustre storage capacity in GB. AWS minimums: SCRATCH_2 and PERSISTENT_2 both start at 1200."
  type        = number
  default     = 1200
}

variable "fsx_deployment_type" {
  description = "FSx for Lustre deployment type. PERSISTENT_2 is required for the S3 data repository association in storage.tf; SCRATCH_2 has no replication and doesn't support it."
  type        = string
  default     = "SCRATCH_2"

  validation {
    condition     = contains(["SCRATCH_2", "PERSISTENT_1", "PERSISTENT_2"], var.fsx_deployment_type)
    error_message = "fsx_deployment_type must be SCRATCH_2, PERSISTENT_1, or PERSISTENT_2."
  }
}

variable "fsx_throughput_per_unit_storage" {
  description = "Throughput in MB/s per TiB. Applies to PERSISTENT_* only; ignored for SCRATCH_2. Minimum 125 for PERSISTENT_2."
  type        = number
  default     = 125
}

variable "fsx_data_compression" {
  description = "FSx data compression type. NONE or LZ4."
  type        = string
  default     = "LZ4"

  validation {
    condition     = contains(["NONE", "LZ4"], var.fsx_data_compression)
    error_message = "fsx_data_compression must be NONE or LZ4."
  }
}

variable "fsx_s3_import_events" {
  description = "S3 events that trigger FSx import (S3 → FSx). The default omits DELETED, so deleting an object in S3 does not delete the file on FSx."
  type        = list(string)
  default     = ["NEW", "CHANGED"]
}

variable "fsx_s3_export_events" {
  description = "FSx events that trigger S3 export (FSx → S3). The default omits DELETED, so deleting a file on FSx does not delete it in S3. It does not protect against a bad SPARQL DELETE or migration, which changes files; bucket versioning keeps the earlier versions."
  type        = list(string)
  default     = ["NEW", "CHANGED"]
}

variable "data_bucket_noncurrent_version_days" {
  description = "Days S3 keeps an old (noncurrent) version of an object in the data bucket before deleting it. This is the window for recovering from a bad write."
  type        = number
  default     = 30

  validation {
    condition     = var.data_bucket_noncurrent_version_days >= 1
    error_message = "data_bucket_noncurrent_version_days must be at least 1."
  }
}

variable "data_bucket_name" {
  description = "Explicit S3 data-bucket name. If null, defaults to \"sensein-<local.name>-data\". Must be globally unique across S3."
  type        = string
  default     = null
}

variable "enable_graph_server" {
  description = "If true, run the graph database (Oxigraph and its nginx) on a server of its own (graph.tf), reachable only from the app server. The nightly backups then come from that server."
  type        = bool
  default     = false
}

variable "graph_instance_type" {
  description = "EC2 instance type for the graph server."
  type        = string
  default     = "t3.medium"
}

variable "graph_ami_id" {
  description = "Image for the graph server. Null: the latest Ubuntu 22.04 for the instance type's architecture (Graviton types get arm64). Changing it on a running server does nothing (ignore_changes)."
  type        = string
  default     = null
}

variable "graph_root_volume_size_gb" {
  description = "Root EBS volume of the graph server in GB (OS and Docker images; the graph has its own volume)."
  type        = number
  default     = 30
}

variable "graph_data_volume_size_gb" {
  description = "EBS volume for the graph store in GB. Growing it is an in-place change (AWS allows one change per volume every 6 hours, and no shrinking); the next deploy grows the filesystem."
  type        = number
  default     = 30
}

variable "graph_port" {
  description = "Port of Oxigraph's nginx on the graph server, open to the app server only."
  type        = number
  default     = 7878
}
