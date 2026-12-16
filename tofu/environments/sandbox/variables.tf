variable "region" {
  description = "AWS region."
  type        = string
  default     = "us-east-2"
}

variable "vpc_id" {
  description = "VPC to place sandbox resources in. Values live in sandbox.tfvars."
  type        = string
}

variable "subnet_ids" {
  description = "Subnet IDs. Values live in sandbox.tfvars."
  type        = list(string)
}

variable "instance_type" {
  description = "EC2 instance type for sandbox."
  type        = string
  default     = "t3.medium"
}

variable "ssh_key_name" {
  description = "EC2 key pair name. Value in sandbox.tfvars."
  type        = string
}

variable "ssh_allowed_cidrs" {
  description = "Operator IPs allowed to SSH. Leave empty here and set via a local sandbox.auto.tfvars (gitignored) or TF_VAR_ssh_allowed_cidrs env var — never commit personal IPs."
  type        = list(string)
  default     = []
}

variable "hosted_zone_id" {
  description = "Route 53 hosted zone ID for brainkb.org. Value in sandbox.tfvars."
  type        = string
}

variable "alb_targets" {
  description = "ALB routing targets — see the brainkb module's alb_targets variable. Set in sandbox.tfvars."
  type = list(object({
    name              = string
    hostname          = string
    port              = number
    health_check_path = optional(string, "/")
  }))
}

variable "create_app_dns_records" {
  description = "If true, publish the sandbox hostnames (test.brainkb.org etc.) as Route 53 records pointing at the ALB. False in sandbox.tfvars until the team is ready for them to go live."
  type        = bool
  default     = false
}

variable "dns_allow_overwrite" {
  description = "If true, Route 53 records may replace existing records with the same name+type. False in sandbox.tfvars: the test.* hostnames are new, so an existing record means a name clash."
  type        = bool
  default     = false
}

variable "enable_data_bucket" {
  description = "If true, create the S3 data bucket for nightly graph backups, with or without FSx."
  type        = bool
  default     = false
}

variable "enable_fsx" {
  description = "If true, sandbox provisions FSx for Lustre + a linked S3 bucket. Defaults to false — sandbox uses a Docker named volume per bootstrap.md."
  type        = bool
  default     = false
}

variable "enable_graph_server" {
  description = "If true, the graph database runs on a server of its own — see the brainkb module's enable_graph_server. Set in sandbox.tfvars."
  type        = bool
  default     = false
}

variable "graph_instance_type" {
  description = "EC2 instance type for the graph server."
  type        = string
  default     = "t3.medium"
}

variable "graph_data_volume_size_gb" {
  description = "EBS volume for the graph store in GB — see the brainkb module's graph_data_volume_size_gb."
  type        = number
  default     = 30
}
