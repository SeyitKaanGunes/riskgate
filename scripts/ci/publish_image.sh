#!/bin/sh
# Verify the cosign signature of the image built on the default branch, then copy it to Artifact Registry,
# the registry Cloud Run deploys from. crane copies manifests as they are, so the digest is unchanged.
#
#   RISKGATE_DEPLOY_IMAGE="$(sh scripts/ci/publish_image.sh)"
#
# Prints <region>-docker.pkg.dev/<project>/<repo>/riskgate@sha256:... on stdout; logs go to stderr.
# Needs gcp_auth.sh to have run (riskgate-ops token reads GOOGLE_APPLICATION_CREDENTIALS) and the
# build:image and config:export dotenv values.
set -eu

fail() {
  printf 'publish_image: %s\n' "$*" >&2
  exit 1
}

for name in RISKGATE_IMAGE RISKGATE_IMAGE_DIGEST RISKGATE_GCP_PROJECT RISKGATE_GCP_REGION RISKGATE_AR_REPO \
  CI_REGISTRY CI_REGISTRY_USER CI_REGISTRY_PASSWORD CI_PROJECT_URL CI_SERVER_URL CI_DEFAULT_BRANCH CI_COMMIT_SHA; do
  eval "value=\${$name:-}"
  [ -n "$value" ] || fail "$name is not set"
done

here=$(dirname "$0")
sh "$here/install_tools.sh" cosign crane

printf '%s' "$CI_REGISTRY_PASSWORD" | crane auth login "$CI_REGISTRY" --username "$CI_REGISTRY_USER" --password-stdin >&2

# Keyless signatures carry the signing pipeline's identity: <project URL>//<CI config path>@<ref>.
identity="$CI_PROJECT_URL//.gitlab-ci.yml@refs/heads/$CI_DEFAULT_BRANCH"
cosign verify --certificate-identity "$identity" --certificate-oidc-issuer "$CI_SERVER_URL" "$RISKGATE_IMAGE" >&2 \
  || fail "no valid signature from $identity on $RISKGATE_IMAGE"

registry="$RISKGATE_GCP_REGION-docker.pkg.dev"
repository="$registry/$RISKGATE_GCP_PROJECT/$RISKGATE_AR_REPO/riskgate"
access_token=$(riskgate-ops token)
printf '%s' "$access_token" | crane auth login "$registry" --username oauth2accesstoken --password-stdin >&2
crane copy "$RISKGATE_IMAGE" "$repository:$CI_COMMIT_SHA" >&2

copied=$(crane digest "$repository:$CI_COMMIT_SHA")
[ "$copied" = "$RISKGATE_IMAGE_DIGEST" ] || fail "digest changed during the copy: $copied != $RISKGATE_IMAGE_DIGEST"
printf '%s@%s\n' "$repository" "$copied"
