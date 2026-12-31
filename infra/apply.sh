#!/usr/bin/env bash
# Protected regional apply agent, same isolated workspace and backend as the reviewed plan.
set -euo pipefail
umask 077
: "${TF_VAR_account_id:?}" "${TF_VAR_region:?}" "${TF_VAR_stack:?}" "${APPROVED_PLAN_SHA256:?}"
[[ "$TF_VAR_region" == eu-west-1 || "$TF_VAR_region" == eu-central-1 ]]
[[ "$APPROVED_PLAN_SHA256" =~ ^[a-f0-9]{64}$ ]]
[[ $(aws sts get-caller-identity --region "$TF_VAR_region" --query Account --output text) == "$TF_VAR_account_id" ]]
echo "$APPROVED_PLAN_SHA256  infra/aws/review.tfplan" | sha256sum --check -
# Never print the plan JSON. It can contain sensitive information.
terraform -chdir=infra/aws show -json review.tfplan | jq -e \
  --arg account "$TF_VAR_account_id" --arg region "$TF_VAR_region" --arg stack "$TF_VAR_stack" '
  .variables.account_id.value == $account and .variables.region.value == $region and
  .variables.stack.value == $stack and
  all(.resource_changes[]; (.change.actions | index("delete")) == null)' >/dev/null
terraform -chdir=infra/aws apply -input=false -lock-timeout=2m review.tfplan
