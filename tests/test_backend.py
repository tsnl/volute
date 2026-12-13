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

    def test_rule_diagnostics(self) -> None:
        typeclass = "I = λ (T: Type) => struct { f: Π (it: T) i32 };\nS = struct {};\n"
        choice = "C = enum { A, B { value: i32 } };\n"
        point = "P = struct { a: i32 };\n"
        cases = {
            # The entry is a function of no arguments.
            "main = λ (x: i32) => ();": "invalid-entry",
            "main = 3;": "invalid-entry",
            "other = λ () => ();": "invalid-entry",
            # An operator on other than two scalars of one type is an instance.
            "main = λ () => 1.5 & 2.5;": "missing-implementation",
            "main = λ () => -true;": "missing-implementation",
            'main = λ () => "a" + "b";': "missing-implementation",
            "main = λ () => (x = [1]; y = x[i32(0)]; ());": "missing-implementation",
            "S = struct {};\nmain = λ () => (b = S {} == S {}; ());": (
                "missing-implementation"
            ),
            # A type parameter is opaque: it has what its `impl` binders give.
            "same = λ [T: Type] (a: T, b: T) bool => a == b;\nmain = λ () => ();": (
                "missing-implementation"
            ),
            typeclass
            + "g = λ [T: Type, impl i: I(T)] (v: T) i32 => v.x;\nmain = λ () => ();": (
                "missing-field"
            ),
            typeclass
            + "g = λ [T: Type, impl i: I(T)] (v: T) i32 => v;\nmain = λ () => ();": (
                "type-mismatch"
            ),
            "id = λ [T: Type] (x: T) i32 => x;\nmain = λ () => ();": "type-mismatch",
            typeclass
            + "g = λ [T: Type, impl i: I(T)] (x: T) => ();\nmain = λ () => g(S {});": (
                "missing-implementation"
            ),
            # Numbers and conversions.
            "main = λ () => i32(true);": "invalid-conversion",
            "main = λ () => (x = the(u8, 256); ());": "literal-out-of-range",
            "main = λ () => [];": "cannot-infer",
            "main = λ () => (x = if (true) 1 else false; ());": "type-mismatch",
            "main = λ () => (a = the(Span(i32), [1, 2]); ());": "type-mismatch",
            "main = λ () => (a = the(Arr(i32, 2), [1, 2, 3]); ());": "type-mismatch",
            # Instances.
            typeclass + "impl _ = I(S) {};\nmain = λ () => ();": "missing-field",
            typeclass
            + "impl _ = I(S) { f = λ (it) => 1, h = λ (it) => 2 };\nmain = λ () => ();": (
                "field-mismatch"
            ),
            typeclass + "impl _ = I(S) { f = λ (it) => () };\nmain = λ () => ();": (
                "type-mismatch"
            ),
            typeclass
            + "impl _ = I(S) { f = λ (it) => 1 };\n"
            + "impl _ = λ [T: Type] => I(T) { f = λ (it) => 2 };\n"
            + "f = λ [T: Type, impl i: I(T)] (it: T) i32 => i.f(it);\n"
            + "main = λ () => (x = f(S {}); ());": "overlapping-impls",
            "f = λ (impl x: i32) => ();\nmain = λ () => ();": "signature-mismatch",
            "derive(Show)\nS = struct {};\nmain = λ () => ();": "not-derivable",
            # Matches cover every value, and each arm can be reached.
            choice
            + "f = λ (c: C) i32 => match (c) { C.A => 1 };\nmain = λ () => ();": (
                "non-exhaustive-match"
            ),
            choice
            + "f = λ (c: C) i32 => match (c) { C.A => 1, C.B { value = 0 } => 2 };\n"
            + "main = λ () => ();": "non-exhaustive-match",
            choice
            + "f = λ (c: C) i32 => match (c) { C.A => 1, _ => 2, C.B => 3 };\n"
            + "main = λ () => ();": "unreachable-arm",
            choice + "main = λ () => (x = C.D; ());": "missing-case",
            choice + "main = λ () => (x = C.B; ());": "missing-field",
            choice + "main = λ () => match (1) { C.A => (), _ => () };": (
                "pattern-mismatch"
            ),
            point + "main = λ () => match (1) { P { a } => () };": "pattern-mismatch",
            point + "main = λ () => match (P { a = 1 }) { P { z } => () };": (
                "field-mismatch"
            ),
            "P = struct { x: i32, y: i32 };\n"
            "main = λ () => match (P { x = 1, y = 2 }) { P { x, y = x } => () };": (
                "duplicate-name"
            ),
            # A type that takes arguments is a function, applied before its
            # cases are named.
            "L = λ (T: Type) => enum { E, N { value: T } };\n"
            "main = λ () => (x = L.E; ());": "missing-field",
            # Constructions.
            point + "main = λ () => (p = P { a = 1, b = 2 }; ());": "field-mismatch",
            point + "main = λ () => (p = P {}; ());": "missing-field",
            point + "main = λ () => (p = P { a = 1, a = 2 }; ());": "duplicate-name",
            point + "main = λ () => (p = P { a = 1 }; q = p.z; ());": "missing-field",
            "C = enum { A };\nmain = λ () => (p = C {}; ());": "not-a-struct",
            "H = extern struct;\nmain = λ () => (h = H {}; ());": (
                "extern-struct-construction"
            ),
            # Names and calls.
            "f = λ (x: i32, x: i32) i32 => x;\nmain = λ () => ();": "duplicate-name",
            "a = 1;\na = 2;\nmain = λ () => ();": "duplicate-name",
            "i32 = 1;\nmain = λ () => ();": "duplicate-name",
            "main = λ () => missing(1);": "missing-symbol",
            "main = λ () => (t = text; ());": "missing-symbol",
            "main = λ () => (t = text.nothing; ());": "missing-symbol",
            "f = λ (x: i32) i32 => x;\nmain = λ () => (y = f(1, 2); ());": (
                "argument-count"
            ),
            "f = λ (x: i32) i32 => x;\nmain = λ () => (y = f(true); ());": (
                "type-mismatch"
            ),
            "main = λ () => (x = 1; x(2));": "type-mismatch",
            "main = λ () => (xs = [1, 2]; ys = xs.len; ());": "missing-field",
            "make = λ [U: Type] () i32 => 1;\nmain = λ () => (b = make(); ());": (
                "cannot-infer"
            ),
            # What a function's first line must say.
            "f = λ (x) => x;\nmain = λ () => ();": "missing-annotation",
            "loop = λ (n: i32) => loop(n);\nmain = λ () => ();": "missing-annotation",
            "x = y;\ny = x;\nmain = λ () => ();": "missing-annotation",
            # Copies and layouts.
            "Box = λ (T: Type) => struct { value: T };\n"
            "grow = λ [T: Type] (x: T) unit => grow(Box(T) { value = x });\n"
            "main = λ () => grow(1);": "specialization-limit",
            "main = λ () => (a = Option(Arr(i64, 1152921504606846976)).None; ());": (
                "array-too-long"
            ),
            "Bad = struct { next: Bad };\n"
            "main = λ () => (b = Option(Bad).None; ());": "infinite-size",
        }
        for text, id_ in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(text)
                self.assertEqual(raised.exception.id, id_)
        # An array too long to lay out is reported at the function that needs it.
        with self.assertRaises(UserError) as too_long:
            compile_text(
                "f = λ () => (a = Option(Arr(i64, 1152921504606846976)).None; ());\n"
                "main = λ () => f();"
            )
        self.assertEqual(too_long.exception.id, "array-too-long")
        self.assertEqual(too_long.exception.loc.span.beg.line, 0)

    def test_static_values_and_stuck_comparisons(self) -> None:
        read = 'read = extern Π () usize from "read";\n'
        cases = {
            # Only what is known while compiling can be in a type.
            read + "main = λ () => (n = read(); xs = array.fill(n, 0); ());": (
                "not-comptime"
            ),
            # A top-level binding is worked out while compiling.
            read + "n = read();\nmain = λ () => ();": "not-comptime",
            # Two types that differ whatever the static values are differ
            # where the function is written.
            "wrong = λ [n: usize] (xs: Arr(i32, n)) Span(i32) => xs;\n"
            "main = λ () => ();": "type-mismatch",
            # A function type says which of its parameters are static.
            "f = λ (g: Π (n: usize) Arr(i32, n)) i32 => 0;\n"
            "h = λ (k: usize) Arr(i32, 2) => [1, 2];\n"
            "main = λ () => (x = f(h); ());": "type-mismatch",
        }
        for text, id_ in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(text)
                self.assertEqual(raised.exception.id, id_)
        # A comparison that is stuck on a static value is asked in each copy,
        # and one that fails there is reported with that copy's values.
        stuck = "grow = λ [n: usize] (xs: Arr(i32, n)) Arr(i32, n + 1) => xs;\n"
        elaborate_text(stuck + "main = λ () => ();")
        with self.assertRaises(UserError) as raised:
            compile_text(stuck + "main = λ () => (ys = grow([1, 2]); ());")
        self.assertEqual(raised.exception.id, "type-mismatch")
        self.assertEqual(
            raised.exception.message,
            "expected Arr(i32, 3), found Arr(i32, 2), for the values this is used with",
        )
        self.assertEqual(raised.exception.loc.span.beg.line, 0)
        # In each copy, both sides are numbers.
        names = [
            fn.name
            for fn in compile_text(
                "twice = λ (n: usize) Arr(i32, n + n) => array.fill(2 * n, 7);\n"
                "main = λ () => (a = twice(1); b = twice(3); c = twice(1); ());"
            ).functions
        ]
        self.assertEqual(names, ["main", "twice(1)", "twice(3)"])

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

    # PORT-INSERT-HERE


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
