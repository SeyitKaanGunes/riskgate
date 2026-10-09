resource "google_secret_manager_secret" "ops_keys" {
  secret_id = "riskgate-ops-keys"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

# riskgate-ops cannot start while its secret has no version, so the first apply seeds one.
# Ephemeral values plus a write-only argument keep the keys out of state and plan files.
ephemeral "random_password" "ops_key" {
  for_each = toset(["reader", "operator"])

  length  = 48
  special = false
}

resource "google_secret_manager_secret_version" "ops_keys_initial" {
  secret = google_secret_manager_secret.ops_keys.id

  secret_data_wo = (
    var.ops_keys_secret_value != null
    ? var.ops_keys_secret_value
    : join(",", [for scope, key in ephemeral.random_password.ops_key : "ide-${scope}:${scope}:${key.result}"])
  )
  # Never bumped: rotation happens out of band and riskgate-ops reads the "latest" version.
  secret_data_wo_version = 1
}

resource "google_secret_manager_secret_iam_member" "ops_keys_accessor" {
  secret_id = google_secret_manager_secret.ops_keys.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.ops.member
}
