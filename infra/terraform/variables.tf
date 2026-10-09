variable "project_id" {
  description = "Google Cloud project ID that hosts RiskGate."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "project_id must be a valid Google Cloud project ID (6-30 chars, lowercase letters, digits, hyphens)."
  }
}

variable "region" {
  description = "Region for Cloud Run, Artifact Registry and (by default) Firestore. us-central1 is Tier 1, so the Cloud Run free tier applies."
  type        = string
  default     = "us-central1"
}

variable "gitlab_project_id" {
  description = "Numeric ID of the GitLab project whose CI ID tokens are trusted (WIF condition and RISKGATE_ALLOWED_PROJECT_IDS)."
  type        = string

  validation {
    condition     = can(regex("^[1-9][0-9]*$", var.gitlab_project_id))
    error_message = "gitlab_project_id must be the numeric project ID (Settings > General, or the project overview page), not a path."
  }
}

variable "gitlab_namespace_id" {
  description = "Optional numeric ID of the project's parent group. When set, WIF also requires assertion.namespace_id to match."
  type        = string
  default     = ""

  validation {
    condition     = var.gitlab_namespace_id == "" || can(regex("^[1-9][0-9]*$", var.gitlab_namespace_id))
    error_message = "gitlab_namespace_id must be empty or a numeric group ID."
  }
}

variable "image" {
  description = "Image the Ledger services are created with. CI deploys the real image afterwards, and Terraform ignores later image changes."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
}

variable "ops_image" {
  description = "Image for riskgate-ops. Empty means: use the image currently deployed to the production Ledger (re-apply after CI's first production deploy)."
  type        = string
  default     = ""
}

variable "ops_min_instances" {
  description = "Minimum instances of riskgate-ops. 1 avoids cold starts for MCP clients (GitLab waits only ~30 s); 0 makes it free when idle."
  type        = number
  default     = 1

  validation {
    condition     = var.ops_min_instances >= 0 && var.ops_min_instances <= 2
    error_message = "ops_min_instances must be between 0 and 2."
  }
}

variable "ops_keys_secret_value" {
  description = <<-EOT
    Initial RISKGATE_OPS_KEYS value ("name:scope:secret" entries, comma-separated; scope reader or operator).
    Written once through a write-only attribute, so it never lands in state or plan files.
    Leave null to generate one reader and one operator key. Rotate later out of band with
    "gcloud secrets versions add riskgate-ops-keys".
  EOT
  type        = string
  default     = null
  sensitive   = true
  ephemeral   = true
}

variable "ops_extra_allowed_hosts" {
  description = "Extra Host headers riskgate-ops accepts, e.g. its legacy <hash>.a.run.app hostname. The deterministic hostname is always allowed."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for h in var.ops_extra_allowed_hosts : can(regex("^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9*]+)?$", h))])
    error_message = "ops_extra_allowed_hosts entries must be bare hostnames (optionally with :port), without a scheme or path."
  }
}

variable "oidc_audience" {
  description = "Audience of the GitLab ID tokens (RISKGATE_ID_TOKEN) that the Ledger and riskgate-ops accept."
  type        = string
  default     = "riskgate"
}

variable "wif_allowed_audiences" {
  description = "Audiences the WIF provider accepts. Empty keeps Google's default: https://iam.googleapis.com/<provider resource name> (see the wif_audience output)."
  type        = list(string)
  default     = []
}

variable "firestore_location" {
  description = "Firestore (default) database location. Null uses var.region."
  type        = string
  default     = null
}
