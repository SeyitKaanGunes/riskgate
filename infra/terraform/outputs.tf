# One output per .riskgate/config.yml key (gcp.* and urls.*), then the ready-to-paste snippet.

output "gcp_project_id" {
  description = "config.yml gcp.project_id"
  value       = var.project_id
}

output "gcp_project_number" {
  description = "config.yml gcp.project_number"
  value       = local.project_number
}

output "gcp_region" {
  description = "config.yml gcp.region"
  value       = var.region
}

output "gcp_artifact_repo" {
  description = "config.yml gcp.artifact_repo"
  value       = google_artifact_registry_repository.images.repository_id
}

output "gcp_wif_provider" {
  description = "config.yml gcp.wif_provider"
  value       = google_iam_workload_identity_pool_provider.gitlab_com.name
}

output "gcp_deployer_service_account" {
  description = "config.yml gcp.deployer_service_account"
  value       = google_service_account.deployer.email
}

output "urls_ledger_staging" {
  description = "config.yml urls.ledger_staging"
  value       = local.service_urls.staging
}

output "urls_ledger_production" {
  description = "config.yml urls.ledger_production"
  value       = local.service_urls.production
}

output "urls_ops" {
  description = "config.yml urls.ops (the MCP endpoint is <url>/mcp)"
  value       = local.service_urls.ops
}

output "config_yaml" {
  description = "Paste over the gcp, services, urls and oidc sections of .riskgate/config.yml."
  value       = <<-EOT
    gcp:
      enabled: true
      project_id: ${jsonencode(var.project_id)}
      project_number: ${jsonencode(local.project_number)}
      region: ${jsonencode(var.region)}
      artifact_repo: ${jsonencode(google_artifact_registry_repository.images.repository_id)}
      wif_provider: ${jsonencode(google_iam_workload_identity_pool_provider.gitlab_com.name)}
      deployer_service_account: ${jsonencode(google_service_account.deployer.email)}
    services:
      staging: ${jsonencode(google_cloud_run_v2_service.ledger["staging"].name)}
      production: ${jsonencode(google_cloud_run_v2_service.ledger["production"].name)}
      ops: ${jsonencode(google_cloud_run_v2_service.ops.name)}
    urls:
      ledger_staging: ${jsonencode(local.service_urls.staging)}
      ledger_production: ${jsonencode(local.service_urls.production)}
      ops: ${jsonencode(local.service_urls.ops)}
    oidc:
      audience: ${jsonencode(var.oidc_audience)}
  EOT
}

# --- Extra values for CI and operators ------------------------------------------------------

output "wif_audience" {
  description = "Value for the GitLab id_tokens 'aud' of jobs that exchange their token with Google STS."
  value = (
    length(var.wif_allowed_audiences) > 0
    ? var.wif_allowed_audiences[0]
    : "https://iam.googleapis.com/${google_iam_workload_identity_pool_provider.gitlab_com.name}"
  )
}

output "artifact_registry_url" {
  description = "Docker repository prefix: <this>/<image>:<tag>."
  value       = "${google_artifact_registry_repository.images.location}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "service_accounts" {
  description = "Service account emails by role."
  value = {
    runtime  = google_service_account.runtime.email
    ops      = google_service_account.ops.email
    deployer = google_service_account.deployer.email
  }
}

output "ops_keys_secret" {
  description = "Secret Manager secret holding RISKGATE_OPS_KEYS (read it with gcloud; it is never output)."
  value       = google_secret_manager_secret.ops_keys.secret_id
}

output "ops_image" {
  description = "Image riskgate-ops runs; the placeholder means it still waits for CI's first production deploy."
  value       = local.ops_image
}

output "ops_runs_placeholder" {
  description = "True while riskgate-ops still runs the placeholder image."
  value       = local.ops_runs_placeholder
}

output "cloud_run_service_urls" {
  description = "Every URL Cloud Run reports per service (deterministic and legacy hash URLs)."
  value = {
    staging    = google_cloud_run_v2_service.ledger["staging"].urls
    production = google_cloud_run_v2_service.ledger["production"].urls
    ops        = google_cloud_run_v2_service.ops.urls
  }
}
