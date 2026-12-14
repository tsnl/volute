"""Write the Zed extension's snippets from Lean 4's abbreviations for symbols.

`bazelisk run //editors/zed:write_snippets` writes `snippets/volute.json`: each
symbol is a snippet whose prefixes are Lean's abbreviations for it after a `\\`,
so that `\\lambda`, `\\la` and `\\fun` all complete to `λ`.
"""

import json
import os
import subprocess
from functools import partial
from pathlib import Path
from typing import cast

__all__: tuple[str, ...] = ()


#
# Public API
#


def main() -> None:
    root = Path(os.environ["BUILD_WORKSPACE_DIRECTORY"])
    path = root / "editors" / "zed" / "snippets" / "volute.json"
    text = one_snippet_per_line(snippets(lean_abbreviations()))
    path.write_text(text, encoding="utf-8")


#
# Lean's abbreviations
#


def lean_abbreviations() -> dict[str, str]:
    """Fetched by curl, which finds the CA certificates that Bazel's Python may not."""
    fetched = subprocess.run(
        ("curl", "--fail", "--silent", "--show-error", "--location", ABBREVIATIONS_URL),
        capture_output=True,
        check=True,
    )
    return cast(dict[str, str], json.loads(fetched.stdout))


# In vscode-lean4 (Apache-2.0): move the commit on for Lean's new symbols.
ABBREVIATIONS_URL = (
    "https://raw.githubusercontent.com/leanprover/vscode-lean4/"
    "99fbdb84384a8c54c3b5e48ab135b7f71395d60c/"
    "lean4-unicode-input/src/abbreviations.json"
)


#
# Snippets
#

type Snippet = dict[str, list[str] | str]


def snippets(abbreviations: dict[str, str]) -> dict[str, Snippet]:
    """A snippet for each symbol, named by it: Zed shows the name by the prefix."""
    prefixes: dict[str, list[str]] = {}
    for abbreviation, symbol in abbreviations.items():
        prefixes.setdefault(symbol, []).append("\\" + abbreviation)
    named = {
        symbol.replace(CURSOR, ""): {"prefix": symbol_prefixes, "body": body(symbol)}
        for symbol, symbol_prefixes in prefixes.items()
    }
    assert len(named) == len(prefixes), "two symbols differ only by the cursor"
    return named


def one_snippet_per_line(named: dict[str, Snippet]) -> str:
    lines = (f"  {dumps(name)}: {dumps(snippet)}" for name, snippet in named.items())
    return "{\n" + ",\n".join(lines) + "\n}\n"


dumps = partial(json.dumps, ensure_ascii=False)


# Where Lean leaves the cursor, as in `⟨$CURSOR⟩`.
CURSOR = "$CURSOR"


def body(symbol: str) -> str:
    """`symbol` in Zed's snippet syntax, which escapes `\\` and `$` with `\\`."""
    return "$0".join(part.translate(ESCAPES) for part in symbol.split(CURSOR))


ESCAPES = str.maketrans({"\\": "\\\\", "$": "\\$"})


if __name__ == "__main__":
    main()
