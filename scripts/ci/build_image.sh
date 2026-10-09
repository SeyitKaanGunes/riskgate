#!/bin/sh
# Build the RiskGate image and push it to the GitLab container registry as $CI_REGISTRY_IMAGE:$CI_COMMIT_SHA.
# On the default branch, sign the pushed digest keylessly with cosign: GitLab's OIDC token
# (SIGSTORE_ID_TOKEN, aud sigstore) binds the signature to this project's pipeline on that branch.
# Other refs are not signed, because the signing identity encodes the ref and deploys only accept main.
#
#   sh scripts/ci/build_image.sh build.env
#
# Writes RISKGATE_IMAGE (<image>@sha256:...) and RISKGATE_IMAGE_DIGEST (sha256:...) to the dotenv file.
set -eu

fail() {
  printf 'build_image: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 1 ] || fail "usage: build_image.sh DOTENV_FILE"
dotenv=$1
here=$(dirname "$0")
tagged="$CI_REGISTRY_IMAGE:$CI_COMMIT_SHA"

printf '%s' "$CI_REGISTRY_PASSWORD" | docker login --username "$CI_REGISTRY_USER" --password-stdin "$CI_REGISTRY"
docker build --pull \
  --build-arg "GIT_SHA=$CI_COMMIT_SHA" \
  --label "org.opencontainers.image.revision=$CI_COMMIT_SHA" \
  --label "org.opencontainers.image.source=$CI_PROJECT_URL" \
  --tag "$tagged" .
docker push "$tagged"

repo_digest=$(docker inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$tagged" | grep "^$CI_REGISTRY_IMAGE@sha256:" | head -n 1)
[ -n "$repo_digest" ] || fail "no registry digest for $tagged after the push"
digest=${repo_digest#*@}
image="$CI_REGISTRY_IMAGE@$digest"

if [ "${CI_COMMIT_BRANCH:-}" = "$CI_DEFAULT_BRANCH" ]; then
  sh "$here/install_tools.sh" cosign
  cosign sign --yes \
    --annotations "com.gitlab.ci.pipeline.url=$CI_PIPELINE_URL" \
    --annotations "com.gitlab.ci.commit.sha=$CI_COMMIT_SHA" \
    "$image"
else
  echo "build_image: not the default branch, so the image is not signed"
fi

printf 'RISKGATE_IMAGE=%s\nRISKGATE_IMAGE_DIGEST=%s\n' "$image" "$digest" > "$dotenv"
printf 'build_image: pushed %s\n' "$image"
