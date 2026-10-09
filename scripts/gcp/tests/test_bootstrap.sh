#!/usr/bin/env bash
# Offline tests for scripts/gcp/bootstrap.sh: gcloud, tofu and curl are replaced by stubs that log
# their calls, so no Google account, network or OpenTofu download is needed. Linux only (the script
# refuses to run elsewhere); run it in the same image the bootstrap uses:
#
#   docker run --rm -v "$PWD":/workspace -w /workspace google/cloud-sdk:586.0.0-slim \
#     bash scripts/gcp/tests/test_bootstrap.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
BOOTSTRAP="$REPO_ROOT/scripts/gcp/bootstrap.sh"
FAKE_TOKEN="ya29.fake-token-that-must-never-be-printed"
PASSED=0
FAILED=0
SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT
SANDBOX=""
OUT=""
RC=0

write_stubs() {
  local bin="$1"
  mkdir -p "$bin"

  cat >"$bin/gcloud" <<'EOF'
#!/usr/bin/env bash
printf 'gcloud %s\n' "$*" >>"$STUB_LOG"
present() { [ -n "$1" ] || exit 1; printf '%s\n' "$1"; }
case "$*" in
  "auth list"*) printf '%s\n' "${STUB_ACCOUNT-dev@example.com}" ;;
  "auth print-access-token"*) printf '%s\n' "$STUB_TOKEN" ;;
  "projects describe"*) present "${STUB_PROJECT_STATE-ACTIVE}" ;;
  "billing projects describe"*) printf '%s\n' "${STUB_BILLING:-True}" ;;
  "storage buckets describe"*) [ "${STUB_BUCKET_EXISTS:-0}" = 1 ] ;;
  "firestore databases describe"*) [ "${STUB_FIRESTORE_EXISTS:-0}" = 1 ] ;;
  "iam workload-identity-pools describe"*) present "${STUB_POOL_STATE:-}" ;;
  "iam workload-identity-pools providers describe"*) present "${STUB_PROVIDER_STATE:-}" ;;
  "projects create"* | "services enable"* | "storage buckets create"* | "storage buckets update"*) ;;
  "iam workload-identity-pools undelete"* | "iam workload-identity-pools providers undelete"*) ;;
  *) printf 'unexpected gcloud call: %s\n' "$*" >&2; exit 99 ;;
esac
EOF

  cat >"$bin/tofu" <<'EOF'
#!/usr/bin/env bash
printf 'tofu %s\n' "$*" >>"$STUB_LOG"
[ "${GOOGLE_OAUTH_ACCESS_TOKEN:-}" = "$STUB_TOKEN" ] || { echo "tofu: missing access token" >&2; exit 98; }
case "$2" in
  init | import | apply) ;;
  state) printf '%s\n' ${STUB_STATE_ADDRS:-} ;;
  plan)
    for arg in "$@"; do case "$arg" in -out=*) : >"${arg#-out=}" ;; esac; done
    exit "${STUB_PLAN_RC:-2}"
    ;;
  output)
    cat <<'JSON'
{"config_yaml": {"value": "gcp:\n  enabled: true\n  project_id: \"riskgate-demo\"\n"},
 "wif_audience": {"value": "https://iam.googleapis.com/projects/1/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com"},
 "ops_keys_secret": {"value": "riskgate-ops-keys"},
 "ops_runs_placeholder": {"value": true}}
JSON
    ;;
  *) echo "unexpected tofu call: $*" >&2; exit 99 ;;
esac
EOF

  # Serves a tarball whose checksum cannot match the pinned one.
  cat >"$bin/curl" <<'EOF'
#!/usr/bin/env bash
printf 'curl %s\n' "$*" >>"$STUB_LOG"
while [ "$#" -gt 0 ]; do
  if [ "$1" = "-o" ]; then printf 'not a real tarball' >"$2"; fi
  shift
done
EOF
  chmod +x "$bin/gcloud" "$bin/tofu" "$bin/curl"
}

