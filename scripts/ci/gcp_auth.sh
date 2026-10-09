#!/bin/sh
# Keyless Google Cloud credentials for a GitLab CI job (Workload Identity Federation).
#
# Writes the job's GitLab ID token and an external_account credential file next to it, at
# $GOOGLE_APPLICATION_CREDENTIALS. google-auth (and so riskgate-ops), gcloud and Terraform exchange the
# token at Google STS and impersonate the deployer service account; nothing long-lived is stored.
#
# Inputs (environment):
#   RISKGATE_GCP_ID_TOKEN           id_tokens entry whose aud is RISKGATE_WIF_AUDIENCE
#   RISKGATE_WIF_PROVIDER           projects/<number>/locations/global/workloadIdentityPools/<pool>/providers/<id>
#   RISKGATE_DEPLOYER_SA            service account email to impersonate
#   GOOGLE_APPLICATION_CREDENTIALS  where to write the credential file
#   RISKGATE_WIF_AUDIENCE           optional; default https://iam.googleapis.com/<RISKGATE_WIF_PROVIDER>
# The RISKGATE_* settings come from the config:export dotenv (.riskgate/config.yml).
set -eu

fail() {
  printf 'gcp_auth: %s\n' "$*" >&2
  exit 1
}

# Values end up inside JSON: allow only the characters their formats use.
check_format() {
  name=$1
  value=$2
  pattern=$3
  case "$value" in
    *[!A-Za-z0-9@._/-]*) fail "$name has unexpected characters: $value" ;;
  esac
  # shellcheck disable=SC2254 # $pattern is a glob on purpose
  case "$value" in
    $pattern) ;;
    *) fail "$name does not look like $pattern: $value" ;;
  esac
}

# The token's single "aud" claim, or nothing (several audiences, or an unreadable token).
token_audience() {
  payload=$(printf '%s' "$1" | cut -d . -f 2 | tr '_-' '/+')
  case $((${#payload} % 4)) in
    2) payload="$payload==" ;;
    3) payload="$payload=" ;;
  esac
  printf '%s' "$payload" | base64 -d 2> /dev/null \
    | sed -n 's/.*"aud"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' || true
}

token=${RISKGATE_GCP_ID_TOKEN:-}
provider=${RISKGATE_WIF_PROVIDER:-}
service_account=${RISKGATE_DEPLOYER_SA:-}
credentials=${GOOGLE_APPLICATION_CREDENTIALS:-}

[ -n "$credentials" ] || fail "GOOGLE_APPLICATION_CREDENTIALS is not set"
[ -n "$provider" ] || fail "RISKGATE_WIF_PROVIDER is empty: set gcp.wif_provider in .riskgate/config.yml (and need config:export)"
[ -n "$service_account" ] || fail "RISKGATE_DEPLOYER_SA is empty: set gcp.deployer_service_account in .riskgate/config.yml"
[ -n "$token" ] || fail "RISKGATE_GCP_ID_TOKEN is empty: the job needs id_tokens: RISKGATE_GCP_ID_TOKEN"

provider=${provider#//iam.googleapis.com/}
check_format RISKGATE_WIF_PROVIDER "$provider" 'projects/[0-9]*/locations/global/workloadIdentityPools/?*/providers/?*'
check_format RISKGATE_DEPLOYER_SA "$service_account" '?*@?*.iam.gserviceaccount.com'

case "$credentials" in
  *'"'* | *\\*) fail "GOOGLE_APPLICATION_CREDENTIALS cannot contain quotes or backslashes: $credentials" ;;
esac

# The audience the job asked GitLab for. If GitLab could not expand RISKGATE_WIF_AUDIENCE when it issued
# the token, the claim differs from the variable, and STS would reject the token with a vaguer error.
expected=${RISKGATE_WIF_AUDIENCE:-https://iam.googleapis.com/$provider}
actual=$(token_audience "$token")
if [ -n "$actual" ] && [ "$actual" != "$expected" ]; then
  fail "the ID token's aud is '$actual', expected '$expected'. Set the CI/CD variable RISKGATE_WIF_AUDIENCE=$expected"
fi

umask 077
directory=$(dirname "$credentials")
mkdir -p "$directory"
token_file="$directory/gitlab-id-token.jwt"
printf '%s' "$token" > "$token_file"
cat > "$credentials" << EOF
{
  "type": "external_account",
  "audience": "//iam.googleapis.com/$provider",
  "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
  "token_url": "https://sts.googleapis.com/v1/token",
  "credential_source": {"file": "$token_file"},
  "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/$service_account:generateAccessToken"
}
EOF
printf 'gcp_auth: wrote %s (impersonating %s)\n' "$credentials" "$service_account" >&2
