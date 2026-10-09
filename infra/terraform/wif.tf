# Keyless GitLab CI -> Google Cloud. gitlab.com uses one issuer for every customer, so the
# provider condition must pin our numeric project ID (never a path, which can be squatted).
# Fork MR pipelines carry the fork's project_id and are rejected here.
locals {
  wif_condition = join(" && ", compact([
    "assertion.project_id == \"${var.gitlab_project_id}\"",
    var.gitlab_namespace_id == "" ? "" : "assertion.namespace_id == \"${var.gitlab_namespace_id}\"",
  ]))
}

# Deleted pools stay soft-deleted for 30 days and block re-creation under the same ID;
# scripts/gcp/bootstrap.sh undeletes and imports them.
resource "google_iam_workload_identity_pool" "gitlab" {
  workload_identity_pool_id = "gitlab"
  display_name              = "GitLab.com"
  description               = "GitLab CI ID tokens of GitLab project ${var.gitlab_project_id} (RiskGate)."

  depends_on = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "gitlab_com" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.gitlab.workload_identity_pool_id
  workload_identity_pool_provider_id = "gitlab-com"
  display_name                       = "gitlab.com OIDC"
  description                        = "Issuer https://gitlab.com, restricted to one GitLab project."

  # Only claims GitLab puts in every CI ID token; every attribute used in the condition is mapped.
  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.project_id"    = "assertion.project_id"
    "attribute.namespace_id"  = "assertion.namespace_id"
    "attribute.ref"           = "assertion.ref"
    "attribute.ref_type"      = "assertion.ref_type"
    "attribute.ref_protected" = "assertion.ref_protected"
  }
  attribute_condition = local.wif_condition

  oidc {
    # No trailing slash: it must equal the token's iss claim.
    issuer_uri        = "https://gitlab.com"
    allowed_audiences = length(var.wif_allowed_audiences) > 0 ? var.wif_allowed_audiences : null
  }
}

# Only jobs on protected refs (main) of the pinned project may impersonate the deployer.
resource "google_service_account_iam_member" "deployer_wif" {
  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.gitlab.name}/attribute.ref_protected/true"
}
