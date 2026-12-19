#!/usr/bin/env bash
# Shared daemon. Only retire untagged GHCR service images after stack teardown.
set -euo pipefail
source_url=https://github.com/groktopus/groktocrawl
images=$(docker image ls --no-trunc --filter dangling=true \
    --filter "label=org.opencontainers.image.source=$source_url" \
    --format '{{.ID}} {{.Repository}}')
while read -r id repo; do
    [[ $repo =~ ^ghcr.io/groktopus/groktocrawl-(agent|browser|mcp|parse|portal|scraper|semantic)$ ]] || continue
    [[ $id =~ ^sha256:[0-9a-f]{64}$ ]] || continue
    refs=$(docker ps -aq --filter "ancestor=$id")
    [[ -z $refs ]] || continue
    metadata=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.source"}} {{len .RepoTags}}' "$id") || continue
    [[ $metadata == "$source_url 0" ]] || continue
    # Never force removal or recursively remove parents on a shared runner.
    docker image rm --no-prune "$id" || echo "::warning::Could not remove $repo $id"
done <<< "$images"
