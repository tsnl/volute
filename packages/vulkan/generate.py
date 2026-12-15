"""Write `vulkan` from vk.xml, or check that what is committed is current.

`bazelisk run //packages/vulkan:generate` writes src/vulkan.volute and
commands.c in packages/vulkan; `bazelisk test
//packages/vulkan:generated_test` fails when they differ from what
generate.volute writes from the registry.
"""

import os
import subprocess
import sys
from pathlib import Path

from volute import formatter, source

__all__: tuple[str, ...] = ()


#
# Public API
#


def main(
    registry: str, write_module: str, write_bridge: str, *flags: str
) -> str | None:
    """What is out of date, or nothing."""
    module = Path("packages/vulkan/src/vulkan.volute")
    written = {
        module: formatter.format_source(
            source.File(module, generated(write_module, registry))
        ),
        Path("packages/vulkan/commands.c"): generated(write_bridge, registry),
    }
    if flags != ("--check",):
        root = Path(os.environ["BUILD_WORKSPACE_DIRECTORY"])
        for path, text in written.items():
            (root / path).write_text(text, encoding="utf-8", newline="\n")
        return None
    stale = [
        str(path)
        for path, text in written.items()
        if path.read_text(encoding="utf-8") != text
    ]
    if stale:
        return (
            f"{', '.join(stale)} differ from what the registry gives:"
            " run `bazelisk run //packages/vulkan:generate`"
        )
    return None


def generated(writer: str, registry: str) -> str:
    """What `writer` prints for the registry on its standard input."""
    with Path(registry).open("rb") as vk_xml:
        result = subprocess.run(
            (str(Path(writer).resolve()),),
            stdin=vk_xml,
            capture_output=True,
            # As text, so that a line ends the same way on every host.
            text=True,
            encoding="utf-8",
            check=False,
        )
    if result.returncode:
        # It prints what it cannot write of a command, and fails.
        sys.exit(f"{writer} failed:\n{result.stdout}")
    return result.stdout


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
