locals {
  common_env = {
    RISKGATE_STORE               = "firestore"
    RISKGATE_ALLOWED_PROJECT_IDS = var.gitlab_project_id
    RISKGATE_OIDC_AUDIENCE       = var.oidc_audience
    RISKGATE_GCP_PROJECT         = var.project_id
    RISKGATE_GCP_REGION          = var.region
  }

  # riskgate-ops follows the production Ledger image unless pinned. While that is still the
  # placeholder (before CI's first production deploy) the riskgate-ops command cannot run.
  ops_image            = var.ops_image != "" ? var.ops_image : google_cloud_run_v2_service.ledger["production"].template[0].containers[0].image
  ops_runs_placeholder = startswith(local.ops_image, local.placeholder_image)

  # The MCP server rejects unknown Host headers (HTTP 421). The legacy <hash>.a.run.app hostname
  # cannot be derived before the service exists; add it via ops_extra_allowed_hosts if clients use it.
  ops_allowed_hosts = distinct(concat([trimprefix(local.service_urls.ops, "https://")], var.ops_extra_allowed_hosts))

  ops_env = merge(local.common_env, {
    RISKGATE_ENV               = "production"
    RISKGATE_LEDGER_URL        = local.service_urls.production
    RISKGATE_MCP_ALLOWED_HOSTS = join(",", local.ops_allowed_hosts)
  })
}

resource "google_cloud_run_v2_service" "ledger" {
  for_each = local.ledger_services

  name                 = each.value
  location             = var.region
  ingress              = "INGRESS_TRAFFIC_ALL"
  invoker_iam_disabled = true # public dashboard; writes are authenticated by the app
  deletion_protection  = false
  labels               = { component = "ledger", env = each.key }

  template {
    service_account                  = google_service_account.runtime.email
    max_instance_request_concurrency = 80
    timeout                          = "30s"

    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }

    containers {
      image = var.image

      ports {
        container_port = 8080
      }

      dynamic "env" {
        for_each = merge(local.common_env, {
          RISKGATE_ENV               = each.key
          RISKGATE_GITLAB_PROJECT_ID = var.gitlab_project_id
        })
        content {
          name  = env.key
          value = env.value
        }
      }

      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true # request-based billing, so the free tier applies
        startup_cpu_boost = true
      }

      startup_probe {
        http_get {
          path = "/health"
        }
        period_seconds    = 3
        timeout_seconds   = 3
        failure_threshold = 20
      }

      liveness_probe {
        http_get {
          path = "/health"
        }
        period_seconds    = 30
        timeout_seconds   = 5
        failure_threshold = 3
      }
    }
  }

  # Terraform owns the service shell; CI owns revisions. Deploys change the image, traffic,
  # revision names and per-revision env (RISKGATE_VERSION, the demo RISKGATE_FAULT_RATE), and
  # gcloud adds client metadata. Env is therefore seeded at creation only (see infra/README.md).
  lifecycle {
    ignore_changes = [
      client,
      client_version,
      traffic,
      template[0].revision,
      template[0].labels,
      template[0].annotations,
      template[0].containers[0].image,
      template[0].containers[0].env,
    ]
  }

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.sa_roles,
  ]
}

resource "google_cloud_run_v2_service" "ops" {
  name                 = local.ops_service
  location             = var.region
  ingress              = "INGRESS_TRAFFIC_ALL"
  invoker_iam_disabled = true # GitLab clients cannot mint Google ID tokens; the app checks bearer tokens
  deletion_protection  = false
  labels               = { component = "ops", env = "production" }

  template {
    service_account                  = google_service_account.ops.email
    max_instance_request_concurrency = 40
    timeout                          = "300s" # rollbacks wait for a Cloud Run operation

    scaling {
      min_instance_count = var.ops_min_instances
      max_instance_count = 2
    }

    containers {
      image   = local.ops_image
      command = local.ops_runs_placeholder ? null : ["riskgate-ops", "serve-mcp"]

      ports {
        container_port = 8080
      }

      dynamic "env" {
        for_each = local.ops_env
        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name = "RISKGATE_OPS_KEYS"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.ops_keys.secret_id
            version = "latest"
          }
        }
      }

      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true
        startup_cpu_boost = true
      }

      startup_probe {
        http_get {
          path = "/health"
        }
        period_seconds    = 3
        timeout_seconds   = 3
        failure_threshold = 20
      }

      liveness_probe {
        http_get {
          path = "/health"
        }
        period_seconds    = 30
        timeout_seconds   = 5
        failure_threshold = 3
      }
    }
  }

  # CI does not roll riskgate-ops out, so Terraform owns its image, env and revisions; only the
  # metadata gcloud adds on manual updates is ignored.
  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].labels,
      template[0].annotations,
    ]
  }

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.sa_roles,
    google_secret_manager_secret_version.ops_keys_initial,
    google_secret_manager_secret_iam_member.ops_keys_accessor,
  ]
}