# Runs bootstrap.sh in a fresh sandbox. Extra environment comes as NAME=VALUE words before "--".
run_bootstrap() {
  local env_args=()
  while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do
    env_args+=("$1")
    shift
  done
  shift

  SANDBOX="$(mktemp -d -p "$SCRATCH")"
  write_stubs "$SANDBOX/bin"
  mkdir -p "$SANDBOX/tools/tofu-1.12.6"
  if [ "${INSTALL_TOFU:-1}" = 1 ]; then cp "$SANDBOX/bin/tofu" "$SANDBOX/tools/tofu-1.12.6/tofu"; fi
  rm "$SANDBOX/bin/tofu"
  : >"$SANDBOX/calls.log"

  RC=0
  OUT="$(env PATH="$SANDBOX/bin:$PATH" RISKGATE_TOOLS_DIR="$SANDBOX/tools" STUB_LOG="$SANDBOX/calls.log" \
    STUB_TOKEN="$FAKE_TOKEN" "${env_args[@]}" bash "$BOOTSTRAP" "$@" 2>&1 </dev/null)" || RC=$?
}

calls() { cat "$SANDBOX/calls.log"; }

check() {
  local description="$1"
  shift
  if "$@"; then
    PASSED=$((PASSED + 1))
  else
    FAILED=$((FAILED + 1))
    printf 'FAIL: %s\n--- output (exit %s)\n%s\n--- calls\n%s\n---\n' "$description" "$RC" "$OUT" "$(calls)" >&2
  fi
}

exit_is() { [ "$RC" = "$1" ]; }
output_has() { grep -qF -- "$1" <<<"$OUT"; }
called() { grep -qE -- "$1" "$SANDBOX/calls.log"; }
not_called() { ! called "$1"; }
token_hidden() { ! grep -qF "$FAKE_TOKEN" <<<"$OUT"; }

readonly REQUIRED=(--project riskgate-demo --gitlab-project-id 4242 --yes)

test_usage_errors() {
  run_bootstrap -- --gitlab-project-id 4242
  check "missing --project is a usage error" exit_is 2
  run_bootstrap -- --project riskgate-demo --gitlab-project-id group/project
  check "a project path instead of an id is rejected" exit_is 2
  run_bootstrap -- "${REQUIRED[@]}" --plan-only --destroy
  check "--plan-only and --destroy are exclusive" exit_is 2
  run_bootstrap -- "${REQUIRED[@]}" --region
  check "a flag without its value is rejected" exit_is 2
}

test_fresh_project() {
  run_bootstrap -- "${REQUIRED[@]}" --gitlab-namespace-id 777
  check "fresh run succeeds" exit_is 0
  check "state bucket is created with uniform access and no public access" \
    called 'gcloud storage buckets create gs://riskgate-demo-riskgate-tfstate .*--location=us-central1 --uniform-bucket-level-access --public-access-prevention'
  check "bucket versioning is enforced" called 'gcloud storage buckets update gs://riskgate-demo-riskgate-tfstate --versioning'
  check "every API OpenTofu manages is enabled first" called 'gcloud services enable storage.googleapis.com artifactregistry.googleapis.com .*sts.googleapis.com'
  check "backend is configured with the bucket" called 'tofu -chdir=.* init -input=false -reconfigure -backend-config=bucket=riskgate-demo-riskgate-tfstate -backend-config=prefix=riskgate'
  check "plan gets the variables" called 'tofu .* plan .*-var project_id=riskgate-demo -var region=us-central1 -var gitlab_project_id=4242 -var gitlab_namespace_id=777'
  check "the saved plan is applied" called 'tofu .* apply -input=false .*/riskgate-riskgate-demo.tfplan'
  check "nothing is imported on a fresh project" not_called 'tofu .* import'
  check "config snippet is printed" output_has 'project_id: "riskgate-demo"'
  check "ops keys are referenced, not printed" output_has 'gcloud secrets versions access latest --secret=riskgate-ops-keys'
  check "placeholder hint is printed" output_has "Re-run this script after CI's first"
  check "the access token never reaches the output" token_hidden
}

test_rerun_is_noop() {
  run_bootstrap STUB_BUCKET_EXISTS=1 STUB_PLAN_RC=0 -- "${REQUIRED[@]}"
  check "re-run succeeds" exit_is 0
  check "existing bucket is not re-created" not_called 'gcloud storage buckets create'
  check "no-change plan is not applied" not_called 'tofu .* apply'
  check "no-change run says so" output_has 'No changes'
}

