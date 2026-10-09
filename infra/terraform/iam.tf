resource "google_service_account" "runtime" {
  account_id   = "riskgate-runtime"
  display_name = "RiskGate Ledger runtime (Cloud Run)"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account" "ops" {
  account_id   = "riskgate-ops"
  display_name = "RiskGate ops MCP server (Cloud Run)"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account" "deployer" {
  account_id   = "riskgate-deployer"
  display_name = "RiskGate GitLab CI deployer (WIF, protected refs only)"
  depends_on   = [google_project_service.apis]
}

locals {
  # roles/run.viewer (read-only) is project-wide because Cloud Run v2 long-running operations
  # and revision listings are not covered by service-level grants.
  project_roles = {
    runtime  = { member = google_service_account.runtime.member, roles = ["roles/datastore.user", "roles/monitoring.viewer"] }
    ops      = { member = google_service_account.ops.member, roles = ["roles/monitoring.viewer", "roles/run.viewer"] }
    deployer = { member = google_service_account.deployer.member, roles = ["roles/monitoring.viewer", "roles/run.viewer"] }
  }
  project_bindings = merge([
    for sa, spec in local.project_roles : {
      for role in spec.roles : "${sa} ${role}" => { member = spec.member, role = role }
    }
  ]...)
}

resource "google_project_iam_member" "sa_roles" {
  for_each = local.project_bindings

  project = var.project_id
  role    = each.value.role
  member  = each.value.member
}

# --- Cloud Run service-level grants -------------------------------------------------------

resource "google_cloud_run_v2_service_iam_member" "deployer_ledger_admin" {
  for_each = google_cloud_run_v2_service.ledger

  project  = var.project_id
  location = each.value.location
  name     = each.value.name
  role     = "roles/run.admin"
  member   = google_service_account.deployer.member
}

resource "google_cloud_run_v2_service_iam_member" "deployer_ops_admin" {
  project  = var.project_id
  location = google_cloud_run_v2_service.ops.location
  name     = google_cloud_run_v2_service.ops.name
  role     = "roles/run.admin"
  member   = google_service_account.deployer.member
}

# riskgate-ops shifts traffic and rolls back the Ledger services; it cannot touch itself.
resource "google_cloud_run_v2_service_iam_member" "ops_ledger_developer" {
  for_each = google_cloud_run_v2_service.ledger

  project  = var.project_id
  location = each.value.location
  name     = each.value.name
  role     = "roles/run.developer"
  member   = google_service_account.ops.member
}

# --- actAs: updating a Cloud Run service requires actAs on its runtime service account -----

resource "google_service_account_iam_member" "deployer_acts_as_runtime" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deployer.member
}

resource "google_service_account_iam_member" "deployer_acts_as_ops" {
  service_account_id = google_service_account.ops.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deployer.member
}

resource "google_service_account_iam_member" "ops_acts_as_runtime" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.ops.member
}

# --- Artifact Registry ----------------------------------------------------------------------

resource "google_artifact_registry_repository_iam_member" "deployer_push" {
  project    = var.project_id
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.deployer.member
}
