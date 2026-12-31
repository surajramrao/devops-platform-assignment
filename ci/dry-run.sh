#!/usr/bin/env bash
# Ephemeral CI cluster only. Verify CRD bytes before installing the schemas.
set -euo pipefail
case "$(kubectl config current-context)" in kind-proof|k3d-proof) ;; *) exit 2 ;; esac
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
keda=https://raw.githubusercontent.com/kedacore/keda/v2.18.0/config/crd/bases
install_schema() {
  curl --fail --silent --show-error --retry 2 "$1" -o "$tmp/crd.yaml"
  echo "$2  $tmp/crd.yaml" | sha256sum -c -
  kubectl apply --server-side -f "$tmp/crd.yaml"
  kubectl wait --for=condition=Established -f "$tmp/crd.yaml" --timeout=45s
}
install_schema "$keda/keda.sh_scaledobjects.yaml" 44e8d3444bb884ed5c8dc4f1b118944a54fe9c81534048793c20b9394ae1de2c
install_schema "$keda/keda.sh_triggerauthentications.yaml" e0849ab935c926e88413060ae7f262268d23f5bfcf6df85bbc6708e882ac11c6
digest=$(printf '0%.0s' {1..64})
for name in $(jq -r '.[].stack' deploy/fleet.json); do
  python3 deploy/render.py "$name" "registry.invalid/api@sha256:$digest" \
    "registry.invalid/worker@sha256:$digest" "queue.invalid:6379" 10.1.160.0/24 > "$tmp/objects.json"
  kubectl create namespace "$name"
  kubectl apply --dry-run=server --validate=strict -f "$tmp/objects.json"
done
