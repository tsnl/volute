"""Compile a Volute program and check that the compiler stops with an error.

    compile_error.py COMMAND ERROR

COMMAND holds the arguments of `volutec` that compile the program, one on
each line, but for where it writes. A program passes when the compiler stops
with the error ERROR, such as `missing-field`.
"""

import contextlib
import io
import os
import sys
from pathlib import Path

from volute import cli

__all__: tuple[str, ...] = ()


#
# Public API
#


def main(command: str, error: str) -> str | None:
    """What went wrong, or nothing."""
    output = Path(os.environ["TEST_TMPDIR"], "program")
    arguments = Path(command).read_text(encoding="utf-8").splitlines()
    sys.argv = ["volutec", *arguments, "-o", str(output)]
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr), contextlib.suppress(SystemExit):
        cli.main()
    if f": error[{error}]: " not in stderr.getvalue():
        return f"the compiler should stop with error[{error}]; it wrote {stderr.getvalue()!r}"
    return None


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
