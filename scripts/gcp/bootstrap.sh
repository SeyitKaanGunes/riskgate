#!/usr/bin/env bash
# RiskGate Google Cloud bootstrap. Idempotent: every step checks before it changes anything,
# so re-running it is safe (and is how riskgate-ops moves onto the real image later).
#
# It runs inside the google/cloud-sdk image, so no local gcloud or OpenTofu is needed:
#
#   docker run --rm -it \
#     -v "$PWD":/workspace -w /workspace \
#     -v riskgate-gcloud:/root/.config/gcloud \
#     -v riskgate-tools:/opt/riskgate \
#     google/cloud-sdk:586.0.0-slim \
#     bash scripts/gcp/bootstrap.sh --project <gcp-project-id> --gitlab-project-id <numeric-id>
#
# The named volumes keep the gcloud login and the OpenTofu binary between runs.
# On Windows, scripts/gcp/bootstrap.ps1 runs the same command. See infra/README.md.
set -euo pipefail

readonly TOFU_VERSION="1.12.6"
readonly TOFU_SHA256_AMD64="50a6106fa4de523d09c87af85f3db1dd47535fc005727fdca6852146476b88ec"
readonly TOFU_SHA256_ARM64="9bd0228a81bcd0c88f7045c74378f45a815779f19897191dff7d9efba9976b9e"
readonly STATE_PREFIX="riskgate"
readonly EXIT_USAGE=2
readonly EXIT_BILLING=3

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TF_DIR="$(cd "$SCRIPT_DIR/../../infra/terraform" && pwd)"
TOOLS_DIR="${RISKGATE_TOOLS_DIR:-/opt/riskgate}"

PROJECT_ID="${RISKGATE_GCP_PROJECT:-}"
GITLAB_PROJECT_ID="${RISKGATE_GITLAB_PROJECT_ID:-}"
GITLAB_NAMESPACE_ID="${RISKGATE_GITLAB_NAMESPACE_ID:-}"
REGION="${RISKGATE_GCP_REGION:-us-central1}"
STATE_BUCKET=""
IMAGE=""
OPS_IMAGE=""
CREATE_PROJECT=0
ASSUME_YES=0
MODE="apply" # apply | plan | destroy

TOFU=""
PLAN_FILE=""
WORK_DIR=""
VAR_ARGS=()

usage() {
  cat <<'EOF'
Usage: bootstrap.sh --project ID --gitlab-project-id N [options]

Provisions RiskGate on Google Cloud with OpenTofu (state in gs://<project>-riskgate-tfstate).

Required (flag or environment variable):
  --project ID               Google Cloud project ID            (RISKGATE_GCP_PROJECT)
  --gitlab-project-id N      numeric GitLab project ID          (RISKGATE_GITLAB_PROJECT_ID)

Options:
  --gitlab-namespace-id N    also pin the project's numeric group ID in the WIF condition
                                                                (RISKGATE_GITLAB_NAMESPACE_ID)
  --region REGION            default us-central1                (RISKGATE_GCP_REGION)
  --create-project           create the project if it does not exist
  --state-bucket NAME        state bucket (default <project>-riskgate-tfstate)
  --image IMAGE              initial Ledger image (default: Cloud Run placeholder)
  --ops-image IMAGE          pin the riskgate-ops image (default: the production Ledger's image)
  --plan-only                stop after showing the plan
  --destroy                  plan and apply a destroy of everything OpenTofu manages
  --yes                      apply without asking for confirmation
  -h, --help                 show this help

Pass the same flags on every run: OpenTofu reconciles to exactly what you pass.
EOF
}

log() { printf '\n==> %s\n' "$*" >&2; }
note() { printf '    %s\n' "$*" >&2; }
die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}
usage_error() {
  printf 'ERROR: %s\n\n' "$*" >&2
  usage >&2
  exit "$EXIT_USAGE"
}

cleanup() {
  if [ -n "$PLAN_FILE" ]; then rm -f "$PLAN_FILE"; fi
  if [ -n "$WORK_DIR" ]; then rm -rf "$WORK_DIR"; fi
}
trap cleanup EXIT

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --project | --gitlab-project-id | --gitlab-namespace-id | --region | --state-bucket | --image | --ops-image)
        if [ "$#" -lt 2 ] || [ -z "$2" ]; then usage_error "$1 needs a value"; fi
        case "$1" in
          --project) PROJECT_ID="$2" ;;
          --gitlab-project-id) GITLAB_PROJECT_ID="$2" ;;
          --gitlab-namespace-id) GITLAB_NAMESPACE_ID="$2" ;;
          --region) REGION="$2" ;;
          --state-bucket) STATE_BUCKET="$2" ;;
          --image) IMAGE="$2" ;;
          --ops-image) OPS_IMAGE="$2" ;;
        esac
        shift 2
        ;;
      --plan-only | --destroy)
        if [ "$MODE" != "apply" ]; then usage_error "--plan-only and --destroy cannot be combined"; fi
        if [ "$1" = "--plan-only" ]; then MODE="plan"; else MODE="destroy"; fi
        shift
        ;;
      --create-project) CREATE_PROJECT=1 && shift ;;
      --yes) ASSUME_YES=1 && shift ;;
      -h | --help)
        usage
        exit 0
        ;;
      *) usage_error "unknown argument: $1" ;;
    esac
  done
}

