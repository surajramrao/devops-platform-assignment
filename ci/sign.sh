#!/usr/bin/env bash
# This agent has pull, signature publication and one signing key. No build or cluster access.
set -euo pipefail
umask 077
[[ "$REGISTRY" =~ ^[0-9]{12}\.dkr\.ecr\.(eu-west-1|eu-central-1)\.amazonaws\.com$ ]]
[[ "$SIGN_KEY_URI" == awskms://* && "$REKOR_URL" =~ ^https://[a-z0-9.-]+$ ]]
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
region=$(cut -d. -f4 <<<"$REGISTRY")
aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$REGISTRY"
# Independent protected inputs bind the two images to an expected source, outside the build stash.
jq -e --slurpfile expected /approvals/build/images.json \
  '(. == $expected[0]) and (keys == ["api","source","worker"])' out/release.json >/dev/null
source_id=$(jq -er '.source' out/release.json)
[[ "$source_id" == supplier || "$source_id" =~ ^[0-9a-f]{40}$ ]]
refs=()
for component in api worker; do
  ref=$(jq -er --arg key "$component" '.[$key]' out/release.json)
  [[ "$ref" == "$REGISTRY/$component@"* && "${ref##*@}" =~ ^sha256:[a-f0-9]{64}$ ]]
  [[ "$ref" == "$REGISTRY/$component@${ref##*@}" ]]
  if [[ "$source_id" == supplier ]]; then
    cosign verify --key /trust/supplier.pub --rekor-url "$REKOR_URL" "$ref"
  fi
  trivy image --exit-code 1 --severity HIGH,CRITICAL --scanners vuln,secret "$ref"
  refs+=("$ref")
done
for ref in "${refs[@]}"; do
  cosign sign --yes --key "$SIGN_KEY_URI" --rekor-url "$REKOR_URL" "$ref"
done
