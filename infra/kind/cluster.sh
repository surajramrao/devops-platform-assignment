#!/usr/bin/env bash
# CI only. Use release metadata for the exact Linux asset, never a mutable install script.
set -euo pipefail
case "$1" in
  kind) repo=kubernetes-sigs/kind; version=v0.30.0 ;;
  k3d) repo=k3d-io/k3d; version=v5.9.0 ;;
  *) exit 2 ;;
esac
asset="$1-linux-amd64"
sha=$(gh api "repos/$repo/releases/tags/$version" --jq ".assets[] | select(.name==\"$asset\") | .digest")
[[ "$sha" =~ ^sha256:[0-9a-f]{64}$ ]]
gh release download "$version" -R "$repo" -p "$asset" -O "$RUNNER_TEMP/$1"
echo "${sha#sha256:}  $RUNNER_TEMP/$1" | sha256sum -c -
chmod 700 "$RUNNER_TEMP/$1"
unset GH_TOKEN
if [[ $1 == kind ]]; then
  "$RUNNER_TEMP/kind" create cluster --name proof --wait 120s \
    --image kindest/node:v1.34.0@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
else
  "$RUNNER_TEMP/k3d" cluster create proof --wait --timeout 150s --no-lb --k3s-arg '--disable=traefik@server:0'
fi
kubectl get nodes
