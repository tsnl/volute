import contextlib
import io
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from volute import (
    ast,
    cli,
    core,
    elaborator,
    llvm,
    mir,
    parser,
    perceus,
    source,
    tir,
    vocab,
)
from volute.excepts import UserError

__all__ = [
    "BackendTests",
    "compile_text",
    "elaborate_text",
    "load_program",
    "main_program",
    "parse",
    "run_cli",
]


#
# Compiler tests
#


class BackendTests(unittest.TestCase):
    def test_externs_are_declared_under_their_link_names(self) -> None:
        src = llvm.emit(compile_text(main_program('print("hello")'))).ir
        self.assertIn('declare void @"volute_runtime__print_utf8"(ptr', src)
        # The host supplies one function for an import, not one per type.
        with self.assertRaises(UserError) as raised:
            compile_text(
                main_program("()", 'f = extern Π [T: Type] (x: T) unit from "f";')
            )
        self.assertEqual(raised.exception.id, "extern-signature")
        # Only the standard library binds a compiler intrinsic.
        with self.assertRaises(UserError) as raised:
            compile_text(
                main_program("()", 'f = intrinsic Π () usize from "heap_base";')
            )
        self.assertEqual(raised.exception.id, "intrinsic-outside-stdlib")

    def test_only_reachable_copies_are_lowered(self) -> None:
        program = compile_text(
            textwrap.dedent("""\
            main = λ () => (
              _ = identity(1) + identity(2);
            );
            unused = λ () Text => identity("never lowered");
            identity = λ [T: Type] (value: T) T => value;
            """)
        )
        names = [fn.name for fn in program.functions]
        self.assertEqual(names, ["main", "identity(i32)"])


#
# Test helpers
#


def run_cli(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run `volute ARGS` in this process, in `cwd`, as its own command would."""
    stdout, stderr = io.StringIO(), io.StringIO()
    code: object = 0
    with (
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
            'print = extern Π (text: Text) unit from "volute_runtime__print_utf8";',
            "show = λ [T: Type, impl d: Display(T)] (value: T) =>"
            ' print(fmt("{}\\n", value));',
            f"main = λ () => {body};",
        )
    )


def elaborate_text(
    text: str, config: vocab.BuildConfig = vocab.DEFAULT_CONFIG
) -> core.Program:
    parsed = parser.Parser().program_from_file("main", parse(text))
    return elaborator.elaborate(parsed, "main", config)


def compile_text(
    text: str, config: vocab.BuildConfig = vocab.DEFAULT_CONFIG
) -> mir.Program:
    return perceus.apply(mir.lower(tir.specialize(elaborate_text(text, config))))


def load_program(files: dict[str, str], entry: str = "app/main.volute") -> mir.Program:
    """Write the files to a workspace (`src/` + entry), then lower to MIR."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(textwrap.dedent(text))
        parsed = parser.Parser().parse_program(root / entry, root / "src")
        checked = elaborator.elaborate(parsed, "main", vocab.DEFAULT_CONFIG)
        return perceus.apply(mir.lower(tir.specialize(checked)))


def parse(text: str) -> ast.File:
    return parser.Parser().parse(source.File(Path("backend.volute"), text))


if __name__ == "__main__":
    unittest.main()
