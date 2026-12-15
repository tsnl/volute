"""Shared test helpers for parsing, elaborating, lowering, and invoking the CLI."""

import contextlib
import io
import os
import subprocess
import tempfile
import textwrap
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

from volute import ast, cli, core, elaborator, mir, parser, perceus, source, tir, vocab

__all__ = [
    "compile_text",
    "elaborate_text",
    "load_program",
    "main_program",
    "parse",
    "run_cli",
]


#
# Public API
#


def run_cli(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run `volute ARGS` in this process, in `cwd`, as its own command would."""
    stdout, stderr = io.StringIO(), io.StringIO()
    code: object = 0
    env = {k: v for k, v in os.environ.items() if k != "BUILD_WORKING_DIRECTORY"}
    with (
        mock.patch.dict("os.environ", env, clear=True),
        contextlib.chdir(cwd),
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
        mock.patch("sys.argv", ["volute", *args]),
    ):
        try:
            cli.run()
        except SystemExit as exit_:
            code = exit_.code
    returncode = code if isinstance(code, int) else 0 if code is None else 1
    return subprocess.CompletedProcess(
        args, returncode, stdout.getvalue(), stderr.getvalue()
    )


def main_program(body: str, declarations: str = "") -> str:
    """A program whose `main` is the body; `show(x)` prints x and a newline."""
    return "\n".join(
        (
            declarations,
            "show [T: Type] (value: T) {d: Display(T), IO} ="
            ' print(fmt("{}\\n", value));',
            f"main () {{IO}} = {body};",
        )
    )


def elaborate_text(text: str, config: vocab.BuildConfig | None = None) -> core.Program:
    cfg = vocab.build_config() if config is None else config
    parsed = parser.Parser().program_from_file("main", parse(text), cfg)
    return elaborator.elaborate(parsed, "main")


def compile_text(text: str, config: vocab.BuildConfig | None = None) -> mir.Program:
    return perceus.apply(mir.lower(tir.specialize(elaborate_text(text, config))))


def load_program(
    files: dict[str, str],
    entry: str = "app/main.volute",
    config: vocab.BuildConfig | None = None,
    dependencies: tuple[str, ...] | None = None,
    packages: Mapping[str, tuple[str, ...]] | None = None,
) -> mir.Program:
    """Write the files to a workspace (`src/` + entry), then lower to MIR.

    `packages` are those under `src/`, each with the packages it depends on,
    and `dependencies` those the entry depends on. Without them, every module
    directly under `src/` is a package that depends on none, and the entry
    depends on them all.
    """
    cfg = vocab.build_config() if config is None else config
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(textwrap.dedent(text), encoding="utf-8")
        if packages is None:
            packages = {path.stem: () for path in (root / "src").glob("*")}
        parsed = parser.Parser().parse_program(
            root / entry,
            tuple(packages) if dependencies is None else dependencies,
            {
                name: parser.Package(root / "src", needed)
                for name, needed in packages.items()
            },
            cfg,
        )
        checked = elaborator.elaborate(parsed, "main")
        return perceus.apply(mir.lower(tir.specialize(checked)))


def parse(text: str) -> ast.File:
    return parser.Parser().parse(source.File(Path("backend.volute"), text))
