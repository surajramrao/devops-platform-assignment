#!/usr/bin/env bash
# Run from the repository root with temporary regional credentials. Never applies Terraform.
set -euo pipefail
umask 077
: "${TF_VAR_account_id:?}" "${TF_VAR_stack:?}" "${TF_VAR_region:?}"
export AWS_REGION="$TF_VAR_region"
[[ $AWS_REGION == eu-west-1 || $AWS_REGION == eu-central-1 ]]
[[ "$TF_VAR_stack" =~ ^[a-z][a-z0-9-]{1,22}[a-z0-9]$ ]]
[[ $(aws sts get-caller-identity --query Account --output text) == "$TF_VAR_account_id" ]]
case "${1:-}" in
  bootstrap)
    aws cloudformation deploy --stack-name regional-state --template-file infra/state.yaml \
      --no-fail-on-empty-changeset
    ;;
  plan|drift) ;;
  *) echo "Choose bootstrap, plan or drift" >&2; exit 2 ;;
esac
bucket=$(aws cloudformation describe-stacks --stack-name regional-state \
  --query "Stacks[0].Outputs[?OutputKey=='Bucket'].OutputValue | [0]" --output text)
[[ "$bucket" != None && -n "$bucket" ]]
if [[ $1 == bootstrap ]]; then
  echo "State initialized. Install scoped role policies before planning."
  exit 0
fi
export TF_IN_AUTOMATION=1
terraform -chdir=infra/aws init -lockfile=readonly -input=false -reconfigure \
  -backend-config="bucket=$bucket" -backend-config="region=$AWS_REGION" \
  -backend-config="key=$TF_VAR_stack/main.tfstate"
if [[ $1 == drift ]]; then
  # 0 clean, 2 drift, 1 operational error. Preserve that distinction for the scheduler.
  terraform -chdir=infra/aws plan -input=false -refresh-only -detailed-exitcode -lock-timeout=2m
else
  terraform -chdir=infra/aws plan -input=false -lock-timeout=2m -out=review.tfplan
fi