validate_args() {
  [ -n "$PROJECT_ID" ] || usage_error "--project is required"
  [ -n "$GITLAB_PROJECT_ID" ] || usage_error "--gitlab-project-id is required"
  [[ "$PROJECT_ID" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]] ||
    usage_error "invalid project ID '$PROJECT_ID' (6-30 chars: lowercase letters, digits, hyphens)"
  [[ "$GITLAB_PROJECT_ID" =~ ^[1-9][0-9]*$ ]] ||
    usage_error "--gitlab-project-id must be numeric (shown on the GitLab project overview page), not a path"
  if [ -n "$GITLAB_NAMESPACE_ID" ] && ! [[ "$GITLAB_NAMESPACE_ID" =~ ^[1-9][0-9]*$ ]]; then
    usage_error "--gitlab-namespace-id must be numeric"
  fi
  [[ "$REGION" =~ ^[a-z]+-[a-z]+[0-9]+$ ]] || usage_error "invalid region '$REGION'"
  STATE_BUCKET="${STATE_BUCKET:-$PROJECT_ID-riskgate-tfstate}"

  VAR_ARGS=(-var "project_id=$PROJECT_ID" -var "region=$REGION" -var "gitlab_project_id=$GITLAB_PROJECT_ID")
  if [ -n "$GITLAB_NAMESPACE_ID" ]; then VAR_ARGS+=(-var "gitlab_namespace_id=$GITLAB_NAMESPACE_ID"); fi
  if [ -n "$IMAGE" ]; then VAR_ARGS+=(-var "image=$IMAGE"); fi
  if [ -n "$OPS_IMAGE" ]; then VAR_ARGS+=(-var "ops_image=$OPS_IMAGE"); fi
}

require_tools() {
  local tool
  for tool in gcloud curl sha256sum tar python3; do
    command -v "$tool" >/dev/null 2>&1 || die "'$tool' not found. Run this script inside google/cloud-sdk (see infra/README.md)."
  done
  [ "$(uname -s)" = "Linux" ] || die "Run this script inside the google/cloud-sdk container (see infra/README.md)."
  mkdir -p "$TOOLS_DIR" || die "Cannot create $TOOLS_DIR; set RISKGATE_TOOLS_DIR to a writable directory."
}

active_account() {
  { gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null || true; } | sed -n 1p
}

