#!/bin/sh
set -eu
cd "$(dirname "$0")"
cargo install --quiet --locked --root ../target/tools tree-sitter-cli@0.27.1
../target/tools/bin/tree-sitter generate --js-runtime native
