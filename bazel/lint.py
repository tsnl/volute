"""Check or format the workspace's Python and Volute source.

`bazelisk run //bazel:check` runs ruff, its format check and basedpyright, as uv
installs them from uv.lock, and checks the Volute formatting;
`bazelisk run //bazel:format` formats both.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from volute import formatter

__all__: tuple[str, ...] = ()


#
# Public API
#


def main(*flags: str) -> str | None:
    """Which tools failed, or nothing."""
    if shutil.which("uv") is None:
        return "uv is not on PATH: see https://docs.astral.sh/uv/"
    check = flags == ("--check",)
    os.chdir(os.environ["BUILD_WORKSPACE_DIRECTORY"])
    failed = [
        name for name, args in (CHECKS if check else FORMATS).items() if uv(*args)
    ]
    changed = formatter.format_files([Path(".")], check=check)
    if check and changed:
        print(*changed, sep="\n")
        failed.append("volute format")
    return f"failed: {', '.join(failed)}" if failed else None


def uv(*args: str) -> int:
    env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    return subprocess.run(("uv", *args), env=env, check=False).returncode


# uv installs what uv.lock pins from PyPI; Bazel builds this workspace's own
# code, and basedpyright reads the tree-sitter binding's stub.
SYNC = ("sync", "--locked")

CHECKS = {
    "uv sync": SYNC,
    "ruff": ("run", "--no-sync", "ruff", "check", "."),
    "ruff format": ("run", "--no-sync", "ruff", "format", "--check", "."),
    "basedpyright": ("run", "--no-sync", "basedpyright"),
}

FORMATS = {
    "uv sync": SYNC,
    "ruff format": ("run", "--no-sync", "ruff", "format", "."),
}


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
