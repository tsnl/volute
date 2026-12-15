import dataclasses
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import cast

from tests.helpers import run_cli
from volute import ast, ast_gen, source
from volute.cst_gen import Parser
from volute.formatter import format_source

__all__ = ["FormatterTests"]


#
# Tests
#


class FormatterTests(unittest.TestCase):
    def test_every_volute_source_is_formatted_with_standard_comments(self) -> None:
        self.assertTrue(SOURCES)
        for path in SOURCES:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding="utf-8")
                self.assertEqual(format_text(text), text)
                for line in text.splitlines():
                    stripped = line.lstrip()
                    self.assertFalse(
                        stripped.startswith(("#!", "##")),
                        f"special comment in {path}: {line!r}",
                    )

    def test_formatting_preserves_ast_and_is_idempotent(self) -> None:
        for path in SOURCES:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding="utf-8")
                parsed = parse(text, path)
                formatted = format_text(text)
                self.assertEqual(
                    without_locations(parse(formatted, path)), without_locations(parsed)
                )
                self.assertEqual(format_text(formatted), formatted)

    def test_magic_trailing_commas_force_line_breaks(self) -> None:
        self.assert_formats(
            """
            export { Pair, Flat, }
            import { prelude.core { Eq, Ord, } prelude.text { Text } prelude.span }
            derive(Eq,)
            Pair = lambda (T: Type,) => struct { first: T, second: T, };
            Flat = struct {
              first: i32,
              second: i32
            };
            Shape = enum { Dot, Box { width: f32, height: f32, } };
            area = lambda [T: Type,] (shape: T, scale: f64,) {s: Shape(T),} f64 => s.area(shape,) * scale;
            xs = [1, 2,];
            p = Pair(i32) { first = 1, second = 2, };
            t = fmt("{} {}", 1, 2,);
            """,
            """
            export {
              Pair,
              Flat,
            }

            import {
              prelude.core {
                Eq,
                Ord,
              }
              prelude.text { Text }
              prelude.span
            }

            derive(
              Eq,
            )
            Pair = lambda (
              T: Type,
            ) => struct {
              first: T,
              second: T,
            };

            Flat = struct { first: i32, second: i32 };

            Shape = enum {
              Dot,
              Box {
                width: f32,
                height: f32,
              },
            };

            area = lambda [
              T: Type,
            ] (
              shape: T,
              scale: f64,
            ) {
              s: Shape(T),
            } f64 =>
              s.area(
                shape,
              ) * scale;

            xs = [
              1,
              2,
            ];

            p = Pair(i32) {
              first = 1,
              second = 2,
            };

            t = fmt(
              "{} {}",
              1,
              2,
            );
            """,
        )

    def test_bindings_and_empty_forms(self) -> None:
        self.assert_formats(
            """
            Marker=struct{};
            Handle  =  extern   struct;
            Shape = lambda (T: Type) => struct { area: Fn (T) f64, impl eq: Eq(T) };
            Fill = Fn [T: Type] (n: usize, T) Arr(T, n);
            Apply = Fn (Fn (A) B, A) B;
            impl _ = Shape(Marker) {};
            impl named = lambda [T: Type] {s: Shape(T)} => Shape(Box(T)) { area = lambda (it) => s.area(it.value) };
            print = extern Fn (text: Text) unit from "print";
            new = intrinsic Fn [T: Type] (value: T) Arc(T) from "arc_new";
            main = lambda () => ();
            get = lambda [T: Type] (it: Box(T)) T => it.value;
            call = lambda () => f():g(1)[0].h;
            """,
            """
            Marker = struct {};

            Handle = extern struct;

            Shape = lambda (T: Type) => struct { area: Fn (T) f64, impl eq: Eq(T) };

            Fill = Fn [T: Type] (n: usize, T) Arr(T, n);

            Apply = Fn (Fn (A) B, A) B;

            impl _ = Shape(Marker) {};

            impl named = lambda [T: Type] {s: Shape(T)} => Shape(Box(T)) { area = lambda (it) => s.area(it.value) };

            print = extern Fn (text: Text) unit from "print";

            new = intrinsic Fn [T: Type] (value: T) Arc(T) from "arc_new";

            main = lambda () => ();

            get = lambda [T: Type] (it: Box(T)) T => it.value;

            call = lambda () => f():g(1)[0].h;
            """,
        )

    def test_blocks_and_control_flow(self) -> None:
        self.assert_formats(
            """
            f = lambda (n: i32) i32 => (a = n + 1; g(a); impl s = t; _ = h(); a * 2);
            unit = lambda () => (g(); h(););
            paren = lambda (a: i32) i32 => (a + 1) * 2;
            short = lambda (c: bool) i32 => if (c) 1 else 2;
            chain = lambda (n: i32) i32 => if (n < 0) 0 - 1 else if (n == 0) 0 else 1;
            blocks = lambda (n: i32) i32 => if (n <= 1) n else (a = f(n - 1); a + 1);
            both = lambda (c: bool) => if (c) (g(); h()) else (h(); g());
            area = lambda (shape: Shape) f64 => match (shape) { Shape.Circle { radius } => 3.0 * radius, Shape.Empty => 0.0, _ => (a = 1.0; a) };
            long = lambda (o: Option(i32)) i32 => match (o) { Option(i32).Some { value } => if (value > 0) value else if (value == 0) 0 else 0 - value, Option(i32).None => 0 };
            value = if (a) b else if (c) d else e;
            """,
            """
            f = lambda (n: i32) i32 => (
              a = n + 1;
              g(a);
              impl s = t;
              _ = h();
              a * 2
            );

            unit = lambda () => (
              g();
              h();
            );

            paren = lambda (a: i32) i32 => (a + 1) * 2;

            short = lambda (c: bool) i32 => if (c) 1 else 2;

            chain = lambda (n: i32) i32 =>
              if (n < 0)
                0 - 1
              else if (n == 0)
                0
              else
                1;

            blocks = lambda (n: i32) i32 =>
              if (n <= 1)
                n
              else (
                a = f(n - 1);
                a + 1
              );

            both = lambda (c: bool) =>
              if (c) (
                g();
                h()
              ) else (
                h();
                g()
              );

            area = lambda (shape: Shape) f64 => match (shape) {
              Shape.Circle { radius } => 3.0 * radius,
              Shape.Empty => 0.0,
              _ => (
                a = 1.0;
                a
              ),
            };

            long = lambda (o: Option(i32)) i32 => match (o) {
              Option(i32).Some { value } =>
                if (value > 0)
                  value
                else if (value == 0)
                  0
                else
                  0 - value,
              Option(i32).None => 0,
            };

            value =
              if (a)
                b
              else if (c)
                d
              else
                e;
            """,
        )

    def test_comments_are_preserved_everywhere(self) -> None:
        self.assert_formats(
            """
            # File comment.

            # Above the export.
            export { a }
            import {
              # Above a group.
              geo.shapes { Circle }
            }

            # Above a binding.
            cfg(os = linux)
            Point = struct {
              # The x.
              x: i32, y: i32 };

            Shape = enum {
              # No shape.
              Empty, Dot };

            f = lambda (x: i32, # After x.
              y: i32) i32 => ( # After the parenthesis.
              a = g(x); # After a.
              # Above b.
              b = match (a) {
                # Above an arm.
                0 => 1,
                _ =>
                  # Above an arm's body.
                  2,
              };
              if (a > b)
                # In the first arm.
                a
              else
                # In the last arm.
                b
            );

            g = lambda (x: i32) i32 =>
              # Above a body.
              x;

            h = call(
              # Above an argument.
              1,
              2,
            );
            # At the end.
            """,
            """
            # File comment.

            # Above the export.
            export { a }

            import {
              # Above a group.
              geo.shapes { Circle }
            }

            # Above a binding.
            cfg(os = linux)
            Point = struct {
              # The x.
              x: i32,
              y: i32,
            };

            Shape = enum {
              # No shape.
              Empty,
              Dot,
            };

            f = lambda (
              # After x.
              x: i32,
              y: i32,
            ) i32 => (
              # After the parenthesis.
              # After a.
              a = g(x);
              # Above b.
              b = match (a) {
                # Above an arm.
                0 => 1,
                _ =>
                  # Above an arm's body.
                  2,
              };
              if (a > b)
                # In the first arm.
                a
              else
                # In the last arm.
                b
            );

            g = lambda (x: i32) i32 =>
              # Above a body.
              x;

            h = call(
              # Above an argument.
              1,
              2,
            );

            # At the end.
            """,
        )

    def test_curly_packs_format_cleanly(self) -> None:
        self.assert_formats(
            """
            each = lambda [T: Type, E: Type] (f: Fn (x: T) { E | IO } unit, x: T) { E | IO } => f(x);
            main = lambda () { IO } => each(lambda (x) => print(x), "a");
            not = lambda (x: bool) => ! x;
            """,
            """
            each = lambda [T: Type, E: Type] (f: Fn (x: T) {E | IO} unit, x: T) {E | IO} => f(x);

            main = lambda () {IO} => each(lambda (x) => print(x), "a");

            not = lambda (x: bool) => !x;
            """,
        )

    def test_empty_and_comment_only_files(self) -> None:
        self.assertEqual(format_text(""), "")
        self.assertEqual(format_text("   \n\n"), "")
        self.assert_formats(
            "# Just a note.\n# Line two.\n", "# Just a note.\n# Line two.\n"
        )

    def test_literals_and_escapes(self) -> None:
        self.assert_formats(
            r"""
            f = lambda () => fmt("{{a}} {} {} {} {}\n\"q\" \u{e9}\t\\", 2.5e2, 1e-7, 007, "\0");
            g = lambda (p: Box) i32 => match (p) { Box { a = -1 } => -1, Box { a = 007 } => 7, _ => 0 };
            shader = include_str("a.wgsl",);
            kernel = include_bytes ( "a.spv" );
            """,
            r"""
            f = lambda () => fmt("{{a}} {} {} {} {}\n\"q\" é\t\\", 250.0, 1e-07, 7, "\0");

            g = lambda (p: Box) i32 => match (p) {
              Box { a = -1 } => -1,
              Box { a = 7 } => 7,
              _ => 0,
            };

            shader = include_str(
              "a.wgsl",
            );

            kernel = include_bytes("a.spv");
            """,
        )

    def test_cfg_attribute_formatting(self) -> None:
        self.assert_formats(
            """
            import { cfg(os = linux) cfg(arch = x86_64,) host.linux { now } }
            cfg(os=linux,arch=x86_64) cfg(os = linux)
            derive(Eq) now = extern Fn () f64 from "linux_now";
            cfg(os = macos) impl _ = Clock(Mac) {};
            """,
            """
            import {
              cfg(os = linux) cfg(
                arch = x86_64,
              ) host.linux { now }
            }

            cfg(os = linux, arch = x86_64)
            cfg(os = linux)
            derive(Eq)
            now = extern Fn () f64 from "linux_now";

            cfg(os = macos)
            impl _ = Clock(Mac) {};
            """,
        )

    def test_cli_format_in_place_check_and_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "build").mkdir()
            (root / ".hidden").mkdir()
            source_file = root / "src/app.volute"
            source_file.write_text("A=struct{x:i32};\n", encoding="utf-8")
            ignored_build = root / "build/gen.volute"
            ignored_build.write_text("B=struct{y:i32};\n", encoding="utf-8")
            ignored_hidden = root / ".hidden/secret.volute"
            ignored_hidden.write_text("C=struct{z:i32};\n", encoding="utf-8")

            check_fail = run_cli(root, "format", "--check")
            self.assertEqual(check_fail.returncode, 1)
            self.assertEqual(check_fail.stdout.strip(), str(Path("src/app.volute")))
            self.assertEqual(
                source_file.read_text(encoding="utf-8"), "A=struct{x:i32};\n"
            )

            formatted = run_cli(root, "format")
            self.assertEqual(formatted.returncode, 0, formatted.stderr)
            self.assertEqual(
                source_file.read_text(encoding="utf-8"), "A = struct { x: i32 };\n"
            )
            self.assertEqual(
                ignored_build.read_text(encoding="utf-8"), "B=struct{y:i32};\n"
            )
            self.assertEqual(
                ignored_hidden.read_text(encoding="utf-8"), "C=struct{z:i32};\n"
            )

            check_pass = run_cli(root, "format", "--check")
            self.assertEqual(check_pass.returncode, 0, check_pass.stderr)
            self.assertEqual(check_pass.stdout, "")

            bad = root / "bad.volute"
            bad.write_text("A = struct {\n", encoding="utf-8")
            broken = run_cli(root, "format", str(bad))
            self.assertEqual(broken.returncode, 1)
            self.assertIn("invalid-syntax", broken.stderr)

    def test_formatter_regressions(self) -> None:
        # Empty `import {}`, empty `match (x) {}`, end-of-block comments, huge int
        # literals, `##` comment normalization, and invisible Unicode escaping.
        self.assert_formats(
            """
            import {}

            ## Heading
            f = lambda (e: Empty) never => (
              # Inside block before end.
              match (e) {}
              # At end of block.
            );

            huge = 0009999999999999999999999999999999999999999999999999;

            invis = "\\u{200b}\\u{7f}\\u{85}";
            """,
            """
            import {}

            ## Heading
            f = lambda (e: Empty) never => (
              # Inside block before end.
              match (e) {}
              # At end of block.
            );

            huge = 9999999999999999999999999999999999999999999999999;

            invis = "\\u{200b}\\u{7f}\\u{85}";
            """,
        )

    def assert_formats(self, text: str, expected: str | None = None) -> None:
        """`text` formats to `expected` (itself when not given), and that
        is then left as it is."""
        text = textwrap.dedent(text).lstrip("\n")
        wanted = text if expected is None else textwrap.dedent(expected).lstrip("\n")
        formatted = format_text(text)
        self.assertEqual(formatted, wanted)
        self.assertEqual(format_text(formatted), formatted)


#
# Test helpers
#


ROOT = Path(__file__).parents[1]
SOURCES = sorted(
    [
        *ROOT.glob("examples/*.volute"),
        *ROOT.glob("packages/**/*.volute"),
        *ROOT.glob("src/volute/lib/**/*.volute"),
        *ROOT.glob("tests/programs/*/*.volute"),
    ]
)
parser = Parser()


def format_text(text: str) -> str:
    return format_source(
        source.File(Path("test.volute"), text), parser.tree_sitter_parser
    )


def parse(text: str, path: Path = Path("test.volute")) -> ast.File:
    return ast_gen.lower_file(parser.parse(source.File(path, text)))


def without_locations(value: object) -> object:
    """Compare ASTs ignoring source locations."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        names = (f.name for f in dataclasses.fields(value) if f.name != "loc")
        fields = (cast(object, getattr(value, name)) for name in names)
        return (type(value).__name__, *map(without_locations, fields))
    if isinstance(value, tuple):
        return tuple(map(without_locations, cast(tuple[object, ...], value)))
    return value


if __name__ == "__main__":
    unittest.main()
