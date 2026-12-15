"""Pin the Zed extension's grammar to the parser last changed on origin/main.

`bazelisk run //editors/zed:pin_grammar` sets `rev` in extension.toml: Zed
builds the grammar from the parser committed there.
"""

import os
import re
import subprocess
from pathlib import Path

__all__: tuple[str, ...] = ()


#
# Public API
#


def main() -> None:
    root = Path(os.environ["BUILD_WORKSPACE_DIRECTORY"])
    rev = subprocess.run(
        (
            "git",
            "log",
            "-1",
            "--format=%H",
            "origin/main",
            "--",
            "tree-sitter-volute/src",
        ),
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    manifest = root / "editors" / "zed" / "extension.toml"
    text, count = re.subn(
        r'^rev = "\w*"$',
        f'rev = "{rev}"',
        manifest.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    assert count == 1, manifest
    manifest.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
