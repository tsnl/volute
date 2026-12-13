import contextlib
import io
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from volute import ast, cli, llvm, mir, parser, perceus, source, tir, vocab
from volute.excepts import InternalError, UserError

__all__ = ["BackendTests"]


#
# Compiler tests
#


class BackendTests(unittest.TestCase):
    def test_static_calls_and_extern_signatures(self) -> None:
        file = parse(
            'struct Print extern def print_utf8(text: Text) from "print" struct Main def main() = Print::print_utf8("hello")'
        )
        print_struct, print_impl, main_struct, main_impl = file.definitions
        assert isinstance(print_struct, ast.Struct)
        assert isinstance(print_impl, ast.Impl)
        assert isinstance(main_struct, ast.Struct)
        assert isinstance(main_impl, ast.Impl)
        self.assertEqual(print_impl.defs[0].link_name, "print")
        self.assertIsNone(print_impl.defs[0].body)
        self.assertIsInstance(main_impl.defs[0].body, ast.StaticMethodCallExpr)
        src = llvm.emit(
            perceus.apply(
                mir.lower(
                    tir.elaborate(
                        parser.Parser().program_from_file("main", file), "Main"
                    )
                )
            )
        ).ir
        self.assertIn('declare void @"print"(ptr', src)
        # Fields stay in braces, and a trait declares no imports.
        for text in (
            'struct A { extern def f() from "f" }',
            'struct A { intrinsic def f() from "f" }',
            'trait T = extern def f() from "f"',
            'trait T = intrinsic def f() from "f"',
            'struct A extern def f(x) from "f"',
            'struct A extern f(x: Int32) from "f"',
            'struct A intrinsic f(x: Int32) from "f"',
            "struct A def f() = A.field",
            "extern Print = print(text: Text)",
        ):
            with self.subTest(text=text), self.assertRaises(UserError):
                parse(text)
        # The host supplies one function for an import, not one per type.
        for text in (
            'struct A extern def f<T>(x: T) from "f"',
            'struct A<T> { x: T } extern def f() from "f"',
            'struct A extern def f<T>(x: T) from "volute_intrinsic__id"',
        ):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(text + " struct Main def main() = ()")
            self.assertEqual(raised.exception.id, "extern-signature")
        # `intrinsic def` is reserved for stdlib (`prelude` and `std`) modules.
        for text in (
            'struct A intrinsic def f() noa -> USize from "heap_base"',
            'struct A intrinsic def f<T>() noa -> USize from "size_of"',
        ):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(text + " struct Main def main() = ()")
            self.assertEqual(raised.exception.id, "intrinsic-outside-stdlib")

    def test_an_extern_def_is_a_method(self) -> None:
        # It may take `self`, sit beside defined methods, and satisfy a trait.
        declarations = textwrap.dedent("""\
            trait Sink =
              def write(self, text: Text)
              def line(self, text: Text) = self.write(fmt("{}\\n", text))
            struct Console { tag: Int32 }
            impl Console: Sink =
              extern def write(self, text: Text) from "volute_runtime__write_to"
            struct Null
            impl Null: Sink =
              extern def write(self, text: Text) from "volute_runtime__print_utf8"
            struct G
              def twice<S: Sink>(sink: S, text: Text) = sink.line(text); sink.line(text)
            """)
        # `self` is handed to the host first, unless it has no size.
        src = llvm.emit(
            compile_text(main_program('Console { tag = 1 }.line("x")', declarations))
        ).ir
        self.assertIn("volute_runtime__write_to", src)
        self.assertIn("main_Console_as_main_Sink_write", src)
        failures = {
            # An extern def is held to the trait's signature like any method.
            'trait Tr =\n    def f(self) -> Int32\nstruct S\nimpl S: Tr =\n    extern def f(self) -> Text from "f"': "signature-mismatch",
            'trait Tr =\n    def f(self) -> Int32 = 1\nstruct S\nimpl S: Tr =\n    extern def f(self) -> Int32 from "f"': "override",
        }
        for extra, id_ in failures.items():
            with self.subTest(extra=extra):
                with self.assertRaises(UserError) as raised:
                    compile_text(main_program('Print::print("x")', extra))
                self.assertEqual(raised.exception.id, id_)

    def test_only_reachable_specializations_are_lowered(self) -> None:
        src = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                struct Main
                  def main() -> Int32 = Identity::id(1) + Identity::id(2)
                  def unused() -> Text = Identity::id("never lowered")
                struct Identity
                  def id<T>(value: T) -> T = value
                """)
            )
        ).ir
        self.assertIn("volute_main", src)
        self.assertIn("main_Identity_id_Int32", src)
        self.assertNotIn("unused", src)
        self.assertNotIn("never lowered", src)

    def test_rule_diagnostics(self) -> None:
        cases = (
            (
                "struct Main def main(self) = ()",
                "invalid-entry",
            ),
            (
                "struct Main def main(x: Int32) = ()",
                "invalid-entry",
            ),
            (
                "struct Main<T> { value: T } def main() = ()",
                "invalid-entry",
            ),
            (
                "struct Main def main() = 1.5 & 2.5",
                "unsatisfied-bound",
            ),
            (
                "struct Main def main() = -true",
                "unsatisfied-bound",
            ),
            (
                'struct Main def main() = "a" + "b"',
                "unsatisfied-bound",
            ),
            (
                "struct Main def main() = Int32(true)",
                "invalid-conversion",
            ),
            (
                "struct Main def main() = let x: UInt8 = 256 in ()",
                "literal-out-of-range",
            ),
            (
                "struct Main def main() = let x = [1] in let y = x[Int32(0)] in ()",
                "type-mismatch",
            ),
            (
                "struct Main def main() = []",
                "missing-annotation",
            ),
            (
                "struct Main def main() = let x = if true then 1 else false in ()",
                "type-mismatch",
            ),
            (
                "trait I = def f(self) -> Int32 def g(self) -> Int32 = 1 "
                "struct S impl S: I = def f(self) -> Int32 = 2 def g(self) -> Int32 = 3",
                "override",
            ),
            (
                "trait I = def f(self) -> Int32 struct S impl S: I",
                "missing-implementation",
            ),
            (
                "trait I = def f(self) -> Int32 struct S impl S: I = def h(self) = ()",
                "not-a-trait-method",
            ),
            ("struct S impl S: Int32", "not-a-trait"),
            (
                "struct Main def main() = let a: Span<Int32> = [1, 2] in ()",
                "type-mismatch",
            ),
            (
                "struct Main def main() = let b = [1] == [1] in ()",
                "unsatisfied-bound",
            ),
            # Bounds hold wherever a type is written, used or not.
            (
                "trait Shape = def area(self) -> Int32 struct Inner<U: Shape> { u: U } struct Box<T> { inner: Inner<T> }",
                "unsatisfied-bound",
            ),
            (
                "trait Shape = def area(self) -> Int32 struct Inner<U: Shape> { u: U } enum E<T> | A { value: Inner<T> }",
                "unsatisfied-bound",
            ),
            (
                "trait Shape = def area(self) -> Int32 struct Inner<U: Shape> { u: U } struct S def f(x: Inner<Int32>) = ()",
                "unsatisfied-bound",
            ),
            (
                "trait Shape = def area(self) -> Int32 trait Tr struct Inner<U: Shape> { u: U } for<T> impl Inner<T>: Tr",
                "unsatisfied-bound",
            ),
            (
                "trait Shape = def area(self) -> Int32 struct Inner<U: Shape> { u: U } trait K = def f(self) -> Inner<Bool>",
                "unsatisfied-bound",
            ),
            ("derive(Show) struct S", "not-derivable"),
            (
                "struct S struct Main def main() = let b = S {} == S {} in ()",
                "unsatisfied-bound",
            ),
            (
                "struct Main def same<T>(a: T, b: T) -> Bool = a == b "
                "def main() = let b = Main::same(1, 1) in ()",
                "unsatisfied-bound",
            ),
            (
                "derive(Eq) struct S struct Main def main() = let b = S {} == S {} in ()",
                "unsatisfied-bound",
            ),
            ("trait E: Missing", "missing-symbol"),
            (
                "trait P = def p(self) -> Int32 trait E: P struct S impl S: E "
                "struct Main def g<T: E>(x: T) = () def main() = Main::g(S {})",
                "unsatisfied-bound",
            ),
            (
                "trait A = def a(self) -> Int32 trait B = def b(self) -> Int32 for<T: B> impl T: A = def a(self) -> Int32 = self.b() for<T: A> impl T: B = def b(self) -> Int32 = self.a() struct Main def main() = let x = 1.a() in ()",
                "bound-cycle",
            ),
            (
                "struct Main def main() = let a: [2]Int32 = [1, 2, 3] in ()",
                "type-mismatch",
            ),
            (
                "trait Tr struct S for<T> impl S: Tr",
                "unconstrained-type-parameter",
            ),
            ("struct S<T: Int32> { x: T }", "not-a-trait"),
            (
                "trait I = def f(self) -> Int32 struct S impl S: I = def f(self) = () "
                "struct Main def main() = let x = S {}.f() in ()",
                "signature-mismatch",
            ),
            (
                "trait I = def f(self) -> Int32 struct S "
                "impl S: I = def f(self) -> Int32 = 1 for<T> impl T: I = def f(self) -> Int32 = 2 "
                "struct Main def main() = let x = S {}.f() in ()",
                "overlapping-impls",
            ),
            (
                # Overlapping blanket impls are rejected at declaration time.
                "trait A trait B trait I = def f(self) -> Int32 struct S "
                "impl S: A impl S: B "
                "for<T: A> impl T: I = def f(self) -> Int32 = 1 for<T: B> impl T: I = def f(self) -> Int32 = 2 "
                "struct Main def main() = let x = S {}.f() in ()",
                "overlapping-impls",
            ),
            (
                # Partial overlap between generic impls is rejected via symmetric unification.
                "trait Tr = def f(self) -> Int32 struct Pair<A, B> { a: A, b: B } "
                "for<T> impl Pair<T, Int32>: Tr = def f(self) -> Int32 = 1 "
                "for<U> impl Pair<Int32, U>: Tr = def f(self) -> Int32 = 2 "
                "struct Main def main() = ()",
                "overlapping-impls",
            ),
            (
                # Array whose byte size overflows 64-bit size limit is rejected.
                "struct Main def main() = let a: Option<[1152921504606846976]Int64> = Option::None in ()",
                "array-too-long",
            ),
            (
                "trait I = def f(self) -> Int32 struct S struct Main "
                "def g<T: I>(x: T) = () def main() = Main::g(S {})",
                "unsatisfied-bound",
            ),
            (
                "trait I = def f(self) -> Int32 struct S struct B<T: I> { x: T } "
                "struct Main def main() = let b = B { x = S {} } in ()",
                "unsatisfied-bound",
            ),
            (
                "trait I = def f(self) -> Int32 struct S "
                "struct Main def main() = let i: I = S {} in ()",
                "trait-as-type",
            ),
            (
                "enum C | A | B { value: Int32 } struct Main def f(c: C) -> Int32 = match c with | C::A -> 1 "
                "def main() = let x = Main::f(C::A) in ()",
                "non-exhaustive-match",
            ),
            (
                "enum C | A | B { value: Int32 } struct Main def f(c: C) -> Int32 = match c with | C::A -> 1 | C::B { value = 0 } -> 2 "
                "def main() = let x = Main::f(C::A) in ()",
                "non-exhaustive-match",
            ),
            (
                "enum C | A | B { value: Int32 } struct Main def main() = let x = C::D in ()",
                "missing-case",
            ),
            (
                "enum C | A | B { value: Int32 } struct Main def main() = let x = C::B in ()",
                "field-mismatch",
            ),
            (
                "enum C | A | B { value: Int32 } struct Main def main() = let x = C::A == C::A in ()",
                "unsatisfied-bound",
            ),
            (
                "enum C | A | B { value: Int32 } struct Main def main() = match 1 with | C::A -> () | _ -> ()",
                "pattern-mismatch",
            ),
            (
                "enum L<T> | E | N { value: T } struct Main def main() = let x = L::E in ()",
                "cannot-infer",
            ),
            (
                "enum C | A | B { value: Int32 } struct Main def main() = let C::A = C::A in ()",
                "refutable-pattern",
            ),
            (
                "struct P { a: Int32 } struct Main def main() = let P { a = 1 } = P { a = 2 } in ()",
                "refutable-pattern",
            ),
            (
                "struct P { a: Int32 } struct Main def main() = let P { a } = 1 in ()",
                "pattern-mismatch",
            ),
            (
                "struct P { a: Int32 } struct Main def main() = let P { z } = P { a = 1 } in ()",
                "missing-field",
            ),
            # A type parameter is opaque: it has its bounds' methods alone.
            (
                "trait I = def f(self) -> Int32 struct S { x: Int32 } impl S: I = def f(self) -> Int32 = self.x struct Main "
                "def g<T: I>(v: T) -> Int32 = v.x def main() = let y = Main::g(S { x = 1 }) in ()",
                "missing-field",
            ),
            (
                "trait I = def f(self) -> Int32 struct S { x: Int32 } impl S: I = def f(self) -> Int32 = self.x struct Main "
                "def g<T: I>(v: T) -> Int32 = v def main() = let y = Main::g(S { x = 1 }) in ()",
                "type-mismatch",
            ),
            (
                "trait I = def f(self) -> Int32 struct S { x: Int32 } impl S: I = def f(self) -> Int32 = self.x struct Main "
                "def g<T>(v: T) -> Int32 = v.f() def main() = let y = Main::g(S { x = 1 }) in ()",
                "missing-method",
            ),
            (
                "struct Box<T> { value: T } def make<U>() -> Int32 = 1 "
                "struct Main def main() = let b = Box<Int32>::make() in ()",
                "cannot-infer",
            ),
            (
                "struct Box<T> { value: T } "
                "struct Main def grow<T>(x: T) = Main::grow(Box { value = x }) "
                "def main() = Main::grow(1)",
                "specialization-limit",
            ),
            (
                "struct P { x: Int32, y: Int32 } "
                "struct Main def main() = let P { x, x } = P { x = 1, y = 2 } in ()",
                "duplicate-name",
            ),
            (
                "trait Shape = def area(self) -> Int32 "
                "struct Box<T: Shape> { x: T } def tag() -> Int32 = 1 "
                "struct Main def main() -> Int32 = Box<Int32>::tag()",
                "unsatisfied-bound",
            ),
        )
        for text, id_ in cases:
            with self.subTest(text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(text)
                self.assertEqual(raised.exception.id, id_)
        # An array too long to lay out is reported at the method that needs it.
        with self.assertRaises(UserError) as too_long:
            compile_text(
                "struct K def f() = let a: Option<[1152921504606846976]Int64> = Option::None in ()\n"
                "struct Main def main() = K::f()"
            )
        self.assertEqual(too_long.exception.id, "array-too-long")
        self.assertEqual(too_long.exception.loc.span.beg.line, 0)
        # Struct construction propagates inferred type parameters left-to-right.
        compile_text(
            "enum Box<T> | Empty | Full { value: T } "
            "struct Pair<T> { left: T, right: Box<T> } "
            "struct Main def main() = let p = Pair { left = 1, right = Box::Empty } in ()"
        )

    def test_zero_size_types_are_erased(self) -> None:
        program = textwrap.dedent("""\
            struct Marker
            struct Wrapped { marker: Marker, nothing: Unit }
            struct Mixed { a: Unit, b: Int32, c: Marker, d: Int32 }
              def sum(self) -> Int32 = self.b + self.d
            enum Maybe<T> | None | Some { value: T }
            struct Main
              def id<T>(x: T) -> T = x
              def payload(m: Maybe<Unit>) -> Int32 =
                match m with
                  | Maybe::Some { value = () } -> 7
                  | Maybe::None -> 0
              def main() -> Int32 =
                let u = () in
                let w = Wrapped { marker = Marker {}, nothing = Main::id(u) } in
                let m = Mixed { d = 4, c = w.marker, b = 3, a = w.nothing } in
                let units: [3]Unit = [(), (), ()] in
                let none: [0]Int32 = [] in
                m.sum() * 1000 + Int32(units.len()) * 100 + Main::payload(Maybe::Some { value = () }) * 10 + Int32(none.len())
            """)
        compiled = compile_text(program)
        src = llvm.emit(compiled).ir
        self.assertNotIn("main_Wrapped", src)
        self.assertNotIn("main_Marker", src)
        self.assertIn("main_Mixed", src)

    def test_modules(self) -> None:
        files = {
            "src/geo/points.volute": """\
                export { Point, Area }
                struct Point { x: Int32, y: Int32 }
                  def sum(self) -> Int32 = self.x + self.y
                struct Hidden
                trait Area =
                  def area(self) -> Int32
                impl Point: Area =
                  def area(self) -> Int32 = self.x * self.y
                """,
            "src/other.volute": """\
                export { Point, Maker }
                # Another Point, which must not collide with geo.points'.
                struct Point { z: Int64 }
                struct Maker
                  def make() -> Point = Point { z = 7 }
                  def z(p: Point) -> Int32 = Int32(p.z)
                """,
            "app/main.volute": """\
                import {
                  geo.points { Point, Area }
                  other { Maker }
                }
                struct Main
                  def total<T: Area>(shape: T) -> Int32 = shape.area()
                  def main() -> Int32 =
                    let p = Point { x = 2, y = 3 } in
                    p.sum() * 1000 + Main::total(p) * 10 + Maker::z(Maker::make())
                """,
        }
        # A module `pkg.volute` sits beside its sibling `pkg/` directory and can re-export symbols;
        # entry scripts outside `src/` may share its stem (`app/pkg.volute`) without colliding.
        # `__lib__.volute` is not resolved as a directory module, and entry scripts under `app/` cannot be imported.
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "src/legacy/__lib__.volute": "export { Value } struct Value",
                    "app/main.volute": "import { legacy { Value } } struct Main",
                }
            )
        self.assertEqual(raised.exception.id, "missing-module")
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "app/helper.volute": "export { Helper } struct Helper",
                    "app/main.volute": "import { helper { Helper } } struct Main",
                }
            )
        self.assertEqual(raised.exception.id, "missing-module")
        # Entry files can explicitly import prelude submodules through `parse_program`.
        failures = {
            "import { geo.points { Hidden } } struct Main": "missing-symbol",
            "import { nowhere { Thing } } struct Main": "missing-module",
            "import { geo.points { Point } } struct Point": "duplicate-name",
            "import { geo.points { Point } } struct Main impl Point = def f() = ()": "orphan-impl",
            # A builtin type belongs to no module.
            "struct Main impl Text = def f() = ()": "orphan-impl",
            # A trait's methods are in scope only where the trait is.
            "import { geo.points { Point } } struct Main "
            "def main() = let s = Point { x = 1, y = 2 }.area() in ()": "missing-method",
        }
        for main, id_ in failures.items():
            with self.subTest(main=main), self.assertRaises(UserError) as raised:
                load_program({**files, "app/main.volute": main})
            self.assertEqual(raised.exception.id, id_)
        # A generic method's parameter types mean what they do where they
        # are written: `Hidden` and `Self` are not the caller's.
        # `prelude` and `std` are reserved stdlib namespaces: workspace files under `src/`
        # cannot shadow them or be compiled as stdlib modules.
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "app/main.volute": "import { prelude { Thing } } struct Main",
                    "src/prelude.volute": "export { Thing } struct Thing",
                }
            )
        self.assertEqual(raised.exception.id, "missing-symbol")
        for reserved in ("src/prelude.volute", "src/std/webgpu.volute"):
            with (
                self.subTest(reserved=reserved),
                self.assertRaises(UserError) as raised,
            ):
                load_program({reserved: "struct Main def main() = ()"}, entry=reserved)
            self.assertEqual(raised.exception.id, "duplicate-name")
        for reserved_name in ("prelude", "prelude.extra", "std", "std.webgpu"):
            with (
                self.subTest(reserved_name=reserved_name),
                self.assertRaises(UserError) as raised,
            ):
                parser.Parser().program_from_file(reserved_name, parse("struct Main"))
            self.assertEqual(raised.exception.id, "duplicate-name")
        # Nor does a declaration or a type parameter take a name a type has.
        for text in (
            "struct Int32 { flag: Bool }",
            "enum Self | A",
            "struct S def f<Text>(x: Text) = ()",
            "struct P struct S def f<P>(x: P) = ()",
            "struct B<T> { x: T } def f<T>(self, y: T) = ()",
        ):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(f"struct Main {text}")
            self.assertEqual(raised.exception.id, "duplicate-name")
        # Taking one of the prelude's names is reported where it is declared.
        with self.assertRaises(UserError) as raised:
            compile_text("struct Main\n\nstruct Display")
        self.assertEqual(raised.exception.id, "duplicate-name")
        self.assertEqual(raised.exception.loc.span.beg.line, 2)

    def test_fmt(self) -> None:
        # However many parts, the text is built by one join.
        fmt_main = next(
            f
            for f in compile_text(
                main_program('show(fmt("{} {} {}", 1, 2, 3))')
            ).functions
            if f.export == "main"
        )
        joins = [
            s
            for s in perceus.iter_stmts(fmt_main.body)
            if isinstance(s, mir.Call) and s.callee == "$text_join"
        ]
        self.assertEqual(len(joins), 1)
        failures = {
            'Print::print(fmt("{} {}", 1))': "argument-count",
            'Print::print(fmt("none", 1))': "argument-count",
            'Print::print(fmt("{}", Main {}))': "unsatisfied-bound",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body):
                with self.assertRaises(UserError) as raised:
                    compile_text(main_program(body))
                self.assertEqual(raised.exception.id, id_)
        for literal in ('"{x}"', '"{"', '"}"', '"{0}"', '"{} }"'):
            with self.subTest(literal=literal):
                with self.assertRaises(UserError) as raised:
                    parse(main_program(f"Print::print(fmt({literal}, 1))"))
                self.assertEqual(raised.exception.id, "invalid-format")
        # `<<` shifts integers, and nothing else.
        with self.assertRaises(UserError) as raised:
            compile_text("struct S struct Main def main() = let x = S {} << 1 in ()")
        self.assertEqual(raised.exception.id, "unsatisfied-bound")

    def test_include_str(self) -> None:
        files = {
            "app/main.volute": """\
                import { gfx.shaders { Shaders } }
                struct Main
                  def vertex() noa -> Text = include_str("tri.wgsl")
                  def common() noa -> Text = include_str("../shared/common.wgsl",)
                  def empty() noa -> Text = include_str("empty.txt")
                  def main() -> USize =
                    Main::vertex().len() + Main::common().len()
                      + Shaders::fragment().len() + Main::empty().len()
                """,
            "app/tri.wgsl": "@vertex\nfn vs() -> @builtin(position) vec4f\n",
            "app/empty.txt": "",
            "shared/common.wgsl": "// shared é🐚\n",
            "src/gfx/shaders.volute": """\
                export { Shaders }
                struct Shaders
                  def fragment() noa -> Text = include_str("frag.wgsl")
                """,
            "src/gfx/frag.wgsl": "@fragment\nfn fs() -> @location(0) vec4f\n",
        }
        # Each file is found next to the source that includes it.
        ir = llvm.emit(load_program(files)).ir
        for included in ("fn vs() -> @builtin", "// shared ", "fn fs() -> @location"):
            self.assertIn(included, ir)
        for bad_path in ("missing.wgsl", "", "/shader.wgsl", "."):
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(UserError) as raised:
                    load_program(
                        {
                            "app/main.volute": (
                                f'struct Main def main() -> Text = include_str("{bad_path}")'
                            )
                        }
                    )
                self.assertEqual(raised.exception.id, "include-failed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bad.bin").write_bytes(b"\xff\xfe")
            main_path = root / "main.volute"
            main_path.write_text(
                'struct Main def main() -> Text = include_str("bad.bin")'
            )
            with self.assertRaises(UserError) as raised:
                parsed = parser.Parser().parse_program(main_path, root / "src")
                tir.elaborate(parsed, "Main")
            self.assertEqual(raised.exception.id, "include-failed")

    def test_text_literals(self) -> None:
        # Longer than an instruction can list; equal literals share their data.
        long = "x" * 20000
        text = main_program(f'Print::print("{long}\\n"); Print::print("{long}\\n")')
        self.assertEqual(llvm.emit(compile_text(text)).ir.count("x" * 20000), 1)
        for literal in (
            r'"\q"',
            r'"\x41"',
            r'"\u00e9"',
            r'"\u{D800}"',
            r'"\u{110000}"',
            r'"\N{BULLET}"',
        ):
            with self.subTest(literal=literal), self.assertRaises(UserError) as raised:
                parse(main_program(f"Print::print({literal})"))
            self.assertEqual(raised.exception.id, "invalid-escape")
        with self.assertRaises(UserError) as raised:
            parse(r'struct E extern def f() from "\x"')
        self.assertEqual(raised.exception.id, "invalid-escape")

    def test_number_rules(self) -> None:
        # The least value divided by -1 traps at every width, as a zero divisor does.
        failures = {
            "let x: UInt8 = -1 in ()": "literal-out-of-range",
            "let x: Int8 = 128 in ()": "literal-out-of-range",
            "show(1e999)": "literal-out-of-range",
            "let f: Float32 = 1e39 in ()": "literal-out-of-range",
            "let x: UInt32 = 5 in show(-x)": "unsatisfied-bound",
            # Explicit mismatched operand types still fail against the expected type.
            "let x: Int32 = Int64(1) + 2 in ()": "type-mismatch",
            "let x: UInt8 = 1 + Int32(2) in ()": "type-mismatch",
            "let y: Float32 = Float64(1.0) / 3.0 in ()": "type-mismatch",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body))
            self.assertEqual(raised.exception.id, id_)

    def test_patterns_are_checked(self) -> None:
        declarations = textwrap.dedent("""\
            enum E
              | A { value: Int32 }
              | B
            derive(PartialEq)
            enum One
              | Only { value: Int32 }
            struct P { x: Bool, y: Bool }
            """)
        failures = {
            # An arm the arms before it leave nothing for.
            "show(match true with | _ -> 1 | true -> 2)": "unreachable-arm",
            "show(match true with | true -> 1 | false -> 2 | _ -> 3)": "unreachable-arm",
            "show(match 5 with | 1 -> 1 | 1 -> 2 | _ -> 3)": "unreachable-arm",
            'show(match "a" with | "a" -> 1 | "a" -> 2 | _ -> 3)': "unreachable-arm",
            "show(match E::B with | E::A { value = _ } -> 1 | E::B -> 2 | E::A { value = 3 } -> 3)": "unreachable-arm",
            "show(match P { x = true, y = true } with | P { x = true } -> 1 | P { x = false } -> 2 | P { y = true } -> 3)": "unreachable-arm",
            'show(match "a" with | "a" -> 1)': "non-exhaustive-match",
            # A case is built from exactly its fields, and tested by their names.
            "let e = E::A in ()": "field-mismatch",
            "let e = E::A { other = 1 } in ()": "field-mismatch",
            "let e = E::A { value = 1, value = 2 } in ()": "duplicate-name",
            "show(match E::B with | E::A { other } -> 1 | _ -> 2)": "missing-field",
            "show(match E::B with | E::A { value, value } -> 1 | _ -> 2)": "duplicate-name",
            # A pattern names its type as an expression does: through the scope.
            "show(match E::B with | F::B -> 1 | _ -> 2)": "missing-symbol",
            "show(match E::B with | One::Only { value = _ } -> 1 | _ -> 2)": "pattern-mismatch",
            "show(match P { x = true, y = true } with | E { x } -> 1)": "pattern-mismatch",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body, declarations))
            self.assertEqual(raised.exception.id, id_)

    def test_a_trait_names_its_method(self) -> None:
        declarations = textwrap.dedent("""\
            trait A =
              def name(self) -> Text
              def twice<T>(self, value: T) -> T = value
            trait B =
              def name(self) -> Text
            struct S
            impl S: A =
              def name(self) -> Text = "a"
            impl S: B =
              def name(self) -> Text = "b"
            struct G
              def both<T: A + B>(value: T) -> Text = A::name(value).concat(B::name(value))
            """)
        body = 'show(fmt("{}{}{}", A::name(S {}), B::name(S {}), G::both(S {}))); show(A::twice<Int32>(S {}, 7)); show(A::twice(S {}, 8))'
        failures = {
            "show(S {}.name())": "ambiguous-method",
            "show(A::name())": "receiver-mismatch",
            "show(A::name(1))": "unsatisfied-bound",
            "show(A::missing(S {}))": "missing-method",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body, declarations))
            self.assertEqual(raised.exception.id, id_)

    def test_methods_are_checked_where_they_are_declared(self) -> None:
        # Nothing here is called by `main`, which only prints.
        failures = {
            'struct Dead\n  def broken() -> Int32 = "text"': "type-mismatch",
            "struct Dead\n  def show<T>(x: T) -> Text = x.name()": "missing-method",
            "struct Dead\n  def one<T>() -> T = 1": "type-mismatch",
            "trait Tr =\n  def f(self) -> Int32 = self.missing()": "missing-method",
            "trait Shape =\n  def area(self) -> Int32\nstruct Sq\nimpl Sq: Shape =\n  def area(self, extra: Bool) -> Int32 = 1": "signature-mismatch",
            "trait Shape =\n  def area(self) -> Int32\nstruct Sq\nimpl Sq: Shape =\n  def area(self) -> Int64 = 1": "signature-mismatch",
            # A method's type parameter needs the bounds the trait gives it.
            "trait Tr =\n  def f<T>(self, x: T) -> T\nstruct S\nimpl S: Tr =\n  def f<T: Eq>(self, x: T) -> T = x": "signature-mismatch",
            'trait Show =\n  def show(self) -> Text\nimpl Int32: Show =\n  def show(self) -> Text = "int"\nfor<T>\nimpl T: Show =\n  def show(self) -> Text = "any"': "overlapping-impls",
            "struct P\n  def f() -> Int32 = 1\n  def f() -> Int32 = 2": "duplicate-name",
            "trait Tr =\n  def f(self) -> Int32\nstruct B<T> { x: T }\nfor<T>\nimpl B<T>: Tr =\n  def f(self) -> Int32 = 1\nimpl B<Int32>: Tr =\n  def f(self) -> Int32 = 2": "overlapping-impls",
            "struct NoEq\nderive(PartialEq)\nstruct F { f: NoEq }": "unsatisfied-bound",
            "trait SubTrait: PartialEq\nstruct B<T> { x: T }\nfor<T>\nimpl B<T>: SubTrait": "unsatisfied-bound",
        }
        for declarations, id_ in failures.items():
            with self.subTest(declarations=declarations):
                with self.assertRaises(UserError) as raised:
                    compile_text(main_program('Print::print("x")', declarations))
                self.assertEqual(raised.exception.id, id_)
        # One check of a generic body holds for every type: bounds give their
        # traits' methods and their supertraits', and a trait's own method
        # sees what `Self` must implement.
        declarations = textwrap.dedent("""\
            trait Named =
              def name(self) -> Text
            trait Loud: Named =
              def shout(self) -> Text = fmt("{}!", self.name())
            trait Pick =
              def pick<U>(self, value: U) -> U
            struct S { n: Int32 }
            impl S: Named =
              def name(self) -> Text = "s"
            impl S: Loud
            impl S: Pick =
              def pick<V>(self, value: V) -> V = value
            struct G
              def twice<T: Loud>(x: T) -> Text = fmt("{}{}", x.shout(), x.name())
            """)

    def test_noa(self) -> None:
        # `noa` functions can call `noa` methods and inspect text without allocating.
        declarations = textwrap.dedent("""\
            trait Metric =
              def weight(self) noa -> Int32
            trait Open =
              def score(self) -> Int32
            struct Pt { x: Int32, y: Int32 }
              def add(self, n: Int32) noa -> Int32 = self.x + self.y + n
              def scan(t: Text) noa -> Int32 =
                let same = if t == "hi" then 1 else 0 in
                Int32(t.len()) + Int32(t.byte(0)) + same
            impl Pt: Metric =
              def weight(self) noa -> Int32 = self.x + self.y
            impl Pt: Open =
              # A `noa` impl satisfies a non-`noa` trait method.
              def score(self) noa -> Int32 = self.x * self.y
            struct Alloc
              def format_num(n: Int32) -> Text = fmt("{}", n)
            """)
        # 8 + (2 + 104 + 1) + 7 + 12 = 134
        # `noa` rejects allocating calls, `fmt`, and non-`noa` impls of `noa` trait methods.
        failures = {
            "struct Bad def f() noa -> Text = Alloc::format_num(1)": "noa-violation",
            'struct Bad def f() noa -> Text = fmt("x={}", 1)': "noa-violation",
            "struct Bad def f(self) -> Int32 = 1 impl Bad: Metric = def weight(self) -> Int32 = 1": "signature-mismatch",
        }
        for bad, id_ in failures.items():
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                compile_text(main_program("()", declarations + "\n" + bad))
            self.assertEqual(raised.exception.id, id_)

    def test_operator_overloading(self) -> None:
        declarations = textwrap.dedent("""\
            derive(PartialEq, Eq)
            struct Vec2 { x: Int32, y: Int32 }
            impl Vec2: Display =
              def display(self) -> Text = fmt("({}, {})", self.x, self.y)
            impl Vec2: Add =
              def add(self, other: Vec2) noa -> Vec2 =
                Vec2 { x = self.x + other.x, y = self.y + other.y }
            impl Vec2: Sub =
              def sub(self, other: Vec2) noa -> Vec2 =
                Vec2 { x = self.x - other.x, y = self.y - other.y }
            impl Vec2: Mul =
              def mul(self, other: Vec2) noa -> Vec2 =
                Vec2 { x = self.x * other.x, y = self.y * other.y }
            impl Vec2: Div =
              def div(self, other: Vec2) noa -> Vec2 =
                Vec2 { x = self.x / other.x, y = self.y / other.y }
            impl Vec2: Rem =
              def rem(self, other: Vec2) noa -> Vec2 =
                Vec2 { x = self.x % other.x, y = self.y % other.y }
            impl Vec2: Neg =
              def neg(self) noa -> Vec2 =
                Vec2 { x = -self.x, y = -self.y }
            derive(PartialEq, Eq)
            struct Bits { raw: UInt32 }
            impl Bits: BitAnd =
              def bit_and(self, other: Bits) noa -> Bits = Bits { raw = self.raw & other.raw }
            impl Bits: BitOr =
              def bit_or(self, other: Bits) noa -> Bits = Bits { raw = self.raw | other.raw }
            impl Bits: BitXor =
              def bit_xor(self, other: Bits) noa -> Bits = Bits { raw = self.raw ^ other.raw }
            impl Bits: BitNot =
              def bit_not(self) noa -> Bits = Bits { raw = ~self.raw }
            impl Bits: Shl =
              def shl(self, other: Bits) noa -> Bits = Bits { raw = self.raw << other.raw }
            impl Bits: Shr =
              def shr(self, other: Bits) noa -> Bits = Bits { raw = self.raw >> other.raw }
            struct Flag { on: Bool }
            impl Flag: Not =
              def not(self) noa -> Flag = Flag { on = !self.on }
            derive(PartialEq, Eq)
            struct Score { value: Int32 }
            impl Score: PartialOrd =
              def lt(self, other: Score) noa -> Bool = self.value < other.value
            impl Score: Ord
            struct Ops
              def add_twice<T: Add>(a: T, b: T) -> T = a + b + b
              def clamp<T: PartialOrd>(x: T, lo: T, hi: T) -> T =
                if x < lo then lo else if x > hi then hi else x
              def sum_noa(a: Vec2, b: Vec2) noa -> Vec2 = a + -b
            """)
        # Missing operator trait reports `unsatisfied-bound`, and mismatched RHS reports `type-mismatch`.
        failures = {
            "let f = Flag { on = true } in let _ = f + f in ()": "unsatisfied-bound",
            "let f = Flag { on = true } in let _ = -f in ()": "unsatisfied-bound",
            "let a = Vec2 { x = 1, y = 2 } in let _ = a + 1 in ()": "type-mismatch",
            "let a = Vec2 { x = 1, y = 2 } in let _ = a < a in ()": "unsatisfied-bound",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body, declarations))
            self.assertEqual(raised.exception.id, id_)

    def test_mir_verifier(self) -> None:
        span_layout = mir.Layout(24, 8, None, rc=mir.RcSpan(0, 0))
        bool_layout = mir.Layout(1, 1, "i32", prim="Bool")
        owned_slot = mir.LocalDecl(0, "s", "slot", span_layout)
        flag = mir.LocalDecl(1, "cond", "scalar", bool_layout)
        make_zero = (mir.ConstBytes(0, b""),)
        cases: tuple[tuple[str, mir.Function, str], ...] = (
            (
                "leak-on-return",
                mir.Function(
                    "leak",
                    (owned_slot, flag),
                    (),
                    None,
                    None,
                    (*make_zero, mir.Return(None)),
                ),
                "leaked owned locals on return",
            ),
            (
                "double-drop",
                mir.Function(
                    "double_drop",
                    (owned_slot, flag),
                    (),
                    None,
                    None,
                    (
                        *make_zero,
                        mir.Drop(0),
                        mir.Drop(0),
                        mir.Return(None),
                    ),
                ),
                "use/drop of unowned local",
            ),
            (
                "overwrite-owned",
                mir.Function(
                    "overwrite",
                    (owned_slot, flag),
                    (),
                    None,
                    None,
                    (
                        *make_zero,
                        *make_zero,
                        mir.Drop(0),
                        mir.Return(None),
                    ),
                ),
                "overwriting owned local",
            ),
            (
                "branch-mismatch",
                mir.Function(
                    "branch_mismatch",
                    (owned_slot, flag),
                    (1,),
                    None,
                    None,
                    (
                        mir.If(1, make_zero, ()),
                        mir.Return(None),
                    ),
                ),
                "branch ownership mismatch",
            ),
            (
                "leak-before-tailcall",
                mir.Function(
                    "leak_tail",
                    (owned_slot, flag),
                    (),
                    None,
                    None,
                    (*make_zero, mir.TailCall("leak_tail", ())),
                ),
                "leaked owned locals before TailCall",
            ),
        )
        for label, fn, expected in cases:
            with self.subTest(case=label), self.assertRaises(InternalError) as raised:
                perceus.verify(mir.Program((fn,), ()))
            self.assertIn(expected, str(raised.exception))

        # Passing the same owned local to both an owned and a borrowed param must fail
        # regardless of parameter order (`(owned, borrowed)` or `(borrowed, owned)`).
        p0 = mir.LocalDecl(0, "a", "slot", span_layout)
        p1 = mir.LocalDecl(1, "b", "slot", span_layout)
        for label, borrowed_p, call_stmt in (
            (
                "alias-owned-borrowed-call",
                (1,),
                mir.Call(None, "callee", (0, 0), live_rc=()),
            ),
            (
                "alias-borrowed-owned-call",
                (0,),
                mir.Call(None, "callee", (0, 0), live_rc=()),
            ),
            (
                "alias-borrowed-owned-tailcall",
                (0,),
                mir.TailCall("callee", (0, 0)),
            ),
        ):
            callee = mir.Function(
                "callee",
                (p0, p1),
                (0, 1),
                None,
                None,
                (mir.Drop(0 if borrowed_p == (1,) else 1), mir.Return(None)),
                borrowed_params=borrowed_p,
            )
            caller = mir.Function(
                "caller",
                (owned_slot,),
                (),
                None,
                None,
                (*make_zero, call_stmt, mir.Return(None)),
            )
            with self.subTest(case=label), self.assertRaises(InternalError) as raised:
                perceus.verify(mir.Program((callee, caller), ()))
            self.assertIn("use/drop of unowned local", str(raised.exception))

    def test_ufcs_inherent_impls_and_turbofish(self) -> None:
        # Duplicate inherent method across inline def and standalone impl is rejected.
        with self.assertRaises(UserError) as raised:
            compile_text(
                "struct S def f() = () impl S = def f() = () struct Main def main() = ()"
            )
        self.assertEqual(raised.exception.id, "duplicate-name")

    def test_static_calls_infer_type_arguments(self) -> None:
        # `Box::make(41)`: a generic type named without its arguments has them
        # inferred, as `Arc::new(v)` does.
        declarations = textwrap.dedent("""\
            struct Box<T> { value: T }
              def make(value: T) -> Box<T> = Box { value = value }
              def get(self) -> T = self.value

            enum Tree<T>
              | Leaf
              | Node { value: T }

              def leaf() -> Tree<T> = Tree::Leaf
              def node(value: T) -> Tree<T> = Tree::Node { value = value }
              def value_or(self, other: T) -> T =
                match self with
                  | Tree::Leaf -> other
                  | Tree::Node { value } -> value

            struct Shown<T: Display> { value: T }
              def make(value: T) -> Shown<T> = Shown { value = value }

            struct Pair<A, B> { a: A, b: B }
              def swap(self) -> Pair<B, A> = Pair { a = self.b, b = self.a }

            impl Pair<Int32, Int32> =
              def zero() -> Pair<Int32, Int32> = Pair { a = 0, b = 0 }

            impl Pair<Bool, Bool> =
              def zero() -> Pair<Bool, Bool> = Pair { a = false, b = false }

            struct Plain
            """)
        failures = {
            "let _ = Tree::leaf() in ()": "cannot-infer",
            "let _ = Shown::make(Plain {}) in ()": "unsatisfied-bound",
            "let _ = Box::nope(1) in ()": "missing-method",
            "let _ = Box::get(1) in ()": "type-mismatch",
            "let _ = Box::get() in ()": "receiver-mismatch",
            "let _ = Pair::zero() in ()": "ambiguous-method",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body, declarations))
            self.assertEqual(raised.exception.id, id_)

    def test_parameterized_trait_diagnostics_and_orphan_rule(self) -> None:
        cases = (
            (
                "trait C<T> = def get(self) -> T\n"
                "impl Int32: C<Int32> = def get(self) -> Int32 = 1\n"
                "impl Int32: C<Bool> = def get(self) -> Bool = true\n"
                "struct Main def main() = let x = (1).get() in ()",
                "ambiguous-method",
            ),
            (
                "trait C<T> = def get(self) -> T\n"
                "for<T> impl Int32: C<T> = def get(self) -> T = Panic::trap()\n"
                "impl Int32: C<Int32> = def get(self) -> Int32 = 1\n"
                "struct Main def main() = ()",
                "overlapping-impls",
            ),
            (
                "trait T<A = Int32, B> struct Main def main() = ()",
                "default-type-parameter",
            ),
            (
                "struct S<T = Int32> { x: T } struct Main def main() = ()",
                "default-type-parameter",
            ),
            (
                "struct Main def f<T = Int32>(x: T) = () def main() = ()",
                "default-type-parameter",
            ),
            (
                "struct Box<T> { x: T } for<T = Int32> impl Box<T> = def f(self) = () struct Main def main() = ()",
                "default-type-parameter",
            ),
            (
                "trait A<T>: B<T> trait B<T>: A<T> struct Main def main() = ()",
                "bound-cycle",
            ),
            (
                "trait A<T> trait B<T>: A<Option<T>> struct S impl S: B<Int32> struct Main def main() = ()",
                "unsatisfied-bound",
            ),
            (
                "trait C<T> = def get(self) -> T\n"
                "impl Int32: C<Int32, Int32> = def get(self) -> Int32 = 1\n"
                "struct Main def main() = ()",
                "type-argument-count",
            ),
            (
                "trait C<T> = def get(self) -> T\n"
                "impl Int32: C<Int32> = def get(self) -> Bool = true\n"
                "struct Main def main() = ()",
                "signature-mismatch",
            ),
            # Explicit `Combine<Float32>::combine` fills `Out = Self` consistently with `T: Combine<Float32>`.
            (
                "trait Combine<Rhs = Self, Out = Self> = def combine(self, r: Rhs) -> Out\n"
                "struct M impl M: Combine<Float32, Float64> = def combine(self, r: Float32) -> Float64 = 1.0\n"
                "struct Main def main() = let _ = Combine<Float32>::combine(M {}, 2.0) in ()",
                "unsatisfied-bound",
            ),
        )
        for text, expected_id in cases:
            with self.subTest(expected_id=expected_id, text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(text)
                self.assertEqual(raised.exception.id, expected_id)

        # Depth-limit error reports depth limit rather than printing a huge nested type cycle.
        with self.assertRaises(UserError) as depth_err:
            compile_text(
                "trait R<T> struct W<T> { x: T } for<A, B: R<W<B>>> impl A: R<B> "
                "struct Main def f<X: R<Int32>>(x: X) = () def main() = Main::f(1)"
            )
        self.assertEqual(depth_err.exception.id, "bound-cycle")
        self.assertIn("depth limit", depth_err.exception.message)

        # Orphan rule (RFC 1023): foreign trait with concrete foreign Self + local arg is allowed,
        # while any type parameter before the local arg is rejected.
        foreign_trait = (
            "export { Foreign } trait Foreign<T> = def tag(self, x: T) -> Int32"
        )
        ok_files = {
            "src/ext.volute": foreign_trait,
            "app/main.volute": """
                import { ext { Foreign } }
                struct Local { n: Int32 }
                impl Int32: Foreign<Local> =
                  def tag(self, x: Local) -> Int32 = self + x.n
                struct Main
                  def main() = let _ = (1).tag(Local { n = 2 }) in ()
            """,
        }
        load_program(ok_files)

        bad_orphan_mains = (
            """
                import { ext { Foreign } }
                struct Local
                for<T>
                impl T: Foreign<Local> =
                  def tag(self, x: Local) -> Int32 = 0
                struct Main
                  def main() = ()
            """,
            """
                import { ext { Foreign } }
                struct Local
                for<T>
                impl Option<T>: Foreign<Local> =
                  def tag(self, x: Local) -> Int32 = 0
                struct Main
                  def main() = ()
            """,
        )
        for bad_main in bad_orphan_mains:
            with self.subTest(bad_main=bad_main):
                with self.assertRaises(UserError) as raised:
                    load_program(
                        {"src/ext.volute": foreign_trait, "app/main.volute": bad_main}
                    )
                self.assertEqual(raised.exception.id, "orphan-impl")

    def test_prefix_cfg_selection_and_validation(self) -> None:
        host_os = vocab.host_os()
        host_arch = vocab.host_arch()
        other_os = "macos" if host_os != "macos" else "linux"
        other_arch = "aarch64" if host_arch != "aarch64" else "x86_64"
        declarations = textwrap.dedent(f"""\
            cfg(os = {host_os})
            derive(PartialEq)
            struct HostTag {{ code: Int32 }}

            cfg(os = {host_os}, arch = {host_arch})
            impl HostTag =
              def bits() -> Int32 = 64

            cfg(os = {host_os}, arch = {other_arch})
            impl HostTag =
              def bits() -> Int32 = 32

            cfg(os = {other_os})
            struct HostTag {{ missing: NoSuchType }}
              def absent() -> Text = include_str("does_not_exist.wgsl")

            struct Clock

            cfg(os = {host_os}, arch = {host_arch})
            impl Clock =
              def kind() -> Text = "active64"

            cfg(os = {host_os}, arch = {other_arch})
            impl Clock =
              def kind() -> Text = "other_arch"

            cfg(os = {other_os})
            impl Clock =
              extern def kind() -> Text from "other_os_kind"
            """)
        prog = compile_text(
            main_program(
                "let t = HostTag { code = 7 } in let _ = t == t in let _ = HostTag::bits() in let _ = Clock::kind() in ()",
                declarations,
            )
        )
        src = llvm.emit(prog).ir
        self.assertNotIn("other_os_kind", src)

        # Cross-target triple selects the matching OS extern link name.
        cross_src = main_program(
            "let _ = Clock::kind() in ()",
            textwrap.dedent("""\
                struct Clock
                cfg(os = linux)
                impl Clock =
                  extern def kind() -> Text from "linux_kind"
                cfg(os = macos)
                impl Clock =
                  extern def kind() -> Text from "macos_kind"
                cfg(os = windows)
                impl Clock =
                  extern def kind() -> Text from "windows_kind"
            """),
        )
        parsed = parser.Parser().program_from_file("main", parse(cross_src))
        mac_ir = llvm.emit(
            perceus.apply(
                mir.lower(
                    tir.elaborate(
                        parsed, "Main", vocab.build_config("aarch64-apple-darwin")
                    )
                )
            )
        ).ir
        self.assertIn('target triple = "aarch64-apple-darwin"', mac_ir)
        self.assertIn("macos_kind", mac_ir)
        self.assertNotIn("linux_kind", mac_ir)
        win_ir = llvm.emit(
            perceus.apply(
                mir.lower(
                    tir.elaborate(
                        parsed, "Main", vocab.build_config("x86_64-w64-windows-gnu")
                    )
                )
            )
        ).ir
        self.assertIn('target triple = "x86_64-w64-windows-gnu"', win_ir)
        self.assertIn("windows_kind", win_ir)
        self.assertNotIn("macos_kind", win_ir)

        # Inactive cfg-gated imports can name modules absent from disk or with OS-only errors.
        load_program(
            {
                "app/main.volute": f"""
                    import {{
                      cfg(os = {other_os})
                      platform.only {{ Handle }}
                    }}
                    struct Main
                      def main() = ()
                """
            }
        )
        load_program(
            {
                "src/platform/only.volute": """
                    export { Handle }
                    struct Handle { bad: DoesNotExist }
                """,
                "app/main.volute": f"""
                    import {{
                      cfg(os = {other_os})
                      platform.only {{ Handle }}
                    }}
                    struct Main
                      def main() = ()
                """,
            }
        )

        # Invalid cfg predicates are rejected on declarations and imports.
        invalid_cases = (
            "cfg(host = native) struct S struct Main def main() = ()",
            "cfg(os = browser) struct S struct Main def main() = ()",
            "cfg(arch = wasm32) struct S struct Main def main() = ()",
            "cfg(os = linux) cfg(arch = bad) impl Int32 = def f(self) = () struct Main def main() = ()",
            "import { cfg(os = bad) foo { Bar } } struct Main def main() = ()",
        )
        for bad in invalid_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, "invalid-cfg")

        for bad_triple in (
            "x86_64-linux-foo-bar",
            "x86_64--linux",
            "x86_64-linux-windows",
            "wasm32-unknown-unknown",
            "x86_64-apple-darwin",
        ):
            with self.subTest(bad_triple=bad_triple), self.assertRaises(ValueError):
                vocab.build_config(bad_triple)

    def test_comptime_values_and_value_parameters(self) -> None:
        # 1. Checked integer overflow in comptime arithmetic and conversions.
        overflow_cases = (
            "struct Small<n: UInt8> struct Main def main() = let s: Small<255 + 1> = Small {} in ()",
            "struct Small<n: USize> struct Main def main() = let s: Small<0 - 1> = Small {} in ()",
            "struct Small<n: Int8> struct Main def main() = let s: Small<-(0 - 128)> = Small {} in ()",
            "struct Small<n: Int8> struct Main def main() = let s: Small<((0 - 128) / (0 - 1))> = Small {} in ()",
            "struct Small<n: UInt8> struct Main def main() = let s: Small<UInt8(256)> = Small {} in ()",
            "struct Small<n: UInt8> struct Main def main() = let s: Small<(1 << 8)> = Small {} in ()",
        )
        for bad in overflow_cases:
            with self.subTest(overflow=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, "literal-out-of-range")

        # 2. Rejected non-comptime constructs (open param arithmetic, aggregates, floats,
        #    non-noa calls, intrinsics, division by zero, bad value param type).
        not_comptime_cases = (
            "struct S<n: USize> { a: [n + 1]Int32 } struct Main def main() = ()",
            "struct Box { x: USize } struct K def f() noa -> USize = let b = Box { x = 4 } in b.x struct Main def main() = let a: [K::f()]Int32 = [1, 2, 3, 4] in ()",
            "struct K def f() -> USize = 3 struct Main def main() = let a: [K::f()]Int32 = [1, 2, 3] in ()",
            "struct K def f() noa -> USize = Panic::trap() struct Main def main() = let a: [K::f()]UInt8 = [] in ()",
            "struct Main def main() = let a: [4 / 0]Int32 = [] in ()",
            "struct Bad<x: Float32> struct Main def main() = ()",
            "struct K def f() noa -> USize = let x: Float64 = 1.0 + 2.0 in 2 struct Main def main() = let a: [K::f()]Int32 = [1, 2] in ()",
        )
        for bad in not_comptime_cases:
            with self.subTest(not_comptime=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, "not-comptime")

        # 3. Comptime cycles are detected cleanly.
        cycle_cases = (
            "struct K def f(x: USize) noa -> USize = K::f(x) struct Main def main() = let a: [K::f(1)]Int32 = [] in ()",
            "struct A<n: Int32> struct B<n: Int32> impl A<B<1>::g()> = def f() noa -> Int32 = 1 impl B<A<1>::f()> = def g() noa -> Int32 = 1 struct Main def main() = ()",
            "struct A { xs: [A::n()]Int32 } impl A = def n() noa -> USize = let a = A { xs = [] } in 0 struct Main def main() = ()",
        )
        for bad in cycle_cases:
            with self.subTest(cycle=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, "comptime-cycle")

        # 4. Type vs value argument mismatches and unconstrained value parameters.
        kind_cases = (
            (
                "type-mismatch",
                "struct Buf<T, n: USize> { data: [n]T } struct Main def main() = let b: Buf<Int32, Int32> = Buf { data = [] } in ()",
            ),
            (
                "type-mismatch",
                "struct Buf<T, n: USize> { data: [n]T } struct Main def main() = let b: Buf<3, 4> = Buf { data = [] } in ()",
            ),
            (
                "type-mismatch",
                "struct S<n: Int32> { a: [n]Int32 } struct Main def main() = ()",
            ),
            (
                "unconstrained-type-parameter",
                "struct S for<n: USize> impl S = def f(self) = () struct Main def main() = ()",
            ),
            (
                "default-type-parameter",
                "trait Bad<T = Int32, n: USize> struct Main def main() = ()",
            ),
        )
        for err_id, bad in kind_cases:
            with self.subTest(kind=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, err_id)

    def test_index_trait(self) -> None:
        declarations = textwrap.dedent("""\
            struct PairMap { k0: Text, v0: Int32, has0: Bool }
              def empty() -> PairMap = PairMap { k0 = "", v0 = 0, has0 = false }
              def set(self, key: Text, value: Int32) -> PairMap =
                PairMap { k0 = key, v0 = value, has0 = true }

            impl PairMap: Index<Text, Option<Int32>> =
              def index(self, key: Text) -> Option<Int32> =
                if self.has0 and self.k0 == key then Option::Some { value = self.v0 } else Option::None

            struct Util
              def read<C: Index<Text, Option<Int32>>>(m: C, key: Text) -> Int32 =
                match m[key] with
                  | Option::Some { value } -> value
                  | Option::None -> -1
            """)

        with self.assertRaises(UserError) as raised:
            compile_text(main_program('let x = "a"[0] in ()', declarations))
        self.assertEqual(raised.exception.id, "unsatisfied-bound")

    def test_builtin_generics_arc_span_ptr_and_noa(self) -> None:
        prog = elaborate_text(
            textwrap.dedent("""\
                struct Ffi
                  extern def pass_ptr(p: Ptr<Float32>) noa -> Ptr<Float32> from "ffi_pass_ptr"

                struct Main
                  def inspect(a: Arc<Int64>, s: Span<Float32>) noa -> Ptr<Float32> =
                    let _: Int64 = a.get() in
                    let _: Int64 = Arc::get(a) in
                    let _: USize = s.len() in
                    let _: USize = Span::len(s) in
                    let sub = s.subspan(0, 1) in
                    let _: Float32 = sub[0] in
                    Ffi::pass_ptr(sub.raw())

                  def main() =
                    let a1 = Arc::new(42) in
                    let a2 = Arc::new<Int64>(42) in
                    let a3 = Arc<Int64>::new(42) in
                    let a4: Arc<Int64> = Arc::new(42) in
                    let _: Bool = a2 == a3 and a3 == a4 in
                    let _: Bool = Arc::eq(a2, a3) in
                    let _: Text = Arc::display(a1) in
                    let _: Text = fmt("{}", a1) in
                    let s1 = Span::alloc(4, 1.0) in
                    let s2 = Span::alloc<Float32>(4, 1.0) in
                    let s3 = Span<Float32>::alloc(4, 1.0) in
                    let s4: Span<Float32> = Span::alloc(4, 1.0) in
                    let s5 = s2.set(0, 2.0) in
                    let _: Bool = s3 == s4 and s4 == s5 in
                    let _: Bool = Span::eq(s3, s4) in
                    let arr: [2]Float32 = [1.0, 2.0] in
                    let s6: Span<Float32> = arr.span() in
                    let _: Ptr<Float32> = Main::inspect(a2, s6) in
                    let _ = s1 in
                    ()
                """)
        )
        # Verify `arr.span()` elaborated to `tir.ArrayToSpan` with `Span<Float32>`.
        body = prog.entry.body
        assert not isinstance(
            body,
            type(None)
            | tir.ExternLink
            | tir.IntrinsicLink
            | tir.PrimUnary
            | tir.PrimBinary
            | tir.PrimConst,
        )
        found_array_to_span = False
        cur: tir.Expr = body
        while isinstance(cur, tir.Var | tir.Seq):
            init = cur.init if isinstance(cur, tir.Var) else cur.first
            if isinstance(init, tir.ArrayToSpan):
                found_array_to_span = True
                self.assertEqual(tir.describe(init.type), "Span<Float32>")
            cur = cur.rest
        self.assertTrue(found_array_to_span)
        self.assertEqual(tir.describe(tir.BuiltinType("Arc", tir.INT32)), "Arc<Int32>")
        self.assertEqual(
            tir.describe(tir.BuiltinType("Span", tir.UINT8)), "Span<UInt8>"
        )
        self.assertEqual(
            tir.describe(tir.BuiltinType("Ptr", tir.FLOAT32)), "Ptr<Float32>"
        )

        # `noa` rejects allocating built-in generic operations.
        noa_failures = (
            "struct Main def f() noa -> Arc<Int32> = Arc::new(1) def main() = ()",
            "struct Main def f() noa -> Span<Int32> = [1, 2].span() def main() = ()",
            "struct Main def f() noa -> Span<Int32> = Span::alloc(2, 0) def main() = ()",
            "struct Main def f(s: Span<Int32>) noa -> Span<Int32> = s.set(0, 1) def main() = ()",
        )
        for bad in noa_failures:
            with self.subTest(noa=bad), self.assertRaises(UserError) as raised:
                elaborate_text(bad)
            self.assertEqual(raised.exception.id, "noa-violation")

        # Built-in generic arity, kind, opacity, UFCS, orphan, and reserved-name checks.
        other_failures = (
            ("struct S { a: Arc } struct Main def main() = ()", "type-argument-count"),
            (
                "struct S { a: Arc<Int32, Bool> } struct Main def main() = ()",
                "type-argument-count",
            ),
            ("struct S { s: Span<3> } struct Main def main() = ()", "type-mismatch"),
            ("struct S { p: Ptr } struct Main def main() = ()", "type-argument-count"),
            ("struct Arc { x: Int32 } struct Main def main() = ()", "duplicate-name"),
            ("struct Span { x: Int32 } struct Main def main() = ()", "duplicate-name"),
            ("struct Ptr { x: Int32 } struct Main def main() = ()", "duplicate-name"),
            (
                "struct Main def f<Arc>(x: Arc) = () def main() = ()",
                "duplicate-name",
            ),
            (
                "struct Main def f(p: Ptr<Int32>) = let _ = p.x in () def main() = ()",
                "missing-field",
            ),
            (
                "struct Main def main() = let _ = Arc::bogus(1) in ()",
                "missing-method",
            ),
            (
                "struct Main def main() = let _ = Arc::get(123) in ()",
                "type-mismatch",
            ),
            (
                "struct Main def main() = let _ = Arc::get() in ()",
                "receiver-mismatch",
            ),
            (
                "struct Main def main() = let _ = Arc::eq() in ()",
                "receiver-mismatch",
            ),
            (
                "struct Main def main() = let _ = Arc::eq(123, 456) in ()",
                "type-mismatch",
            ),
            (
                "trait Tag = def tag(self) -> Int32 for<T> impl Ptr<T>: Tag = def tag(self) -> Int32 = 1 struct Main def main() = let _ = Ptr::tag() in ()",
                "receiver-mismatch",
            ),
            (
                "trait Tag = def tag(self) -> Int32 for<T> impl Ptr<T>: Tag = def tag(self) -> Int32 = 1 struct Main def main() = let _ = Ptr::tag(123) in ()",
                "type-mismatch",
            ),
            (
                "struct Main def f(a: Arc<Int32>) = match a with | Arc { x } -> () def main() = ()",
                "pattern-mismatch",
            ),
            (
                "struct Main def f(a: Arc<Int32>) = match a with | Arc::Some -> () def main() = ()",
                "pattern-mismatch",
            ),
            (
                "struct S impl S: Arc struct Main def main() = ()",
                "not-a-trait",
            ),
            (
                "struct Main def main() = let _ = Arc { x = 1 } in ()",
                "not-a-struct",
            ),
            (
                "struct Main def main() = let _ = Arc::Some in ()",
                "not-an-enum",
            ),
            (
                "impl Arc<Int32> = def f(self) = () struct Main def main() = ()",
                "orphan-impl",
            ),
            (
                "impl Span<Int32> = def f(self) = () struct Main def main() = ()",
                "orphan-impl",
            ),
            (
                "impl Ptr<Int32> = def f(self) = () struct Main def main() = ()",
                "orphan-impl",
            ),
            (
                "struct Local impl Arc<Local>: Index<Int32, Int32> = def index(self, key: Int32) -> Int32 = 0 struct Main def main() = ()",
                "orphan-impl",
            ),
            (
                "struct K def f() noa -> USize = [1, 2].span().len() struct Main def main() = let a: [K::f()]Int32 = [] in ()",
                "noa-violation",
            ),
            (
                "struct K def f() -> USize = Arc::new(USize(1)).get() struct Main def main() = let a: [K::f()]Int32 = [] in ()",
                "not-comptime",
            ),
        )
        for bad, err_id in other_failures:
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                elaborate_text(bad)
            self.assertEqual(raised.exception.id, err_id)

        # User trait impls on `Arc<T>` / `Ptr<T>` resolve via bare UFCS too,
        # and `Ptr<T>` inside structs / `Option<Ptr<T>>` lowers cleanly through MIR and C.
        ptr_prog = compile_text(
            textwrap.dedent("""\
                trait Tag =
                  def tag(self) noa -> Int32

                for<T>
                impl Ptr<T>: Tag =
                  def tag(self) noa -> Int32 = 7

                struct Wrap { p: Ptr<Float32>, opt: Option<Ptr<Float32>> }

                struct Ffi
                  extern def make_ptr() noa -> Ptr<Float32> from "ffi_make_ptr"
                  extern def take_ptr(p: Ptr<Float32>) noa from "ffi_take_ptr"

                struct Main
                  def main() =
                    let p = Ffi::make_ptr() in
                    let _ = Ptr::tag(p) in
                    let w = Wrap { p = p, opt = Option::Some { value = p } } in
                    Ffi::take_ptr(w.p);
                    match w.opt with
                      | Option::Some { value } -> Ffi::take_ptr(value)
                      | Option::None -> ()
                """)
        )
        ptr_ir = llvm.emit(ptr_prog).ir
        self.assertIn('declare ptr @"ffi_make_ptr"()', ptr_ir)
        self.assertIn('declare void @"ffi_take_ptr"(ptr', ptr_ir)
        self.assertIn("store ptr", ptr_ir)
        self.assertIn("load ptr", ptr_ir)

    def test_natural_c_alignment_layouts(self) -> None:
        prog = elaborate_text(
            textwrap.dedent("""\
                struct Empty
                struct Padded { a: UInt8, b: Int64 }
                struct Trailing { a: Int64, b: UInt8 }
                struct Mixed { a: UInt8, b: Int16, c: UInt8 }
                struct Inner { x: Int32, y: UInt8 }
                struct Nested { a: UInt8, inner: Inner }
                enum Single
                  | Only { a: UInt8, b: Int64 }
                enum Dir
                  | North
                  | South
                enum Tagged
                  | Small { a: UInt8 }
                  | Big { b: Int64 }
                enum MixedEnum
                  | Wide { a: UInt8, b: Int64 }
                  | Narrow { c: Int32 }
                enum List<T>
                  | Nil
                  | Cons { head: T, tail: Arc<List<T>> }

                struct Main
                  def probe(
                    e: Empty,
                    p: Padded,
                    t: Trailing,
                    m: Mixed,
                    i: Inner,
                    n: Nested,
                    sg: Single,
                    dr: Dir,
                    tg: Tagged,
                    me: MixedEnum,
                    arr: [3]Trailing,
                    empty_arr: [0]Int64,
                    unit_arr: [3]Unit,
                    arc: Arc<Int64>,
                    sp: Span<Int64>,
                    ptr: Ptr<Int64>,
                    lst: List<Int32>,
                  ) = ()
                  def main() = ()
                """)
        )
        lowerer = mir.Lowerer(prog)
        main_impl = prog.entry.owner
        assert isinstance(main_impl, tir.ImplDecl)
        tys = dict(main_impl.methods["probe"].params)

        empty = lowerer.layout_of(tys["e"])
        self.assertEqual((empty.size, empty.align, empty.zero_size), (0, 1, True))

        padded = lowerer.layout_of(tys["p"])
        self.assertEqual(
            (padded.size, padded.align, padded.case_offsets), (16, 8, ((0, 8),))
        )

        trailing = lowerer.layout_of(tys["t"])
        self.assertEqual(
            (trailing.size, trailing.align, trailing.case_offsets), (16, 8, ((0, 8),))
        )

        mixed = lowerer.layout_of(tys["m"])
        self.assertEqual(
            (mixed.size, mixed.align, mixed.case_offsets), (6, 2, ((0, 2, 4),))
        )

        inner = lowerer.layout_of(tys["i"])
        self.assertEqual(
            (inner.size, inner.align, inner.case_offsets), (8, 4, ((0, 4),))
        )

        nested = lowerer.layout_of(tys["n"])
        self.assertEqual(
            (nested.size, nested.align, nested.case_offsets), (12, 4, ((0, 4),))
        )

        single = lowerer.layout_of(tys["sg"])
        self.assertEqual(
            (single.size, single.align, single.tag_size, single.case_offsets),
            (16, 8, 0, ((0, 8),)),
        )

        direction = lowerer.layout_of(tys["dr"])
        self.assertEqual(
            (direction.size, direction.align, direction.tag_size), (4, 4, 4)
        )

        tagged = lowerer.layout_of(tys["tg"])
        self.assertEqual(
            (tagged.size, tagged.align, tagged.tag_size, tagged.case_offsets),
            (16, 8, 4, ((4,), (8,))),
        )

        mixed_enum = lowerer.layout_of(tys["me"])
        self.assertEqual(
            (
                mixed_enum.size,
                mixed_enum.align,
                mixed_enum.tag_size,
                mixed_enum.case_offsets,
            ),
            (16, 8, 4, ((4, 8), (4,))),
        )

        arr = lowerer.layout_of(tys["arr"])
        self.assertEqual((arr.size, arr.align), (48, 8))

        empty_arr = lowerer.layout_of(tys["empty_arr"])
        self.assertEqual((empty_arr.size, empty_arr.align), (0, 1))

        unit_arr = lowerer.layout_of(tys["unit_arr"])
        self.assertEqual((unit_arr.size, unit_arr.align), (0, 1))

        arc = lowerer.layout_of(tys["arc"])
        self.assertEqual((arc.size, arc.align, arc.scalar), (8, 8, "ptr"))
        self.assertIsInstance(arc.rc, mir.RcArc)

        sp = lowerer.layout_of(tys["sp"])
        self.assertEqual((sp.size, sp.align, sp.scalar), (24, 8, None))
        self.assertIsInstance(sp.rc, mir.RcSpan)

        ptr = lowerer.layout_of(tys["ptr"])
        self.assertEqual((ptr.size, ptr.align, ptr.scalar, ptr.rc), (8, 8, "ptr", None))

        lst = lowerer.layout_of(tys["lst"])
        self.assertEqual(
            (lst.size, lst.align, lst.tag_size, lst.case_offsets),
            (16, 8, 4, ((), (4, 8))),
        )
        assert isinstance(lst.rc, mir.RcCases)
        self.assertEqual(len(lst.rc.cases), 1)
        self.assertEqual(lst.rc.cases[0][0], 1)
        self.assertIsInstance(lst.rc.cases[0][1], mir.RcArc)
        assert isinstance(lst.rc.cases[0][1], mir.RcArc)
        self.assertEqual(lst.rc.cases[0][1].offset, 8)

        with self.assertRaises(UserError) as raised:
            compile_text(
                "struct Cycle { next: Cycle } struct Main def f(c: Cycle) = () def main() = Main::f(Panic::trap())"
            )
        self.assertEqual(raised.exception.id, "infinite-size")
        self.assertIn("Arc<Cycle>", raised.exception.message)

    def test_llvm_tailcc_and_host_ref_ffi(self) -> None:
        # Internal functions use `tailcc`; exported `volute_main` and `extern def` use `ccc`.
        prog = compile_text(
            textwrap.dedent("""\
                struct Math
                  def add1(x: Int32) noa -> Int32 = x + 1
                struct Main
                  def main() -> Int32 = Math::add1(41)
                """)
        )
        unit = llvm.emit(prog)
        self.assertIn("define internal tailcc i32", unit.ir)
        self.assertIn('define i32 @"volute_main"()', unit.ir)
        self.assertNotIn('define tailcc i32 @"volute_main"', unit.ir)

        # A tail call, in a function or a drop helper, is `musttail`: LLVM makes
        # it a jump or refuses to compile it.
        tail_ir = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                    enum Chain
                      | End
                      | Link { rest: Arc<Chain> }

                    struct Count
                      def down(n: Int32, chain: Arc<Chain>) -> Int32 =
                        if n == 0 then
                          0
                        else
                          Count::down(n - 1, Arc::new(Chain::Link { rest = chain }))

                    struct Main
                      def main() -> Int32 = Count::down(3, Arc::new(Chain::End))
                    """)
            )
        ).ir
        self.assertIn("musttail call tailcc i32", tail_ir)
        self.assertIn("musttail call tailcc void", tail_ir)
        self.assertNotIn(" tail call ", tail_ir)

        # `struct extern` (`VoluteHostRef`) and `Option<ExternStruct>` round-trip via `_ffi.c`.
        ffi_prog = compile_text(
            textwrap.dedent("""\
                struct extern Handle
                  extern def open(id: Int32) -> Handle from "host_open"
                  extern def maybe_open(id: Int32) -> Option<Handle> from "host_maybe_open"
                  extern def read(self) noa -> Int32 from "host_read"
                  extern def probe(h: Option<Handle>) noa -> Int32 from "host_probe"

                struct Main
                  def main() -> Int32 =
                    let h = Handle::open(10) in
                    let a = Handle::maybe_open(20) in
                    let b = Handle::maybe_open(0) in
                    h.read() + Handle::probe(a) + Handle::probe(b)
                """)
        )
        ffi_unit = llvm.emit(ffi_prog)
        self.assertIn("VoluteHostRef *out", ffi_unit.ffi)
        self.assertIn("host_open(", ffi_unit.ffi)
        self.assertIn("host_maybe_open(", ffi_unit.ffi)
        # Duplicate/colliding/reserved extern link names are `extern-signature` errors at the extern,
        # while compatible `Handle` + `Option<Handle>` share one `_ffi.c` wrapper.
        dedup_unit = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                    struct extern Handle
                      extern def open(id: Int32) -> Handle from "same_open"
                      extern def try_open(id: Int32) -> Option<Handle> from "same_open"
                    struct Main
                      def main() =
                        let _ = Handle::open(1) in
                        let _ = Handle::try_open(2) in
                        ()
                    """)
            )
        )
        self.assertEqual(dedup_unit.ffi.count("void volute_ffi_"), 2)  # proto + def
        self.assertNotIn("volute_ffi_1", dedup_unit.ffi)

        bad_externs = (
            'struct A extern def f(x: Int32) from "dup" extern def g(x: Int64) from "dup" struct Main def main() = A::f(1); A::g(1)',
            'struct extern H extern def f() -> H from "dup" struct A extern def g() -> Int32 from "dup" struct Main def main() = let _ = H::f() in let _ = A::g() in ()',
            'struct extern H extern def f(x: Int32) -> H from "dup" extern def g(x: Int64) -> H from "dup" struct Main def main() = let _ = H::f(1) in let _ = H::g(1) in ()',
            'struct A extern def f() from "return" struct Main def main() = A::f()',
            'struct A extern def f() from "volute_main" struct Main def main() = A::f()',
            'struct A extern def f() from "volute_ffi_0" struct Main def main() = A::f()',
        )
        for bad in bad_externs:
            with self.subTest(bad_extern=bad), self.assertRaises(UserError) as raised:
                llvm.emit(compile_text(bad))
            self.assertEqual(raised.exception.id, "extern-signature")
            self.assertGreater(raised.exception.loc.span.beg.offset, 0)

        # Internal function whose sanitized name matches an extern link_name does not collide.
        collide_unit = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                    struct Ext
                      extern def call() from "volute_main_Foo_bar"
                    struct Foo
                      def bar() = Ext::call()
                    struct Main
                      def main() = Foo::bar()
                    """)
            )
        )
        self.assertIn('declare void @"volute_main_Foo_bar"()', collide_unit.ir)
        self.assertIn(
            'define internal tailcc void @"volute_main_Foo_bar_1"()', collide_unit.ir
        )

        # `returns_never` functions and calls terminate blocks with `unreachable` (no `ret void`).
        never_unit = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                    struct Die
                      extern def die() -> Never from "host_die"
                    struct S { x: Int32 }
                    struct Main
                      def wrap() -> Never = Die::die()
                      def pick(c: Bool) -> S = if c then Main::wrap() else S { x = 1 }
                      def main() -> S = Main::pick(false)
                    """)
            )
        )
        self.assertIn("unreachable", never_unit.ir)
        self.assertIn("volute_main_result", never_unit.header)

    def test_perceus_arc_span_cow_and_drop(self) -> None:
        # `Span::raw()` keeps its backing `Span<T>` alive across `Ptr<T>` uses
        # (both straight-line and merged across `if` branches, and when `s` is
        # simultaneously passed by value alongside `s.raw()`).
        raw_lifetime = textwrap.dedent("""\
            struct Sum
              def make(n: Int32) -> Span<Int32> =
                Span::alloc<Int32>(3, n).set(1, n + 10).set(2, n + 20)
              def both(p: Ptr<Int32>, s: Span<Int32>) -> Int32 =
                let _ = p in
                s[0] + s[1] + s[2]
              def use_ptr(p: Ptr<Text>) =
                let _ = p in
                Print::print("used\\n")
              def branch_raw(cond: Bool) =
                let s1 = [fmt("a{}", 1)].span() in
                let s2 = [fmt("b{}", 2)].span() in
                let p = if cond then s1.raw() else s2.raw() in
                Sum::use_ptr(p)
            """)
        raw_program = main_program(
            "let s = Sum::make(5) in show(Sum::both(s.raw(), s)); Sum::branch_raw(true)",
            raw_lifetime,
        )
        # Both spans are still owned when the pointer is used, and die after it.
        branch_raw = next(
            f for f in compile_text(raw_program).functions if "branch_raw" in f.name
        )
        use_at = next(
            i
            for i, stmt in enumerate(branch_raw.body)
            if isinstance(stmt, mir.Call) and "use_ptr" in stmt.callee
        )
        use = branch_raw.body[use_at]
        assert isinstance(use, mir.Call)
        self.assertEqual(len(use.live_rc), 2)
        self.assertEqual(
            [type(stmt) for stmt in branch_raw.body[use_at + 1 :]],
            [mir.Drop, mir.Drop, mir.Return],
        )

    def test_phase5_optimizations(self) -> None:
        # 1. Nullable-pointer optimization (`Option<Arc<T>>`, `Option<Cont<T>>`,
        #    and custom non-empty-first 2-case enum = 8-byte scalar `"ptr"`).
        nullable_decls = textwrap.dedent("""\
            enum Maybe
              | Just { value: Arc<Int64> }
              | Empty

            struct PairOpt { opt: Option<Arc<Int64>>, n: Int64 }
            struct PairMaybe { m: Maybe, n: Int64 }

            struct OptOps
              def touch(
                a: Option<Arc<Int64>>,
                b: PairOpt,
                c: PairMaybe,
                d: Option<Cont<Int32>>,
              ) -> Int64 =
                let x: Int64 = match a with | Option::None -> 0 | Option::Some { value } -> value.get() in
                let y: Int64 = match b.opt with | Option::None -> 0 | Option::Some { value } -> value.get() in
                let z: Int64 = match c.m with | Maybe::Empty -> 0 | Maybe::Just { value } -> value.get() in
                let _ = d in
                x + y + z + b.n + c.n
            """)
        nullable_prog = compile_text(
            main_program(
                "let a: Option<Arc<Int64>> = Option::Some { value = Arc::new(10) } in "
                "let b = PairOpt { opt = a, n = 2 } in "
                "let c = PairMaybe { m = Maybe::Just { value = Arc::new(30) }, n = 3 } in "
                "let d: Option<Cont<Int32>> = Option::None in "
                "show(OptOps::touch(a, b, c, d))",
                nullable_decls,
            )
        )
        touch_fn = next(f for f in nullable_prog.functions if f.name.endswith(".touch"))
        p_layouts = [touch_fn.locals[pid].layout for pid in touch_fn.param_locals]
        # `Option<Arc<Int64>>` is 8-byte scalar ptr with null_tag=0.
        self.assertEqual(
            (p_layouts[0].size, p_layouts[0].align, p_layouts[0].scalar), (8, 8, "ptr")
        )
        self.assertEqual(p_layouts[0].nullable_null_tag, 0)
        # `{ opt: Option<Arc<Int64>>, n: Int64 }` is 16 bytes (not 24!).
        self.assertEqual((p_layouts[1].size, p_layouts[1].align), (16, 8))
        # `{ m: Maybe, n: Int64 }` is 16 bytes (non-empty-first enum also 8 bytes!).
        self.assertEqual((p_layouts[2].size, p_layouts[2].align), (16, 8))
        # `Option<Cont<Int32>>` is 8-byte scalar ptr.
        self.assertEqual(
            (p_layouts[3].size, p_layouts[3].align, p_layouts[3].scalar), (8, 8, "ptr")
        )

        # 2. Static immortal `ConstArc`, `DropReuse` in-place reuse (unique & shared),
        #    and O(1)-stack box-last-field TRMC (`lmap`, `lfilter`, `lappend`, mutual TRMC) at `-O0`.
        trmc_decls = textwrap.dedent("""\
            enum List
              | Nil
              | Cons { head: Int64, tail: Arc<List> }

            enum Tree
              | Leaf { v: Int64 }
              | Node { left: Arc<Tree>, right: Arc<Tree> }

            struct Ops
              def build(n: Int64, acc: Arc<List>) -> Arc<List> =
                if n <= 0 then acc
                else Ops::build(n - 1, Arc::new(List::Cons { head = n, tail = acc }))

              def lmap(xs: Arc<List>) -> Arc<List> =
                match xs.get() with
                  | List::Nil -> Arc::new(List::Nil)
                  | List::Cons { head, tail } ->
                    Arc::new(List::Cons { head = head + 1, tail = Ops::lmap(tail) })

              def lfilter(xs: Arc<List>) -> Arc<List> =
                match xs.get() with
                  | List::Nil -> Arc::new(List::Nil)
                  | List::Cons { head, tail } ->
                    if head % 2 == 0 then
                      Arc::new(List::Cons { head = head, tail = Ops::lfilter(tail) })
                    else
                      Ops::lfilter(tail)

              def lappend(xs: Arc<List>, ys: Arc<List>) -> Arc<List> =
                match xs.get() with
                  | List::Nil -> ys
                  | List::Cons { head, tail } ->
                    Arc::new(List::Cons { head = head, tail = Ops::lappend(tail, ys) })

              def even_map(xs: Arc<List>) -> Arc<List> =
                match xs.get() with
                  | List::Nil -> Arc::new(List::Nil)
                  | List::Cons { head, tail } ->
                    Arc::new(List::Cons { head = head + 1, tail = Ops::odd_map(tail) })

              def odd_map(xs: Arc<List>) -> Arc<List> =
                match xs.get() with
                  | List::Nil -> Arc::new(List::Nil)
                  | List::Cons { head, tail } ->
                    Arc::new(List::Cons { head = head + 2, tail = Ops::even_map(tail) })

              def lsum(xs: Arc<List>, acc: Int64) -> Int64 =
                match xs.get() with
                  | List::Nil -> acc
                  | List::Cons { head, tail } -> Ops::lsum(tail, acc + head)

              def inc_tree(t: Arc<Tree>) -> Arc<Tree> =
                match t.get() with
                  | Tree::Leaf { v } -> Arc::new(Tree::Leaf { v = v + 1 })
                  | Tree::Node { left, right } ->
                    Arc::new(Tree::Node { left = Ops::inc_tree(left), right = Ops::inc_tree(right) })

              def sum_tree(t: Arc<Tree>) -> Int64 =
                match t.get() with
                  | Tree::Leaf { v } -> v
                  | Tree::Node { left, right } -> Ops::sum_tree(left) + Ops::sum_tree(right)
            """)
        trmc_body = textwrap.dedent("""\
            let nil = Arc::new(List::Nil) in
            let _ = nil.get() in
            let xs = Ops::build(1000000, nil) in
            let mapped = Ops::lmap(xs) in
            let filtered = Ops::lfilter(mapped) in
            let s1 = Ops::lsum(filtered, 0) in
            let a = Ops::build(250000, Arc::new(List::Nil)) in
            let b = Ops::build(250000, Arc::new(List::Nil)) in
            let s2 = Ops::lsum(Ops::even_map(Ops::lappend(a, b)), 0) in
            let sh = Ops::build(10, Arc::new(List::Nil)) in
            let sh2 = Ops::lmap(sh) in
            let s3 = Ops::lsum(sh, 0) + Ops::lsum(sh2, 0) in
            let t = Arc::new(Tree::Node {
              left = Arc::new(Tree::Leaf { v = 3 }),
              right = Arc::new(Tree::Leaf { v = 4 }),
            }) in
            let t_shared = Ops::inc_tree(t) in
            let t_uniq = Ops::inc_tree(t_shared) in
            let s4 = Ops::sum_tree(t) + Ops::sum_tree(t_uniq) in
            Print::print(fmt("{} {} {} {}\\n", s1, s2, s3, s4))
            """)
        trmc_prog = compile_text(main_program(trmc_body, trmc_decls))
        by_name = {f.name: f for f in trmc_prog.functions}
        # Immortal `ConstArc` emitted for `Arc::new(List::Nil)`.
        self.assertTrue(
            any(
                isinstance(s, mir.ConstArc)
                for s in perceus.iter_stmts(by_name["main.Main.main"].body)
            )
        )
        # TRMC `$into` variants generated with `WriteArcHole(..., reuse=...)` + `TailCall`.
        for fn_name in (
            "main.Ops.lmap$into",
            "main.Ops.lfilter$into",
            "main.Ops.lappend$into",
            "main.Ops.even_map$into",
            "main.Ops.odd_map$into",
        ):
            self.assertIn(fn_name, by_name)
            stmts = perceus.iter_stmts(by_name[fn_name].body)
            self.assertTrue(any(isinstance(s, mir.DropReuse) for s in stmts))
            self.assertTrue(
                any(
                    isinstance(s, mir.WriteArcHole) and s.reuse is not None
                    for s in stmts
                )
            )
            self.assertTrue(any(isinstance(s, mir.TailCall) for s in stmts))
        # `inc_tree` also TRMC-specializes its right spine (`inc_tree$into`), reusing
        # `DropReuse` tokens via BOTH `AllocArc(reuse=...)` (Leaf) and `WriteArcHole(reuse=...)` (Node)!
        inc_stmts = perceus.iter_stmts(by_name["main.Ops.inc_tree$into"].body)
        self.assertTrue(any(isinstance(s, mir.DropReuse) for s in inc_stmts))
        self.assertTrue(
            any(isinstance(s, mir.AllocArc) and s.reuse is not None for s in inc_stmts)
        )
        self.assertTrue(
            any(
                isinstance(s, mir.WriteArcHole) and s.reuse is not None
                for s in inc_stmts
            )
        )
        # `lmap` keeps `xs` owned (for reuse) and `lsum` keeps `xs` owned (for TCO).
        self.assertEqual(by_name["main.Ops.lmap"].borrowed_params, ())
        self.assertEqual(by_name["main.Ops.lsum"].borrowed_params, ())

        # 3. TCO-preserving borrowed parameters: zero `Retain` at call sites & `TailCall` preserved,
        #    plus mixed borrowed + owned same-variable call.
        borrow_decls = textwrap.dedent("""\
            struct ReadOps
              def sum_at(s: Span<Int64>, i: USize, acc: Int64) -> Int64 =
                if i >= s.len() then acc
                else ReadOps::sum_at(s, i + 1, acc + s[i])

              def mix(borrowed: Span<Int64>, owned: Span<Int64>) -> Int64 =
                let updated = owned.set(0, 99) in
                borrowed[0] + updated[0]
            """)
        borrow_body = (
            "let arr: [4]Int64 = [1, 2, 3, 4] in "
            "let s = arr.span() in "
            "let r = ReadOps::sum_at(s, 0, 0) + ReadOps::sum_at(s, 0, 0) in "
            "let m = ReadOps::mix(s, s) in "
            "show(r + m)"
        )
        borrow_prog = compile_text(main_program(borrow_body, borrow_decls))
        b_fns = {f.name: f for f in borrow_prog.functions}
        sum_fn = b_fns["main.ReadOps.sum_at"]
        mix_fn = b_fns["main.ReadOps.mix"]
        self.assertEqual(sum_fn.borrowed_params, (sum_fn.param_locals[0],))
        self.assertTrue(
            any(isinstance(s, mir.TailCall) for s in perceus.iter_stmts(sum_fn.body))
        )
        self.assertEqual(mix_fn.borrowed_params, (mix_fn.param_locals[0],))
        # Calling `sum_at(s, ...)` twice retains nothing; only `mix(s, s)` retains, once.
        main_retains = [
            s
            for s in perceus.iter_stmts(b_fns["main.Main.main"].body)
            if isinstance(s, mir.Retain)
        ]
        self.assertEqual(len(main_retains), 1)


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
            cli.main()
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
            'struct Print extern def print(text: Text) from "volute_runtime__print_utf8"',
            "struct Main",
            '  def show<T: Display>(value: T) = Print::print(fmt("{}\\n", value))',
            "  def main() =",
            textwrap.indent(body.replace("show(", "Main::show("), "    "),
        )
    )


def elaborate_text(
    text: str, config: vocab.BuildConfig = vocab.DEFAULT_CONFIG
) -> tir.Program:
    parsed = parser.Parser().program_from_file("main", parse(text))
    return tir.elaborate(parsed, "Main", config)


def compile_text(
    text: str, config: vocab.BuildConfig = vocab.DEFAULT_CONFIG
) -> mir.Program:
    return perceus.apply(mir.lower(elaborate_text(text, config)))


def load_program(files: dict[str, str], entry: str = "app/main.volute") -> mir.Program:
    """Write the files to a workspace (`src/` + entry), then lower to MIR."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(textwrap.dedent(text))
        parsed = parser.Parser().parse_program(root / entry, root / "src")
        return perceus.apply(mir.lower(tir.elaborate(parsed, "Main")))


def parse(text: str) -> ast.File:
    return parser.Parser().parse(source.File(Path("backend.volute"), text))


if __name__ == "__main__":
    unittest.main()
