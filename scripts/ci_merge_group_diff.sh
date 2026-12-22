#!/usr/bin/env bash
set -euo pipefail

base="${MERGE_GROUP_BASE_SHA:-}"
head="${MERGE_GROUP_HEAD_SHA:-}"
if ! [[ "$base" =~ ^[0-9a-f]{40}$ && "$head" =~ ^[0-9a-f]{40}$ ]] ||
   [[ "$head" != "${GITHUB_SHA:-}" || "$head" != "$(git rev-parse HEAD)" || "$base" == "$head" ]] ||
   ! git merge-base --is-ancestor "$base" "$head"; then
  echo "Invalid merge group base, candidate, or checkout" >&2
  exit 1
fi

git diff --name-only "$base" "$head"
