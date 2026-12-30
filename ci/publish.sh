#!/usr/bin/env bash
# Protected, ephemeral build executor only. No cluster credentials.
set -euo pipefail
umask 077
: "${APP_SOURCE:?approved application checkout required}" "${REGISTRY:?}" "${SIGN_KEY_URI:?}"
[[ "$REGISTRY" =~ ^[0-9]{12}\.dkr\.ecr\.(eu-west-1|eu-central-1)\.amazonaws\.com$ ]]
[[ "$SIGN_KEY_URI" == awskms://* ]]
[[ "$REKOR_URL" =~ ^https://[a-z0-9.-]+$ ]]
source_sha=$(git -C "$APP_SOURCE" rev-parse HEAD)
[[ -z $(git -C "$APP_SOURCE" status --porcelain) ]]
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
region=$(cut -d. -f4 <<<"$REGISTRY")
aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$REGISTRY"
mkdir -p out
for component in api worker; do
  repo="$REGISTRY/$component"
  # ECR staging repositories are immutable. Admission denies unsigned images.
  docker buildx build --pull --provenance=true --sbom=true --push \
    --tag "$repo:$source_sha" --metadata-file "out/$component.json" "$APP_SOURCE/$component"
  digest=$(jq -er '."containerimage.digest"' "out/$component.json")
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
  ref="$repo@$digest"
  trivy image --exit-code 1 --severity HIGH,CRITICAL --scanners vuln,secret "$ref"
  cosign sign --yes --key "$SIGN_KEY_URI" --rekor-url "$REKOR_URL" "$ref"
  printf '%s\n' "$ref" > "out/$component.ref"
done
jq -n --arg api "$(cat out/api.ref)" --arg worker "$(cat out/worker.ref)" \
  --arg source "$source_sha" '{api:$api,worker:$worker,source:$source}' > out/release.json
