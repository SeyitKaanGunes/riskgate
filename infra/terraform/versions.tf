terraform {
  # Ephemeral resources and write-only attributes (used to seed the ops keys secret
  # without storing it in state) need OpenTofu >= 1.11 or Terraform >= 1.11.
  required_version = ">= 1.11.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.6"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # GitLab-managed state is not available to hackathon entrants. The bucket is created by
  # scripts/gcp/bootstrap.sh and passed with -backend-config="bucket=<project>-riskgate-tfstate".
  backend "gcs" {}
}
