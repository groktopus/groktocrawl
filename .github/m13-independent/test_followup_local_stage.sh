#!/usr/bin/env bash
# Exercise the real staging functions with synthetic data only.
set -euo pipefail
umask 077
directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
source "$directory/stage_followup_local.sh"
scratch=$(mktemp -d "/runner/m13-local-stage.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
digest=$(printf 'a%.0s' {1..64})
custody="$scratch/custody"
mkdir -p "$custody/requests/$digest" "$scratch/work"
printf '%s' synthetic-capsule > "$custody/requests/$digest/capsule.json"
printf '%s' synthetic-policy > "$custody/requests/$digest/policy.json"
chmod 640 "$custody/requests/$digest/policy.json"
if stage_followup_local "$custody" "$scratch/work" "$digest" 1; then
    exit 1
fi
chmod 600 "$custody/requests/$digest/policy.json"
stage_followup_local "$custody" "$scratch/work" "$digest" 1
[[ "$M13_TRIAL_CAPSULE" == synthetic-capsule ]]
[[ "$(<"$policy_file")" == synthetic-policy ]]
[[ "$encrypted_output" == "$custody/receipts/1.cms" ]]
[[ ! -e "$custody/requests/$digest" ]]
if stage_followup_local "$custody" "$scratch/work" "$digest" 1; then
    exit 1
fi
printf '%s\n' 'Saru local staging rejected unsafe permissions and prevented a second claim.'
