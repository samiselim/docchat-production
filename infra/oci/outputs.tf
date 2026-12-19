output "public_ip" {
  description = "VM public IP (DuckDNS is pointed here by cloud-init)."
  value       = oci_core_instance.app.public_ip
}

output "app_url" {
  value = "https://${local.fqdn}"
}

output "ssh_admin" {
  description = "Admin login (sudo)."
  value       = "ssh ubuntu@${oci_core_instance.app.public_ip}"
}

output "ssh_deploy" {
  description = "CI deploy user (docker group, no sudo)."
  value       = "ssh deploy@${oci_core_instance.app.public_ip}"
}

output "backup_bucket" {
  value = {
    namespace = local.namespace
    name      = oci_objectstorage_bucket.backups.name
  }
}

output "github_settings" {
  description = "Values to put into GitHub (Settings > Secrets and variables > Actions)."
  value = {
    secret_DEPLOY_HOST     = oci_core_instance.app.public_ip
    secret_DEPLOY_USER     = "deploy"
    variable_DEPLOY_DOMAIN = local.fqdn
  }
}
