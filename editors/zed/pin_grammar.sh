#!/bin/sh
set -eu
cd "$(dirname "$0")"
rev=$(git log -1 --format=%H origin/main -- :/tree-sitter-volute/src)
sed -i "s/^rev = .*/rev = \"$rev\"/" extension.toml
