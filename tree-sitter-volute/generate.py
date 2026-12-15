"""Generate the parser in src/ from grammar.js, or check that src/ is current.

`bazelisk run //tree-sitter-volute:generate` writes src/;
`bazelisk test //tree-sitter-volute:generated_test` fails when src/ differs
from what the grammar generates.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

__all__: tuple[str, ...] = ()


#
# Public API
#


def main(cli: str, *flags: str) -> str | None:
    """What is out of date, or nothing."""
    tool = Path(cli).resolve()
    if flags != ("--check",):
        root = Path(os.environ["BUILD_WORKSPACE_DIRECTORY"]) / "tree-sitter-volute"
        generate(tool, root, root / "src")
        return None
    committed = Path("tree-sitter-volute")
    with tempfile.TemporaryDirectory() as directory:
        generate(tool, committed, Path(directory))
        stale = differences(Path(directory), committed / "src")
    if stale:
        return (
            f"tree-sitter-volute/src differs from its grammar in {', '.join(stale)}:"
            " run `bazelisk run //tree-sitter-volute:generate`"
        )
    return None


def generate(tool: Path, grammar: Path, output: Path) -> None:
    subprocess.run(
        (str(tool), "generate", "--js-runtime", "native", "-o", str(output)),
        cwd=grammar,
        check=True,
    )


def differences(generated: Path, committed: Path) -> list[str]:
    names = {
        str(path.relative_to(root))
        for root in (generated, committed)
        for path in root.rglob("*")
        if path.is_file()
    }
    return sorted(
        name
        for name in names
        if not (generated / name).is_file()
        or not (committed / name).is_file()
        or (generated / name).read_bytes().replace(b"\r\n", b"\n")
        != (committed / name).read_bytes().replace(b"\r\n", b"\n")
    )


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
