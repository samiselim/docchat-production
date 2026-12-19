terraform {
  required_version = ">= 1.5.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

# mock_credentials=true lets CI run `terraform plan` with no AWS account: no API calls are made
# because the module uses no data sources and plan runs with -refresh=false.
provider "aws" {
  region = var.region

  access_key                  = var.mock_credentials ? "mock_access_key" : null
  secret_key                  = var.mock_credentials ? "mock_secret_key" : null
  skip_credentials_validation = var.mock_credentials
  skip_requesting_account_id  = var.mock_credentials
  skip_metadata_api_check     = var.mock_credentials
  skip_region_validation      = var.mock_credentials

  default_tags {
    tags = {
      project    = var.project_name
      managed_by = "terraform"
    }
  }
}
