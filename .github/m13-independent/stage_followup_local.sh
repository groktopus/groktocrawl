#!/usr/bin/env bash
# Sourced by the Saru runner. The inputs and encrypted receipt stay on Saru.
stage_followup_local() {
    local custody=${1:?custody root required} work=${2:?temporary work directory required}
    local launch=${3:?launch digest required} run=${4:?run ID required}
    [[ "$launch" =~ ^[a-f0-9]{64}$ && "$run" =~ ^[0-9]+$ ]] || return 1
    local request="$custody/requests/$launch" receipts="$custody/receipts"
    local path
    for path in "$custody" "$custody/requests" "$request"; do
        [[ -d "$path" && ! -L "$path" && -O "$path" ]] || return 1
        [[ "$(stat -c %a "$path")" == 700 ]] || return 1
    done
    for path in "$request/capsule.json" "$request/policy.json"; do
        [[ -f "$path" && ! -L "$path" && -O "$path" ]] || return 1
        [[ "$(stat -c %a "$path")" == 600 ]] || return 1
    done
    if [[ ! -e "$receipts" && ! -L "$receipts" ]]; then
        mkdir -m 700 -- "$receipts" || return 1
    fi
    [[ -d "$receipts" && ! -L "$receipts" && -O "$receipts" ]] || return 1
    [[ "$(stat -c %a "$receipts")" == 700 ]] || return 1
    encrypted_output="$receipts/$run.cms"
    [[ ! -e "$encrypted_output" && ! -L "$encrypted_output" ]] || return 1
    [[ ! -e "${encrypted_output%.cms}.partial" && ! -L "${encrypted_output%.cms}.partial" ]] || return 1
    [[ ! -e "$work/request" && ! -L "$work/request" ]] || return 1
    mv -T -- "$request" "$work/request" || return 1
    policy_file="$work/request/policy.json"
    M13_TRIAL_CAPSULE=$(<"$work/request/capsule.json")
    export M13_TRIAL_CAPSULE
}
