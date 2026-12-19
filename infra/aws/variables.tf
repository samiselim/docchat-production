variable "mock_credentials" {
  description = "Plan-only mode for CI: fake credentials, no AWS API calls."
  type        = bool
  default     = false
}

variable "project_name" {
  type    = string
  default = "docchat"
}

variable "region" {
  type    = string
  default = "eu-central-1"
}

variable "azs" {
  description = "Two AZs (explicit, so plan needs no API lookup)."
  type        = list(string)
  default     = ["eu-central-1a", "eu-central-1b"]
  validation {
    condition     = length(var.azs) == 2
    error_message = "Provide exactly two AZs (ALB and RDS subnet groups need two)."
  }
}

variable "vpc_cidr" {
  type    = string
  default = "10.20.0.0/16"
}

variable "image" {
  description = "Container image (the same multi-arch GHCR image the OCI path runs)."
  type        = string
}

variable "domain_name" {
  description = "Public hostname for the app (CNAME it to the ALB)."
  type        = string
}

variable "certificate_arn" {
  description = "ACM certificate ARN for HTTPS. Empty = HTTP-only listener (demo)."
  type        = string
  default     = ""
}

variable "task_cpu" {
  description = "Fargate vCPU units (1024 = 1 vCPU). The embedding model wants >= 1 vCPU."
  type        = number
  default     = 1024
}

variable "task_memory" {
  description = "Fargate memory (MiB)."
  type        = number
  default     = 2048
}

variable "desired_count" {
  type    = number
  default = 1
}

variable "db_instance_class" {
  description = "db.t4g.micro is RDS free-tier eligible for 12 months on new accounts."
  type        = string
  default     = "db.t4g.micro"
}

variable "db_allocated_storage_gb" {
  type    = number
  default = 20
}

variable "db_deletion_protection" {
  type    = bool
  default = true
}

variable "llm_provider" {
  type    = string
  default = "gemini"
}

variable "llm_api_key_secret_arn" {
  description = "Secrets Manager ARN holding the LLM API key. Empty = mock LLM mode."
  type        = string
  default     = ""
}

variable "log_retention_days" {
  type    = number
  default = 14
}
