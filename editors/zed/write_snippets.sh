#!/bin/sh
set -eu
cd "$(dirname "$0")"
source=https://raw.githubusercontent.com/leanprover/vscode-lean4/99fbdb84384a8c54c3b5e48ab135b7f71395d60c/lean4-unicode-input/src/abbreviations.json
abbreviations=$(curl --fail --silent --show-error --location "$source")
printf '%s' "$abbreviations" | jq --raw-output '
  def zed_escaped: gsub("(?<special>[\\\\$])"; "\\\(.special)");
  def snippet: {
    name: .[0].value | sub("\\$CURSOR"; "") | tojson,
    prefix: map("\\" + .key | tojson) | join(", "),
    body: .[0].value | split("$CURSOR") | map(zed_escaped) | join("$0") | tojson
  };
  def grouped_in_order: reduce .[] as $entry ({}; .[$entry.value] += [$entry]) | [.[]];
  to_entries | grouped_in_order
  | map(snippet | "  \(.name): {\"prefix\": [\(.prefix)], \"body\": \(.body)}")
  | "{\n" + join(",\n") + "\n}"
' > snippets/volute.json
