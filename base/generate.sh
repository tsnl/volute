#!/bin/sh
# Writes base.ndjson: the names in roots.txt and all that they rest on, as Lean's own library declares them.
set -eu
cd "$(dirname "$0")"

if ! command -v leanexport > /dev/null; then
    echo "generate.sh needs Lean 4.35, which has leanexport: nix-shell -p lean4 --run base/generate.sh" >&2
    exit 1
fi
new=$(mktemp)
trap 'rm -f "$new"' EXIT
# shellcheck disable=SC2046
leanexport Init -- $(grep -v '^#' roots.txt) > "$new"
if ! head -n 1 "$new" | grep -q '"version":"3\.1\.[0-9]*"'; then
    echo "nanoda reads export format 3.1, and this Lean writes another: $(head -n 1 "$new")" >&2
    exit 1
fi
cat "$new" > base.ndjson
