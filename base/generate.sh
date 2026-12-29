#!/bin/sh
# Writes base.ndjson: the names in roots.txt and all that they rest on, as Volute.lean and Lean's own library declare
# them.
set -eu
cd "$(dirname "$0")"

if ! command -v leanexport > /dev/null; then
    echo "generate.sh needs the Lean of base/shell.nix: nix-shell base/shell.nix --run base/generate.sh" >&2
    exit 1
fi
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
new=$work/base.ndjson
lean -o "$work/Volute.olean" Volute.lean
# shellcheck disable=SC2046
LEAN_PATH=$work leanexport Volute -- $(grep -v '^#' roots.txt) > "$new"
if ! head -n 1 "$new" | grep -q '"version":"3\.1\.[0-9]*"'; then
    echo "nanoda reads export format 3.1, and this Lean writes another: $(head -n 1 "$new")" >&2
    exit 1
fi
cat "$new" > base.ndjson
