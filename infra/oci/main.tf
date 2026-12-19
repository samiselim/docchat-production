locals {
  compartment_id = var.compartment_ocid != "" ? var.compartment_ocid : var.tenancy_ocid
  shape          = var.instance_shape
  tags           = { project = var.project_name, managed_by = "terraform" }

  availability_domain = (
    var.availability_domain != ""
    ? var.availability_domain
    : data.oci_identity_availability_domains.ads[0].availability_domains[var.availability_domain_number - 1].name
  )
  image_id = var.image_ocid != "" ? var.image_ocid : data.oci_core_images.ubuntu[0].images[0].id
  fqdn     = "${var.duckdns_subdomain}.duckdns.org"
  namespace = (
    var.object_storage_namespace != ""
    ? var.object_storage_namespace
    : data.oci_objectstorage_namespace.ns[0].namespace
  )
}

# Lookups are skipped when explicit values are given (lets `terraform plan` run offline in CI/demos).
data "oci_identity_availability_domains" "ads" {
  count          = var.availability_domain == "" ? 1 : 0
  compartment_id = var.tenancy_ocid
}

# The `shape` filter returns only images compatible with that shape, so the CPU architecture
# follows var.instance_shape automatically (A1 -> aarch64 build, E5 -> x86_64 build).
data "oci_core_images" "ubuntu" {
  count                    = var.image_ocid == "" ? 1 : 0
  compartment_id           = local.compartment_id
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = local.shape
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

data "oci_objectstorage_namespace" "ns" {
  count          = var.object_storage_namespace == "" ? 1 : 0
  compartment_id = var.tenancy_ocid
}

# ---------------------------------------------------------------- network
resource "oci_core_vcn" "main" {
  compartment_id = local.compartment_id
  display_name   = "${var.project_name}-vcn"
  cidr_blocks    = ["10.0.0.0/16"]
  dns_label      = "docchat"
  freeform_tags  = local.tags
}

resource "oci_core_internet_gateway" "igw" {
  compartment_id = local.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.project_name}-igw"
  enabled        = true
  freeform_tags  = local.tags
}

resource "oci_core_route_table" "public" {
  compartment_id = local.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.project_name}-public-rt"
  freeform_tags  = local.tags

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.igw.id
  }
}

resource "oci_core_security_list" "public" {
  compartment_id = local.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.project_name}-public-sl"
  freeform_tags  = local.tags

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "all"
  }

  ingress_security_rules {
    description = "SSH (key-only, fail2ban)"
    protocol    = "6"
    source      = var.ssh_allowed_cidr
    tcp_options {
      min = 22
      max = 22
    }
  }

  ingress_security_rules {
    description = "HTTP (ACME challenge + redirect to HTTPS)"
    protocol    = "6"
    source      = "0.0.0.0/0"
    tcp_options {
      min = 80
      max = 80
    }
  }

  ingress_security_rules {
    description = "HTTPS"
    protocol    = "6"
    source      = "0.0.0.0/0"
    tcp_options {
      min = 443
      max = 443
    }
  }

  ingress_security_rules {
    description = "ICMP path MTU discovery"
    protocol    = "1"
    source      = "0.0.0.0/0"
    icmp_options {
      type = 3
      code = 4
    }
  }
}

resource "oci_core_subnet" "public" {
  compartment_id             = local.compartment_id
  vcn_id                     = oci_core_vcn.main.id
  display_name               = "${var.project_name}-public"
  cidr_block                 = "10.0.1.0/24"
  dns_label                  = "public"
  route_table_id             = oci_core_route_table.public.id
  security_list_ids          = [oci_core_security_list.public.id]
  prohibit_public_ip_on_vnic = false
  freeform_tags              = local.tags
}

# ---------------------------------------------------------------- compute
resource "oci_core_instance" "app" {
  compartment_id      = local.compartment_id
  availability_domain = local.availability_domain
  display_name        = "${var.project_name}-vm"
  shape               = local.shape
  freeform_tags       = local.tags

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_gb
  }

  source_details {
    source_type             = "image"
    source_id               = local.image_id
    boot_volume_size_in_gbs = var.boot_volume_gb
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.public.id
    assign_public_ip = true
    hostname_label   = "app"
  }

  metadata = {
    ssh_authorized_keys = var.ssh_public_key
    user_data = base64encode(templatefile("${path.module}/cloud-init.yaml.tftpl", {
      admin_ssh_key         = trimspace(var.ssh_public_key)
      deploy_ssh_key        = trimspace(var.deploy_ssh_public_key)
      duckdns_subdomain     = var.duckdns_subdomain
      duckdns_token         = var.duckdns_token
      oci_namespace         = local.namespace
      oci_bucket            = oci_objectstorage_bucket.backups.name
      oci_region            = var.region
      backup_retention_days = var.backup_retention_days
    }))
  }

  agent_config {
    is_monitoring_disabled = false
  }

  lifecycle {
    # Image updates or cloud-init edits must not silently replace the production VM.
    ignore_changes = [source_details[0].source_id, metadata["user_data"]]
  }
}

# ---------------------------------------------------------------- backups (Always Free Object Storage)
resource "oci_objectstorage_bucket" "backups" {
  compartment_id = local.compartment_id
  namespace      = local.namespace
  name           = var.backup_bucket_name
  access_type    = "NoPublicAccess"
  storage_tier   = "Standard"
  versioning     = "Disabled"
  freeform_tags  = local.tags
}

# The VM authenticates to Object Storage as an *instance principal*: no API keys on the server.
resource "oci_identity_dynamic_group" "vm" {
  compartment_id = var.tenancy_ocid
  name           = "${var.project_name}-vm"
  description    = "The docchat VM (instance principal for backups)"
  matching_rule  = "instance.id = '${oci_core_instance.app.id}'"
  freeform_tags  = local.tags
}

resource "oci_identity_policy" "backups" {
  compartment_id = local.compartment_id
  name           = "${var.project_name}-backups"
  description    = "VM may write/list/delete backup objects; Object Storage may run lifecycle rules"
  freeform_tags  = local.tags
  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.vm.name} to manage objects in compartment id ${local.compartment_id} where target.bucket.name = '${oci_objectstorage_bucket.backups.name}'",
    "Allow dynamic-group ${oci_identity_dynamic_group.vm.name} to read buckets in compartment id ${local.compartment_id} where target.bucket.name = '${oci_objectstorage_bucket.backups.name}'",
    "Allow service objectstorage-${var.region} to manage object-family in compartment id ${local.compartment_id}",
  ]
}

resource "oci_objectstorage_object_lifecycle_policy" "backups" {
  namespace = local.namespace
  bucket    = oci_objectstorage_bucket.backups.name

  rules {
    name        = "expire-old-backups"
    action      = "DELETE"
    is_enabled  = true
    time_amount = var.backup_retention_days
    time_unit   = "DAYS"
    target      = "objects"
    object_name_filter {
      inclusion_prefixes = ["postgres/"]
    }
  }

  depends_on = [oci_identity_policy.backups]
}
