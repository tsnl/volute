"""Run a Volute program and check how it ends.

    run_program.py PROGRAM EXPECTED [ARGUMENT ...]
    run_program.py PROGRAM --fails [ARGUMENT ...]

A program passes when it exits 0, prints exactly what the file EXPECTED holds
and writes nothing to stderr, where the runtime reports a leak. With
`--fails`, a program passes when it exits with any other status. It is given
the ARGUMENTs, and runs in the test's own empty directory, where it may write
files. An ARGUMENT that names one of the test's files is given as its
absolute path, since the program runs elsewhere.
"""

import difflib
import os
import subprocess
import sys
from pathlib import Path

__all__: tuple[str, ...] = ()


#
# Public API
#


def main(program: str, expectation: str, *arguments: str) -> str | None:
    """What went wrong, or nothing."""
    given = (
        str(Path(argument).absolute()) if Path(argument).is_file() else argument
        for argument in arguments
    )
    result = subprocess.run(
        (Path(program).resolve(), *given),
        cwd=os.environ["TEST_TMPDIR"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if expectation == "--fails":
        if result.returncode == 0:
            return f"{program} exited 0; it should fail"
        if result.returncode == 2 or "leak:" in result.stderr:
            return f"{program} reported a memory leak instead of trapping:\n{result.stderr}"
        return None
    expected = Path(expectation).read_text(encoding="utf-8")
    return problems(result, expected) or None


def problems(result: subprocess.CompletedProcess[str], expected: str) -> str:
    found: list[str] = []
    if result.returncode:
        found.append(f"exit status {result.returncode}")
    if result.stderr:
        found.append(f"stderr:\n{result.stderr}")
    if result.stdout != expected:
        diff = difflib.unified_diff(
            expected.splitlines(keepends=True),
            result.stdout.splitlines(keepends=True),
            "expected",
            "printed",
        )
        found.append("".join(diff))
    return "\n".join(found)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