test_adopts_leftovers() {
  run_bootstrap STUB_BUCKET_EXISTS=1 STUB_FIRESTORE_EXISTS=1 STUB_POOL_STATE=DELETED STUB_PROVIDER_STATE=DELETED -- "${REQUIRED[@]}"
  check "run with leftovers succeeds" exit_is 0
  check "abandoned Firestore database is imported" \
    called 'tofu .* import .*google_firestore_database.default projects/riskgate-demo/databases/\(default\)'
  check "soft-deleted pool is restored" called 'gcloud iam workload-identity-pools undelete gitlab --location=global'
  check "soft-deleted provider is restored" called 'gcloud iam workload-identity-pools providers undelete gitlab-com'
  check "pool is imported" called 'tofu .* import .*google_iam_workload_identity_pool.gitlab projects/riskgate-demo/locations/global/workloadIdentityPools/gitlab$'
  check "provider is imported" called 'tofu .* import .*google_iam_workload_identity_pool_provider.gitlab_com projects/riskgate-demo/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com$'

  run_bootstrap STUB_BUCKET_EXISTS=1 STUB_FIRESTORE_EXISTS=1 STUB_POOL_STATE=ACTIVE STUB_PROVIDER_STATE=ACTIVE \
    "STUB_STATE_ADDRS=google_firestore_database.default google_iam_workload_identity_pool.gitlab google_iam_workload_identity_pool_provider.gitlab_com" \
    -- "${REQUIRED[@]}"
  check "managed resources are not re-imported" not_called 'tofu .* import'
  check "active pools are not undeleted" not_called 'undelete'
}

test_billing_disabled() {
  run_bootstrap STUB_BILLING=False -- "${REQUIRED[@]}"
  check "disabled billing exits with code 3" exit_is 3
  check "billing instructions are printed" output_has 'gcloud billing projects link riskgate-demo'
  check "nothing is provisioned without billing" not_called 'storage buckets create|tofu '
}

test_project_creation() {
  run_bootstrap STUB_PROJECT_STATE= -- "${REQUIRED[@]}"
  check "a missing project fails without --create-project" exit_is 1
  check "the project is not created implicitly" not_called 'gcloud projects create'

  run_bootstrap STUB_PROJECT_STATE= -- "${REQUIRED[@]}" --create-project
  check "--create-project creates the project" called 'gcloud projects create riskgate-demo --name=RiskGate'

  run_bootstrap STUB_PROJECT_STATE=DELETE_REQUESTED -- "${REQUIRED[@]}" --create-project
  check "a project pending deletion is not reused" exit_is 1
}

test_plan_only_and_destroy() {
  run_bootstrap STUB_BUCKET_EXISTS=1 -- "${REQUIRED[@]}" --plan-only
  check "plan-only succeeds" exit_is 0
  check "plan-only never applies" not_called 'tofu .* apply'

  run_bootstrap STUB_BUCKET_EXISTS=1 STUB_FIRESTORE_EXISTS=1 -- "${REQUIRED[@]}" --destroy
  check "destroy succeeds" exit_is 0
  check "destroy plans with -destroy" called 'tofu .* plan .*-destroy'
  check "destroy does not adopt resources" not_called 'tofu .* import'
  check "destroy explains what is left" output_has 'gcloud storage rm --recursive gs://riskgate-demo-riskgate-tfstate'
}

test_confirmation_required() {
  run_bootstrap STUB_ACCOUNT= -- "${REQUIRED[@]}"
  check "a first login without a TTY is refused" exit_is 1
  check "login refusal names the fix" output_has 'run docker with -it'
  check "nothing runs before the login" not_called 'services enable|tofu '

  run_bootstrap STUB_BUCKET_EXISTS=1 -- --project riskgate-demo --gitlab-project-id 4242
  check "apply without --yes and without a TTY is refused" exit_is 1
  check "refusal names the fix" output_has 'pass --yes'
  check "nothing is applied without confirmation" not_called 'tofu .* apply'
}

test_tofu_checksum() {
  INSTALL_TOFU=0 run_bootstrap STUB_BUCKET_EXISTS=1 -- "${REQUIRED[@]}"
  check "a tampered OpenTofu download is rejected" exit_is 1
  check "checksum failure is reported" output_has 'Checksum mismatch'
  check "the pinned release is downloaded" called 'curl .*releases/download/v1.12.6/tofu_1.12.6_linux_(amd64|arm64).tar.gz'
}

main() {
  [ "$(uname -s)" = "Linux" ] || {
    echo "Run these tests on Linux (see the header for the docker command)." >&2
    exit 2
  }
  local test_fn
  for test_fn in test_usage_errors test_fresh_project test_rerun_is_noop test_adopts_leftovers \
    test_billing_disabled test_project_creation test_plan_only_and_destroy test_confirmation_required \
    test_tofu_checksum; do
    "$test_fn"
  done
  printf '%d passed, %d failed\n' "$PASSED" "$FAILED"
  [ "$FAILED" = 0 ]
}

main "$@"
