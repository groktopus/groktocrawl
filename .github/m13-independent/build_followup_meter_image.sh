#!/usr/bin/env bash
# Add only the reviewed metering modules to the pinned benchmark image.
set -euo pipefail
candidate_image=${1:?candidate image required}
meter_image=${2:?meter image required}
directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
container=$(docker create --network none --entrypoint sleep "$candidate_image" infinity)
cleanup() {
    docker rm "$container" >/dev/null
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker cp "$directory/m13_search_budget.py" "$container:/benchmark/scripts/"
case "${3:-legacy}" in
    yahoo)
        docker cp "$directory/m13_free_web_search.py" "$container:/benchmark/scripts/"
        ;;
    legacy)
        docker cp "$directory/m13_brave_budget.py" "$container:/benchmark/scripts/"
        docker cp "$directory/m13_exa_discovery.py" "$container:/benchmark/scripts/"
        docker cp "$directory/../m13-calibration/m13_brave_meter.py" "$container:/benchmark/scripts/"
        docker cp "$directory/../m13-calibration/m13_exa_public_discovery.py" "$container:/benchmark/scripts/"
        ;;
    *)
        printf '%s\n' 'Unknown benchmark search profile.' >&2
        exit 1
        ;;
esac
docker commit "$container" "$meter_image" >/dev/null