ensure_login() {
  local account
  account="$(active_account)"
  if [ -z "$account" ]; then
    [ -t 0 ] || die "No gcloud login yet and no terminal for the interactive login: run docker with -it."
    log "Signing in to Google Cloud: open the URL, approve, and paste the code back here"
    gcloud auth login --no-launch-browser
    account="$(active_account)"
    [ -n "$account" ] || die "gcloud login did not complete."
  fi
  log "Using Google account $account"
  # Everything after the login must run unattended.
  export CLOUDSDK_CORE_DISABLE_PROMPTS=1
}

ensure_project() {
  local state
  state="$(gcloud projects describe "$PROJECT_ID" --format='value(lifecycleState)' 2>/dev/null || true)"
  case "$state" in
    ACTIVE) log "Project $PROJECT_ID exists" ;;
    "")
      if [ "$CREATE_PROJECT" != 1 ] || [ "$MODE" = "destroy" ]; then
        die "Project $PROJECT_ID was not found or you cannot access it. Create it in the console or pass --create-project."
      fi
      log "Creating project $PROJECT_ID"
      gcloud projects create "$PROJECT_ID" --name="RiskGate"
      ;;
    *) die "Project $PROJECT_ID is $state. Restore it with: gcloud projects undelete $PROJECT_ID" ;;
  esac
  export CLOUDSDK_CORE_PROJECT="$PROJECT_ID"
}

enable_apis() {
  log "Enabling APIs: $*"
  gcloud services enable "$@" --project="$PROJECT_ID"
}

check_billing() {
  local enabled
  if ! enabled="$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingEnabled)' 2>/dev/null)"; then
    note "Could not read the billing status (missing billing permissions?); continuing."
    return 0
  fi
  if [ "${enabled,,}" = "true" ]; then
    log "Billing is enabled"
    return 0
  fi
  cat >&2 <<EOF

Billing is not enabled for $PROJECT_ID. Cloud Run, Artifact Registry, Firestore and Secret Manager
need a billing account (new accounts get a \$300 free-trial credit; see infra/README.md for costs).
Link one, then re-run this script:
  Console: https://console.cloud.google.com/billing/linkedaccount?project=$PROJECT_ID
  CLI:     gcloud billing accounts list
           gcloud billing projects link $PROJECT_ID --billing-account=XXXXXX-XXXXXX-XXXXXX
EOF
  exit "$EXIT_BILLING"
}

# The APIs OpenTofu manages (local.apis), enabled up front so the first apply does not race
# API propagation.
terraform_apis() {
  grep -oE '"[a-z0-9]+\.googleapis\.com"' "$TF_DIR/main.tf" | tr -d '"' | sort -u
}

ensure_state_bucket() {
  local uri="gs://$STATE_BUCKET"
  if gcloud storage buckets describe "$uri" --format='value(name)' >/dev/null 2>&1; then
    log "State bucket $uri exists"
  else
    log "Creating state bucket $uri"
    gcloud storage buckets create "$uri" --project="$PROJECT_ID" --location="$REGION" \
      --uniform-bucket-level-access --public-access-prevention ||
      die "Could not create $uri. Bucket names are global: pass --state-bucket <unique-name>."
  fi
  gcloud storage buckets update "$uri" --versioning >/dev/null
}

install_tofu() {
  local arch sha url dir
  case "$(uname -m)" in
    x86_64 | amd64) arch="amd64" sha="$TOFU_SHA256_AMD64" ;;
    aarch64 | arm64) arch="arm64" sha="$TOFU_SHA256_ARM64" ;;
    *) die "Unsupported CPU architecture: $(uname -m)" ;;
  esac
  dir="$TOOLS_DIR/tofu-$TOFU_VERSION"
  TOFU="$dir/tofu"
  if [ -x "$TOFU" ]; then
    return 0
  fi
  log "Installing OpenTofu $TOFU_VERSION ($arch)"
  url="https://github.com/opentofu/opentofu/releases/download/v${TOFU_VERSION}/tofu_${TOFU_VERSION}_linux_${arch}.tar.gz"
  WORK_DIR="$(mktemp -d)"
  curl -fsSL --retry 3 -o "$WORK_DIR/tofu.tar.gz" "$url"
  printf '%s  %s\n' "$sha" "$WORK_DIR/tofu.tar.gz" | sha256sum --check --quiet - ||
    die "Checksum mismatch for $url"
  tar -xzf "$WORK_DIR/tofu.tar.gz" -C "$WORK_DIR" tofu
  mkdir -p "$dir"
  install -m 0755 "$WORK_DIR/tofu" "$TOFU"
}

