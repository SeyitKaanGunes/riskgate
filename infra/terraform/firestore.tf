# Only the (default) database gets the Firestore free quota. The Ledger uses one collection
# per environment (decisions_<env>), so staging and production share this database.
resource "google_firestore_database" "default" {
  name        = "(default)"
  location_id = coalesce(var.firestore_location, var.region)
  type        = "FIRESTORE_NATIVE"

  # A destroy leaves the database (and the Ledger history) in place; see infra/README.md.
  deletion_policy = "ABANDON"

  depends_on = [google_project_service.apis]
}
