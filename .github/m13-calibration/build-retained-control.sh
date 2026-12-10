#!/usr/bin/env bash
set -euo pipefail
source_dir=$1
candidate_image=$2
component_image=$3
fix=$4
base=664d29bfb12f2c33a9e1d3250f18dc1cfb3b2cb3
test "$(git -C "$source_dir" rev-parse HEAD)" = "$fix"
test "$(git -C "$source_dir" rev-parse HEAD^)" = "$base"
test "$(git -C "$source_dir" diff --name-only "$base" "$fix")" =   "$(printf '%s\n' scripts/m13_fixed_control.py tests/service/test_m13_combined.py)"
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
git -C "$source_dir" show "$fix:scripts/m13_fixed_control.py" > "$scratch/m13_fixed_control.py"
source_digest=$(sha256sum "$scratch/m13_fixed_control.py" | cut -d ' ' -f1)
printf 'FROM %s\nLABEL org.groktopus.m13.fixed-control-revision=%s\nCOPY m13_fixed_control.py /benchmark/scripts/m13_fixed_control.py\n'   "$candidate_image" "$fix" > "$scratch/Dockerfile"
docker build --tag "$component_image" "$scratch"
test "$(docker run --rm --network none --entrypoint sha256sum "$component_image"   /benchmark/scripts/m13_fixed_control.py | cut -d ' ' -f1)" = "$source_digest"
