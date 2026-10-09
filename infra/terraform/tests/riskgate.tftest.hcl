# Offline unit tests: `tofu test` with mocked providers (no Google credentials, no network
# beyond the provider download). Run from infra/terraform after `tofu init -backend=false`.

mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789012"
    }
  }
}

mock_provider "random" {}

variables {
  project_id        = "riskgate-demo"
  gitlab_project_id = "4242"
}

override_resource {
  target = google_iam_workload_identity_pool.gitlab
  values = {
    name = "projects/123456789012/locations/global/workloadIdentityPools/gitlab"
  }
}

override_resource {
  target = google_iam_workload_identity_pool_provider.gitlab_com
  values = {
    name = "projects/123456789012/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com"
  }
}

override_resource {
  target = google_service_account.deployer
  values = {
    email  = "riskgate-deployer@riskgate-demo.iam.gserviceaccount.com"
    member = "serviceAccount:riskgate-deployer@riskgate-demo.iam.gserviceaccount.com"
    name   = "projects/riskgate-demo/serviceAccounts/riskgate-deployer@riskgate-demo.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.ops
  values = {
    email  = "riskgate-ops@riskgate-demo.iam.gserviceaccount.com"
    member = "serviceAccount:riskgate-ops@riskgate-demo.iam.gserviceaccount.com"
    name   = "projects/riskgate-demo/serviceAccounts/riskgate-ops@riskgate-demo.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.runtime
  values = {
    email  = "riskgate-runtime@riskgate-demo.iam.gserviceaccount.com"
    member = "serviceAccount:riskgate-runtime@riskgate-demo.iam.gserviceaccount.com"
    name   = "projects/riskgate-demo/serviceAccounts/riskgate-runtime@riskgate-demo.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_artifact_registry_repository.images
  values = {
    name = "riskgate"
  }
}

run "defaults" {
  command = apply

  assert {
    condition     = google_iam_workload_identity_pool_provider.gitlab_com.attribute_condition == "assertion.project_id == \"4242\""
    error_message = "WIF condition must pin the numeric project id only."
  }

  assert {
    condition     = google_iam_workload_identity_pool_provider.gitlab_com.oidc[0].issuer_uri == "https://gitlab.com"
    error_message = "Issuer must be https://gitlab.com without a trailing slash."
  }

  assert {
    condition     = google_iam_workload_identity_pool_provider.gitlab_com.oidc[0].allowed_audiences == null
    error_message = "Default audience must be kept when wif_allowed_audiences is empty."
  }

  assert {
    condition     = google_service_account_iam_member.deployer_wif.member == "principalSet://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/gitlab/attribute.ref_protected/true"
    error_message = "Deployer must be bound to protected refs of the pool."
  }

  assert {
    condition = alltrue([
      for key in ["google.subject", "attribute.project_id", "attribute.namespace_id", "attribute.ref_protected"] :
      contains(keys(google_iam_workload_identity_pool_provider.gitlab_com.attribute_mapping), key)
    ])
    error_message = "Every attribute used by the condition and bindings must be mapped."
  }

  assert {
    condition = {
      for e in google_cloud_run_v2_service.ledger["production"].template[0].containers[0].env : e.name => e.value
      } == {
      RISKGATE_ENV                 = "production"
      RISKGATE_STORE               = "firestore"
      RISKGATE_ALLOWED_PROJECT_IDS = "4242"
      RISKGATE_OIDC_AUDIENCE       = "riskgate"
      RISKGATE_GCP_PROJECT         = "riskgate-demo"
      RISKGATE_GCP_REGION          = "us-central1"
      RISKGATE_GITLAB_PROJECT_ID   = "4242"
    }
    error_message = "Production Ledger env is wrong."
  }

  assert {
    condition     = [for e in google_cloud_run_v2_service.ledger["staging"].template[0].containers[0].env : e.value if e.name == "RISKGATE_ENV"] == ["staging"]
    error_message = "Staging Ledger must run with RISKGATE_ENV=staging."
  }

  assert {
    condition     = google_cloud_run_v2_service.ledger["production"].name == "riskgate-ledger" && google_cloud_run_v2_service.ledger["staging"].name == "riskgate-ledger-staging"
    error_message = "Service names must match .riskgate/config.yml defaults."
  }

  assert {
    condition     = google_cloud_run_v2_service.ledger["production"].invoker_iam_disabled && google_cloud_run_v2_service.ops.invoker_iam_disabled
    error_message = "Services must be publicly invokable."
  }

  assert {
    condition     = google_cloud_run_v2_service.ledger["production"].template[0].containers[0].startup_probe[0].http_get[0].path == "/health"
    error_message = "Startup probe must use /health."
  }

  assert {
    condition     = google_cloud_run_v2_service.ops.template[0].containers[0].command == null
    error_message = "riskgate-ops must not override the command while it runs the placeholder image."
  }

  assert {
    condition     = google_cloud_run_v2_service.ops.template[0].scaling[0].min_instance_count == 1
    error_message = "riskgate-ops keeps one warm instance by default."
  }

  assert {
    condition = {
      for e in google_cloud_run_v2_service.ops.template[0].containers[0].env : e.name => e.value if e.value != null
      } == {
      RISKGATE_ENV                 = "production"
      RISKGATE_STORE               = "firestore"
      RISKGATE_ALLOWED_PROJECT_IDS = "4242"
      RISKGATE_OIDC_AUDIENCE       = "riskgate"
      RISKGATE_GCP_PROJECT         = "riskgate-demo"
      RISKGATE_GCP_REGION          = "us-central1"
      RISKGATE_LEDGER_URL          = "https://riskgate-ledger-123456789012.us-central1.run.app"
      RISKGATE_MCP_ALLOWED_HOSTS   = "riskgate-ops-123456789012.us-central1.run.app"
    }
    error_message = "riskgate-ops plain env is wrong."
  }

  assert {
    condition = [
      for e in google_cloud_run_v2_service.ops.template[0].containers[0].env :
      e.value_source[0].secret_key_ref[0].secret if e.name == "RISKGATE_OPS_KEYS"
    ] == ["riskgate-ops-keys"]
    error_message = "RISKGATE_OPS_KEYS must come from Secret Manager."
  }

  assert {
    condition     = google_secret_manager_secret_iam_member.ops_keys_accessor.member == "serviceAccount:riskgate-ops@riskgate-demo.iam.gserviceaccount.com"
    error_message = "Only the ops service account reads the ops keys."
  }

  assert {
    condition = toset([for k, b in google_project_iam_member.sa_roles : k]) == toset([
      "runtime roles/datastore.user",
      "runtime roles/monitoring.viewer",
      "ops roles/monitoring.viewer",
      "ops roles/run.viewer",
      "deployer roles/monitoring.viewer",
      "deployer roles/run.viewer",
    ])
    error_message = "Project-level grants changed; keep them least privilege."
  }

  assert {
    condition = (
      google_cloud_run_v2_service_iam_member.deployer_ops_admin.role == "roles/run.admin" &&
      alltrue([for b in google_cloud_run_v2_service_iam_member.ops_ledger_developer : b.role == "roles/run.developer"]) &&
      length(google_cloud_run_v2_service_iam_member.ops_ledger_developer) == 2
    )
    error_message = "Cloud Run service-level grants are wrong."
  }

  assert {
    condition     = google_firestore_database.default.location_id == "us-central1" && google_firestore_database.default.type == "FIRESTORE_NATIVE"
    error_message = "Firestore must be the native (default) database in the region."
  }

  assert {
    condition     = output.urls_ops == "https://riskgate-ops-123456789012.us-central1.run.app"
    error_message = "urls_ops must be the deterministic ops URL."
  }

  assert {
    condition     = output.wif_audience == "https://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com"
    error_message = "wif_audience must be the provider's default audience."
  }

  assert {
    condition     = output.artifact_registry_url == "us-central1-docker.pkg.dev/riskgate-demo/riskgate"
    error_message = "artifact_registry_url is wrong."
  }

  assert {
    condition = yamldecode(output.config_yaml) == {
      gcp = {
        enabled                  = true
        project_id               = "riskgate-demo"
        project_number           = "123456789012"
        region                   = "us-central1"
        artifact_repo            = "riskgate"
        wif_provider             = "projects/123456789012/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com"
        deployer_service_account = "riskgate-deployer@riskgate-demo.iam.gserviceaccount.com"
      }
      services = {
        staging    = "riskgate-ledger-staging"
        production = "riskgate-ledger"
        ops        = "riskgate-ops"
      }
      urls = {
        ledger_staging    = "https://riskgate-ledger-staging-123456789012.us-central1.run.app"
        ledger_production = "https://riskgate-ledger-123456789012.us-central1.run.app"
        ops               = "https://riskgate-ops-123456789012.us-central1.run.app"
      }
      oidc = { audience = "riskgate" }
    }
    error_message = "config_yaml does not match the .riskgate/config.yml shape."
  }
}

run "namespace_and_audiences" {
  command = plan

  variables {
    gitlab_namespace_id     = "777"
    wif_allowed_audiences   = ["https://gitlab.com"]
    ops_extra_allowed_hosts = ["riskgate-ops-abc123-uc.a.run.app"]
  }

  assert {
    condition     = google_iam_workload_identity_pool_provider.gitlab_com.attribute_condition == "assertion.project_id == \"4242\" && assertion.namespace_id == \"777\""
    error_message = "Namespace pin must be ANDed into the WIF condition."
  }

  assert {
    condition     = google_iam_workload_identity_pool_provider.gitlab_com.oidc[0].allowed_audiences == tolist(["https://gitlab.com"])
    error_message = "Custom audiences must be passed to the provider."
  }

  assert {
    condition     = output.wif_audience == "https://gitlab.com"
    error_message = "wif_audience must follow wif_allowed_audiences."
  }

  assert {
    condition = [
      for e in google_cloud_run_v2_service.ops.template[0].containers[0].env : e.value if e.name == "RISKGATE_MCP_ALLOWED_HOSTS"
    ] == ["riskgate-ops-123456789012.us-central1.run.app,riskgate-ops-abc123-uc.a.run.app"]
    error_message = "Extra hosts must be appended to RISKGATE_MCP_ALLOWED_HOSTS."
  }
}

run "ops_on_real_image" {
  command = plan

  variables {
    ops_image         = "us-central1-docker.pkg.dev/riskgate-demo/riskgate/riskgate@sha256:0123"
    ops_min_instances = 0
    region            = "europe-west1"
  }

  assert {
    condition     = google_cloud_run_v2_service.ops.template[0].containers[0].command == tolist(["riskgate-ops", "serve-mcp"])
    error_message = "riskgate-ops must run 'riskgate-ops serve-mcp' on a real image."
  }

  assert {
    condition     = google_cloud_run_v2_service.ops.template[0].containers[0].image == "us-central1-docker.pkg.dev/riskgate-demo/riskgate/riskgate@sha256:0123"
    error_message = "ops_image must pin the riskgate-ops image."
  }

  assert {
    condition     = google_cloud_run_v2_service.ops.template[0].scaling[0].min_instance_count == 0
    error_message = "ops_min_instances must be honoured."
  }

  assert {
    condition     = output.urls_ledger_staging == "https://riskgate-ledger-staging-123456789012.europe-west1.run.app"
    error_message = "URLs must follow the region."
  }

  assert {
    condition     = google_firestore_database.default.location_id == "europe-west1"
    error_message = "Firestore follows the region unless firestore_location is set."
  }
}

run "rejects_project_path" {
  command = plan

  variables {
    gitlab_project_id = "gitlab-ai-hackathon/transcend-october-2026/1/showcase"
  }

  expect_failures = [var.gitlab_project_id]
}

run "rejects_url_in_extra_hosts" {
  command = plan

  variables {
    ops_extra_allowed_hosts = ["https://riskgate-ops.example.com/mcp"]
  }

  expect_failures = [var.ops_extra_allowed_hosts]
}