# Runs tofu in infra/terraform with a fresh short-lived access token of the signed-in user.
# The token only lives in this command's environment and is never printed.
tf() {
  local token
  token="$(gcloud auth print-access-token)" || die "Could not get an access token; run 'gcloud auth login'."
  GOOGLE_OAUTH_ACCESS_TOKEN="$token" "$TOFU" -chdir="$TF_DIR" "$@"
}

tofu_init() {
  export TF_DATA_DIR="$TOOLS_DIR/tofu-data/$PROJECT_ID"
  export TF_PLUGIN_CACHE_DIR="$TOOLS_DIR/plugin-cache"
  export TF_INPUT=0
  mkdir -p "$TF_DATA_DIR" "$TF_PLUGIN_CACHE_DIR"
  log "Initialising OpenTofu (state: gs://$STATE_BUCKET/$STATE_PREFIX)"
  tf init -input=false -reconfigure \
    -backend-config="bucket=$STATE_BUCKET" -backend-config="prefix=$STATE_PREFIX"
}

# Resources that outlive a destroy (Firestore is abandoned, WIF pools are soft-deleted for
# 30 days) or were made by hand would make the create fail with 409, so adopt them instead.
adopt_existing() {
  local addrs pool provider
  local pool_name="projects/$PROJECT_ID/locations/global/workloadIdentityPools/gitlab"
  addrs="$(tf state list 2>/dev/null || true)"

  if ! grep -qxF 'google_firestore_database.default' <<<"$addrs" &&
    gcloud firestore databases describe --database='(default)' --format='value(name)' >/dev/null 2>&1; then
    log "Adopting the existing Firestore (default) database"
    tf import -input=false "${VAR_ARGS[@]}" google_firestore_database.default "projects/$PROJECT_ID/databases/(default)"
  fi

  pool="$(gcloud iam workload-identity-pools describe gitlab --location=global --format='value(state)' 2>/dev/null || true)"
  [ -n "$pool" ] || return 0
  if [ "$pool" = "DELETED" ]; then
    log "Restoring the soft-deleted workload identity pool 'gitlab'"
    gcloud iam workload-identity-pools undelete gitlab --location=global >/dev/null
  fi
  if ! grep -qxF 'google_iam_workload_identity_pool.gitlab' <<<"$addrs"; then
    log "Adopting the existing workload identity pool 'gitlab'"
    tf import -input=false "${VAR_ARGS[@]}" google_iam_workload_identity_pool.gitlab "$pool_name"
  fi

  provider="$(gcloud iam workload-identity-pools providers describe gitlab-com --workload-identity-pool=gitlab \
    --location=global --format='value(state)' 2>/dev/null || true)"
  [ -n "$provider" ] || return 0
  if [ "$provider" = "DELETED" ]; then
    log "Restoring the soft-deleted workload identity provider 'gitlab-com'"
    gcloud iam workload-identity-pools providers undelete gitlab-com --workload-identity-pool=gitlab \
      --location=global >/dev/null
  fi
  if ! grep -qxF 'google_iam_workload_identity_pool_provider.gitlab_com' <<<"$addrs"; then
    log "Adopting the existing workload identity provider 'gitlab-com'"
    tf import -input=false "${VAR_ARGS[@]}" google_iam_workload_identity_pool_provider.gitlab_com "$pool_name/providers/gitlab-com"
  fi
}

