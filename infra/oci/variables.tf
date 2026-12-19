# ---------------------------------------------------------------- OCI API auth
variable "tenancy_ocid" {
  description = "Tenancy OCID (Profile > Tenancy)."
  type        = string
}

variable "user_ocid" {
  description = "OCID of the user owning the API signing key."
  type        = string
}

variable "fingerprint" {
  description = "Fingerprint of the API signing key."
  type        = string
}

variable "private_key_path" {
  description = "Path to the API signing private key (PEM). Never commit it."
  type        = string
}

variable "region" {
  description = "Home region, e.g. eu-frankfurt-1. Always Free A1 must be in the home region."
  type        = string
}

variable "compartment_ocid" {
  description = "Compartment for all resources. Empty = tenancy root compartment."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------- placement & image
variable "availability_domain" {
  description = <<-EOT
    Full AD name (e.g. "Uocm:EU-FRANKFURT-1-AD-2"). Empty = look up AD number `availability_domain_number`.
    Switching AD is the first thing to try on "Out of host capacity" errors.
  EOT
  type        = string
  default     = ""
}

variable "availability_domain_number" {
  description = "1-based AD index used when availability_domain is empty."
  type        = number
  default     = 1
}

variable "object_storage_namespace" {
  description = "Object Storage namespace. Empty = look it up via the API."
  type        = string
  default     = ""
}

variable "image_ocid" {
  description = "Image OCID. Empty = latest Canonical Ubuntu 24.04 aarch64 image for the A1 shape."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------- instance size (Always Free caps)
variable "ocpus" {
  description = "A1.Flex OCPUs. Always Free covers 4 OCPU total; this project uses 2."
  type        = number
  default     = 2
  validation {
    condition     = var.ocpus >= 1 && var.ocpus <= 4
    error_message = "Always Free A1 allows at most 4 OCPUs in total."
  }
}

variable "memory_gb" {
  description = "A1.Flex memory. Always Free covers 24 GB total; this project uses 12."
  type        = number
  default     = 12
  validation {
    condition     = var.memory_gb >= 1 && var.memory_gb <= 24
    error_message = "Always Free A1 allows at most 24 GB in total."
  }
}

variable "boot_volume_gb" {
  description = "Boot volume size. Always Free block storage is 200 GB total."
  type        = number
  default     = 50
}

# ---------------------------------------------------------------- access
variable "ssh_public_key" {
  description = "Your admin SSH public key (for the default `ubuntu` sudo user)."
  type        = string
}

variable "deploy_ssh_public_key" {
  description = "Public half of the CI deploy key (GitHub secret DEPLOY_SSH_KEY holds the private half)."
  type        = string
}

variable "ssh_allowed_cidr" {
  description = <<-EOT
    CIDR allowed to reach port 22. GitHub-hosted runners use many IPs, so the default is open;
    SSH is key-only with fail2ban. Tighten to your IP if you deploy from a self-hosted runner.
  EOT
  type        = string
  default     = "0.0.0.0/0"
}

# ---------------------------------------------------------------- DNS (DuckDNS)
variable "duckdns_subdomain" {
  description = "DuckDNS subdomain without .duckdns.org (e.g. `docchat-demo`)."
  type        = string
}

variable "duckdns_token" {
  description = "DuckDNS account token. Stored only in instance metadata and TF state (sensitive)."
  type        = string
  sensitive   = true
}

# ---------------------------------------------------------------- backups
variable "backup_bucket_name" {
  description = "Object Storage bucket for nightly pg_dump backups."
  type        = string
  default     = "docchat-backups"
}

variable "backup_retention_days" {
  description = "Delete backup objects older than this (lifecycle rule; the script also prunes)."
  type        = number
  default     = 7
}

variable "project_name" {
  description = "Name prefix for resources."
  type        = string
  default     = "docchat"
}
