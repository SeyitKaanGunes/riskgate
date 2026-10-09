resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = "riskgate"
  format        = "DOCKER"
  description   = "RiskGate images, pushed by GitLab CI (riskgate-deployer)."

  # Keep the 10 newest versions of every image; delete the rest once they are a week old.
  # Rolling back to a revision whose image was deleted can fail, so do not go lower.
  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "keep-last-10"
    action = "KEEP"
    most_recent_versions {
      keep_count = 10
    }
  }
  cleanup_policies {
    id     = "delete-old"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "604800s"
    }
  }

  depends_on = [google_project_service.apis]
}
