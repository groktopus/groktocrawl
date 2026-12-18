#!/bin/sh
# Optional agent navigation. Exit 1 silently when source inspection is needed.
cd "$(dirname "$0")/.." || exit 1
command -v graphify >/dev/null 2>&1 || exit 1
[ ! -L graphify-out ] && [ ! -L graphify-out/graph.json ] || exit 1

case ${1-} in
    query|path|explain|save-result|update) ;;
    *) echo "Usage: $0 query|path|explain|save-result|update [args...]" >&2; exit 2 ;;
esac

if [ "$1" = update ] || [ ! -s graphify-out/graph.json ]; then
    # Graphify 0.5.5 can crash printing a tip after a successful write.
    if ! log=$(graphify update . 2>&1); then
        case "$log" in
            *"Code graph updated."*"NameError: name '_os' is not defined"*) ;;
            *) exit 1 ;;
        esac
    fi
    [ -s graphify-out/graph.json ] || exit 1
fi
[ "$1" = update ] || exec graphify "$@"
