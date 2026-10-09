provider "google" {
  project = var.project_id
  region  = var.region

  # Bill API quota to this project. Bootstrap authenticates with a gcloud user access token,
  # whose own OAuth client project is not a reliable quota project for every API.
  billing_project       = var.project_id
  user_project_override = true

  default_labels = {
    app        = "riskgate"
    managed-by = "opentofu"
  }
}

data "google_project" "this" {
  project_id = var.project_id
}

locals {
  project_number = data.google_project.this.number

  # Service names match the defaults in .riskgate/config.yml (services.*).
  ledger_services = {
    staging    = "riskgate-ledger-staging"
    production = "riskgate-ledger"
  }
  ops_service = "riskgate-ops"

  # Deterministic Cloud Run URLs (https://SERVICE-PROJECT_NUMBER.REGION.run.app). They are known
  # before the services exist, which breaks the ops -> own-hostname dependency cycle.
  service_urls = {
    for key, name in merge(local.ledger_services, { ops = local.ops_service }) :
    key => "https://${name}-${local.project_number}.${var.region}.run.app"
  }

  placeholder_image = "us-docker.pkg.dev/cloudrun/container/hello"

  apis = toset([
    "artifactregistry.googleapis.com",
    "firestore.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "monitoring.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "sts.googleapis.com",
  ])
}

resource "google_project_service" "apis" {
  for_each = local.apis

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}