confirm() {
  local answer
  if [ "$ASSUME_YES" = 1 ]; then return 0; fi
  [ -t 0 ] || die "No terminal to confirm on: run docker with -it, or pass --yes."
  read -r -p "$1 Type 'yes' to continue: " answer
  [ "$answer" = "yes" ] || die "Aborted; nothing was applied."
}

# Returns 0 when the plan has changes, 1 when there is nothing to do.
plan() {
  local rc=0
  local mode_args=()
  if [ "$MODE" = "destroy" ]; then mode_args=(-destroy); fi
  PLAN_FILE="$TOOLS_DIR/riskgate-$PROJECT_ID.tfplan"
  log "Planning"
  tf plan -input=false -detailed-exitcode -out="$PLAN_FILE" "${mode_args[@]}" "${VAR_ARGS[@]}" || rc=$?
  case "$rc" in
    0) return 1 ;;
    2) return 0 ;;
    *) die "tofu plan failed (exit $rc)." ;;
  esac
}

apply() {
  local action="Apply this plan to project $PROJECT_ID?"
  if [ "$MODE" = "destroy" ]; then action="DESTROY the RiskGate resources in project $PROJECT_ID?"; fi
  confirm "$action"
  log "Applying"
  tf apply -input=false "$PLAN_FILE" ||
    die "tofu apply failed. Fix the cause above and re-run; completed steps are kept."
}

output_value() {
  python3 -c 'import json, sys
value = json.load(sys.stdin)[sys.argv[1]]["value"]
print(str(value).lower() if isinstance(value, bool) else value)' "$1" <<<"$2"
}

print_summary() {
  local outputs
  outputs="$(tf output -json)"
  log "Paste this over the gcp, services, urls and oidc sections of .riskgate/config.yml:"
  printf '\n%s\n' "$(output_value config_yaml "$outputs")"
  log "Next steps"
  note "Commit config.yml, then set the CI/CD variable RISKGATE_GCP_ENABLED=true"
  note "(pipeline rules are evaluated before any job can read config.yml)."
  note "id_tokens audience for GitLab jobs that federate into Google Cloud:"
  note "  $(output_value wif_audience "$outputs")"
  note "riskgate-ops keys for IDE MCP clients live in Secret Manager (never commit them):"
  note "  gcloud secrets versions access latest --secret=$(output_value ops_keys_secret "$outputs") --project=$PROJECT_ID"
  if [ "$(output_value ops_runs_placeholder "$outputs")" = "true" ]; then
    note "riskgate-ops still runs the placeholder image. Re-run this script after CI's first"
    note "production deploy to move it onto the RiskGate image."
  fi
}

print_destroy_notes() {
  log "Destroyed. Left in place on purpose:"
  note "Firestore (default) database (Ledger history): gcloud firestore databases delete --database='(default)' --project=$PROJECT_ID"
  note "State bucket: gcloud storage rm --recursive gs://$STATE_BUCKET"
  note "Enabled APIs, and the WIF pool in its 30-day soft-delete window (a re-run of this script restores it)."
  note "To remove everything at once: gcloud projects delete $PROJECT_ID"
}

main() {
  parse_args "$@"
  validate_args
  require_tools
  ensure_login
  ensure_project
  enable_apis serviceusage.googleapis.com cloudresourcemanager.googleapis.com cloudbilling.googleapis.com
  check_billing
  # shellcheck disable=SC2046 # one API name per word
  enable_apis storage.googleapis.com $(terraform_apis)
  ensure_state_bucket
  install_tofu
  tofu_init
  if [ "$MODE" != "destroy" ]; then adopt_existing; fi

  if plan; then
    if [ "$MODE" = "plan" ]; then
      log "Plan only: nothing applied."
      return 0
    fi
    apply
  else
    log "No changes: the infrastructure already matches the configuration."
  fi

  if [ "$MODE" = "destroy" ]; then print_destroy_notes; else print_summary; fi
}

main "$@"
