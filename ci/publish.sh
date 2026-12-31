#!/usr/bin/env bash
# Protected ephemeral builder. It cannot access the signing key or any cluster.
set -euo pipefail
umask 077
: "${REGISTRY:?}"
[[ "$REGISTRY" =~ ^[0-9]{12}\.dkr\.ecr\.(eu-west-1|eu-central-1)\.amazonaws\.com$ ]]
mkdir -p out
if [[ -n ${SUPPLIED_IMAGES:-} ]]; then
  # Supplier prepositions unmodified, signed digests in the regional repositories.
  [[ -z ${APP_SOURCE:-} ]]
  jq -e '{source:"supplier",api:.api,worker:.worker}' "$SUPPLIED_IMAGES" > out/release.json
  exit 0
fi
: "${APP_SOURCE:?approved application checkout required}"
source_sha=$(git -C "$APP_SOURCE" rev-parse HEAD)
[[ -z $(git -C "$APP_SOURCE" status --porcelain) ]]
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
region=$(cut -d. -f4 <<<"$REGISTRY")
aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$REGISTRY"
for component in api worker; do
  repo="$REGISTRY/$component"
  docker buildx build --pull --provenance=true --sbom=true --push \
    --tag "$repo:$source_sha" --metadata-file "out/$component.json" "$APP_SOURCE/$component"
  digest=$(jq -er '."containerimage.digest"' "out/$component.json")
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
  printf '%s\n' "$repo@$digest" > "out/$component.ref"
done
jq -n --arg api "$(cat out/api.ref)" --arg worker "$(cat out/worker.ref)" \
  --arg source "$source_sha" '{api:$api,worker:$worker,source:$source}' > out/release.json
