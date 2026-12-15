import re
import tempfile
import textwrap
import unittest
from pathlib import Path

from tests import fuzz
from tests.helpers import (
    compile_text,
    elaborate_text,
    load_program,
    main_program,
    parse,
)
from volute import ast, elaborator, llvm, mir, parser, perceus, tir, vocab
from volute.excepts import InternalError, UserError

__all__ = ["BackendTests"]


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
            "main = λ (_: i32) => ();": "invalid-entry",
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
            + "g = λ [T: Type] (v: T) {i: I(T)} i32 => v.x;\nmain = λ () => ();": (
                "missing-field"
            ),
            typeclass
            + "g = λ [T: Type] (v: T) {i: I(T)} i32 => v;\nmain = λ () => ();": (
                "type-mismatch"
            ),
            "id = λ [T: Type] (x: T) i32 => x;\nmain = λ () => ();": "type-mismatch",
            typeclass
            + "g = λ [T: Type] (_: T) {_: I(T)} => ();\nmain = λ () => g(S {});": (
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
            + "impl _ = I(S) { f = λ (_) => 1, h = λ (_) => 2 };\nmain = λ () => ();": (
                "field-mismatch"
            ),
            typeclass + "impl _ = I(S) { f = λ (_) => () };\nmain = λ () => ();": (
                "type-mismatch"
            ),
            typeclass
            + "impl _ = I(S) { f = λ (_) => 1 };\n"
            + "impl _ = λ [T: Type] => I(T) { f = λ (_) => 2 };\n"
            + "f = λ [T: Type] (it: T) {i: I(T)} i32 => i.f(it);\n"
            + "main = λ () => (x = f(S {}); ());": "overlapping-impls",
            "f = λ (impl x: i32) => ();\nmain = λ () => ();": "invalid-syntax",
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
            "make = λ [_: Type] () i32 => 1;\nmain = λ () => (b = make(); ());": (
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
            "f = λ (_: Π (n: usize) Arr(i32, n)) i32 => 0;\n"
            "h = λ (_: usize) Arr(i32, 2) => [1, 2];\n"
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

    def test_a_function_says_whether_it_has_an_effect(self) -> None:
        declarations = textwrap.dedent("""\
            print = extern Π (text: Text) {IO} unit from "print";
            read = extern Π () {IO} usize from "read";
            Sink = λ (T: Type) => struct { put: Π (it: T) unit };
            S = struct {};
            """)
        cases = {
            # A function written without `{IO}` calls nothing that requires
            # `IO`: not an extern, not a function it is handed, and not
            # where a typeclass says that its function has none.
            'f = λ (x: i32) i32 => (print("x"); x);': "missing-implementation",
            "f = λ (g: Π () {IO} unit) unit => g();": "missing-implementation",
            'f = λ (x: i32) i32 => if (x == 0) 0 else (print("x"); f(x - 1));': (
                "missing-implementation"
            ),
            'impl _ = Sink(S) { put = λ (_) => print("x") };': "missing-implementation",
            # A function with an effect is not one with none, wherever a
            # value goes: an argument, a field, a result.
            "apply = λ (f: Π (x: i32) i32) i32 => f(1);\n"
            'noisy = λ (x: i32) {IO} i32 => (print("x"); x);\n'
            "y = λ () {IO} i32 => apply(noisy);": "type-mismatch",
            'impl _ = Sink(S) { put = λ (_) {IO} => print("x") };': "type-mismatch",
            'f = λ () Π () unit => λ () {IO} => print("x");': "type-mismatch",
            # A parameter is not a value that goes somewhere: what a function
            # says it takes is what it is handed.
            "each = λ (f: Π (g: Π () {IO} unit) {IO} unit) {IO} unit => f(λ () {IO} => ());\n"
            "y = λ () {IO} => each(λ (g: Π () unit) => g());": "type-mismatch",
            # Nor does a type that holds a function type stand for another.
            "f = λ (fs: Span(Π () unit)) Span(Π () {IO} unit) => fs;": "type-mismatch",
            # Nothing has an effect while compiling: not a top-level binding,
            # not what a type mentions, and not a function that runs then.
            'x = print("x");': "missing-implementation",
            "f = λ () {IO} => (n = read(); xs = array.fill(n, 0); ());": "not-comptime",
            "f = λ [T: Type] {IO} => 1;": "signature-mismatch",
            "F = λ (T: Type) {IO} Type => T;": "signature-mismatch",
            "F = Π [T: Type] {IO} T;": "signature-mismatch",
            # Nor does what is taken on trust run then.
            "n = trust(λ () {IO} => read());\n"
            "f = λ () => (xs = array.fill(n, 0); ());": "not-comptime",
        }
        for text, id_ in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(f"{declarations}{text}\nmain = λ () => ();")
                self.assertEqual(raised.exception.id, id_)
        # The error is at the call, and names the missing implicit (`IO`).
        with self.assertRaises(UserError) as raised:
            elaborate_text(declarations + 'main = λ () => (\n  print("x")\n);')
        self.assertEqual(raised.exception.message, "no instance of IO")
        self.assertEqual(raised.exception.loc.span.beg.line, 5)
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                "f = λ (x: i32) {IO} i32 => x;\n"
                "g = λ (h: Π (x: i32) i32) i32 => h(1);\n"
                "main = λ () => (y = g(f); ());"
            )
        self.assertEqual(
            raised.exception.message,
            "expected Π (x: i32) i32, found Π (x: i32) {IO} i32",
        )
        # A function with an effect is a value like any other: a function
        # with none may make one, pass one on, and hold one. A function need
        # not have the effect it is allowed.
        program = compile_text(
            declarations
            + textwrap.dedent("""\
            logger = λ (prefix: Text) Π (line: Text) {IO} unit =>
              λ (line: Text) {IO} => print(text.concat(prefix, line));
            each = λ (f: Π (x: i32) {IO} unit, n: i32) {IO} unit =>
              if (n == 0) () else (f(n); each(f, n - 1));
            Pair = struct { first: Π (line: Text) {IO} unit, second: Π () {IO} usize };
            idle = λ () {IO} => ();
            traced = λ (x: i32) i32 => trust(λ () {IO} => (print("traced"); x + 1));
            # A function with no effect goes where one that may have one is
            # wanted: named, written there, a field, a result, an intrinsic.
            quiet = λ (_: i32) unit => ();
            Voice = λ (T: Type) => struct { speak: Π (it: T) {IO} unit };
            impl _ = Voice(S) { speak = λ (_) => () };
            still = λ () Π (x: i32) {IO} unit => quiet;
            sized = λ (measure: Π (it: Span(i32)) {IO} usize) {IO} usize =>
              measure(span.alloc(2, 0));
            main = λ () {IO} => (
              pair = Pair { first = logger("a"), second = read };
              pair.first("b");
              each(λ (_) {IO} => print("x"), i32(pair.second()));
              each(quiet, 1);
              each(λ (_) => (), 1);
              each(still(), 1);
              quieter = Pair { first = λ (_) => (), second = λ () => 2 };
              n = sized(span.len);
              idle();
              y = traced(1);
            );
            """)
        )
        names = [function.name for function in program.functions]
        # What `trust` is given there is its body: no function value is made.
        self.assertEqual([n for n in names if "traced" in n], ["traced"])
        # An effect leaves nothing in the program: with and without it, a
        # function is the same code.
        marked, plain = (
            llvm.emit(
                compile_text(
                    f"f = λ (x: i32){pack} i32 => x + 1;\nmain = λ () {{IO}} => f(1);"
                )
            ).ir
            for pack in (" {IO}", "")
        )
        self.assertEqual(marked, plain)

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
        self.assertNotIn("never lowered", llvm.emit(program).ir)

    def test_static_calls_and_extern_signatures(self) -> None:
        file = parse(
            'print = extern Π (text: Text) {IO} unit from "print";\n'
            'main = λ () {IO} => print("hello");'
        )
        print_binding, main_binding = file.bindings
        assert isinstance(print_binding.value, ast.ExternExpr)
        assert isinstance(main_binding.value, ast.LambdaExpr)
        self.assertEqual(print_binding.value.link_name, "print")
        self.assertFalse(print_binding.value.is_intrinsic)
        self.assertIsInstance(main_binding.value.body, ast.CallExpr)
        src = llvm.emit(
            compile_text(
                'print = extern Π (text: Text) {IO} unit from "print";\n'
                'main = λ () {IO} => print("hello");'
            )
        ).ir
        self.assertIn('declare void @"print"(ptr', src)
        # An extern is a type and a link name, ended by `;`.
        for text in (
            'f = extern Π () unit from "f"',
            'f = extern Π () unit "f";',
            "f = extern Π () unit from f;",
            'f = extern Π (x: i32) from "f";',
            'f = extern λ (x: i32) unit => () from "f";',
            "f = intrinsic Π () unit;",
            "f = extern;",
            "extern Print = print(text: Text)",
        ):
            with self.subTest(text=text), self.assertRaises(UserError):
                parse(text)
        # The host supplies one function for an import, not one per type.
        for text in (
            'f = extern Π [T: Type] (x: T) unit from "f";',
            'f = extern Π [T: Type] (x: T) unit from "volute_intrinsic__id";',
        ):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(main_program("()", text))
            self.assertEqual(raised.exception.id, "extern-signature")
        # `intrinsic` is reserved for the standard library.
        for text in (
            'f = intrinsic Π () usize from "heap_base";',
            'f = intrinsic Π [T: Type] () usize from "size_of";',
        ):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(main_program("()", text))
            self.assertEqual(raised.exception.id, "intrinsic-outside-stdlib")
        # A function value that is not the extern itself is not one.
        with self.assertRaises(UserError) as raised:
            compile_text(main_program("()", 'f = extern Π (x) unit from "f";'))
        self.assertEqual(raised.exception.id, "missing-annotation")

    def test_a_struct_that_holds_a_handle_is_a_struct_to_the_host(self) -> None:
        # A struct with one handle in it is counted as that handle is, and
        # still goes to C by address, as any struct does, and comes back
        # through the pointer that C takes first.
        src = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                Handle = extern struct;
                Tagged = struct { handle: Handle, bonus: i32 };
                Found = struct { code: i32, handle: Option(Handle) };
                open = extern Π (id: i32) Handle from "host_open";
                find = extern Π (id: i32) Found from "host_find";
                read = extern Π (tagged: Tagged) i32 from "host_read_tagged";
                main = λ () i32 => (
                  found = find(1);
                  read(Tagged { handle = open(2), bonus = found.code })
                );
                """)
            )
        )
        self.assertIn('declare void @"host_find"(ptr %".1", i32 %".2")', src.ir)
        self.assertIn('declare i32 @"host_read_tagged"(ptr %".1")', src.ir)
        # Only the handle that is returned alone goes through a wrapper.
        self.assertIn("extern VoluteHostRef host_open(", src.ffi)
        self.assertNotIn("host_find", src.ffi)
        self.assertNotIn("host_read_tagged", src.ffi)

    def test_an_extern_is_an_instances_function(self) -> None:
        # It may take `it`, satisfy a typeclass, and be called through a
        # function that asks for the instance.
        declarations = textwrap.dedent("""\
            Sink = λ (T: Type) => struct { write: Π (it: T, text: Text) {IO} unit };
            line = λ [T: Type] (it: T, text: Text) {s: Sink(T), IO} =>
              s.write(it, fmt("{}\\n", text));
            Console = struct { tag: i32 };
            impl _ = Sink(Console) {
              write = extern Π (it: Console, text: Text) {IO} unit from "volute_runtime__write_to",
            };
            Null = struct {};
            impl _ = Sink(Null) {
              write = extern Π (it: Null, text: Text) {IO} unit from "volute_runtime__print_utf8",
            };
            twice = λ [S: Type] (sink: S, text: Text) {s: Sink(S), IO} => (
              line(sink, text);
              line(sink, text)
            );
            """)
        # `it` is handed to the host first, unless it has no size.
        console = compile_text(
            main_program('line(Console { tag = 1 }, "x")', declarations)
        )
        self.assertIn(
            'declare void @"volute_runtime__write_to"(ptr', llvm.emit(console).ir
        )
        console_write = next(
            e for e in console.externs if e.link_name == "volute_runtime__write_to"
        )
        self.assertEqual(len(console_write.params), 2)
        null = compile_text(main_program('twice(Null {}, "x")', declarations))
        null_write = next(
            e for e in null.externs if e.link_name == "volute_runtime__print_utf8"
        )
        self.assertEqual(len(null_write.params), 1)
        # An extern is held to the typeclass's signature like any function.
        failures = {
            "Tr = λ (T: Type) => struct { f: Π (it: T) i32 };\n"
            "S = struct {};\n"
            'impl _ = Tr(S) { f = extern Π (it: S) Text from "f" };': "type-mismatch",
            "Tr = λ (T: Type) => struct { f: Π (it: T) i32 };\n"
            "S = struct {};\n"
            'impl _ = Tr(S) { f = extern Π [U: Type] (it: S) i32 from "f" };': (
                "extern-signature"
            ),
        }
        for extra, id_ in failures.items():
            with self.subTest(extra=extra), self.assertRaises(UserError) as raised:
                compile_text(main_program('print("x")', extra))
            self.assertEqual(raised.exception.id, id_)

    def test_zero_size_types_are_erased(self) -> None:
        program = textwrap.dedent("""\
            Marker = struct {};
            Wrapped = struct { marker: Marker, nothing: unit };
            Mixed = struct { a: unit, b: i32, c: Marker, d: i32 };
            sum = λ (it: Mixed) i32 => it.b + it.d;
            Maybe = λ (T: Type) => enum { None, Some { value: T } };
            id = λ [T: Type] (x: T) T => x;
            payload = λ (m: Maybe(unit)) i32 =>
              match (m) {
                Maybe(unit).Some { value = () } => 7,
                Maybe(unit).None => 0,
              };
            main = λ () i32 => (
              u = ();
              w = Wrapped { marker = Marker {}, nothing = id(u) };
              m = Mixed { d = 4, c = w.marker, b = 3, a = w.nothing };
              units = the(Arr(unit, 3), [(), (), ()]);
              none = the(Arr(i32, 0), []);
              sum(m) * 1000 + i32(array.len(units)) * 100
                + payload(Maybe(unit).Some { value = () }) * 10 + i32(array.len(none))
            );
            """)
        compiled = compile_text(program)
        src = llvm.emit(compiled).ir
        self.assertNotIn("Wrapped", src)
        self.assertNotIn("Marker", src)
        # Only the two numbers of `Mixed` are stored; a copy for `unit` takes nothing.
        self.assertIn('@"volute_sum"([2 x i32]', src)
        self.assertIn('@"volute_id_unit_"()', src)
        main = next(f for f in compiled.functions if f.name == "main")
        stored = {local.name: local.layout.size for local in main.locals}
        self.assertEqual(stored["m"], 8)
        for erased in ("u", "w", "units", "none"):
            self.assertNotIn(erased, stored)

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
            'print(fmt("{} {}", 1))': "argument-count",
            'print(fmt("none", 1))': "argument-count",
            'print(fmt("{}", S {}))': "missing-implementation",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body):
                with self.assertRaises(UserError) as raised:
                    compile_text(main_program(body, "S = struct {};"))
                self.assertEqual(raised.exception.id, id_)
        for literal in ('"{x}"', '"{"', '"}"', '"{0}"', '"{} }"'):
            with self.subTest(literal=literal):
                with self.assertRaises(UserError) as raised:
                    compile_text(main_program(f"print(fmt({literal}, 1))"))
                self.assertEqual(raised.exception.id, "invalid-format")
        # `<<` shifts integers, and nothing else.
        with self.assertRaises(UserError) as raised:
            compile_text("S = struct {};\nmain = λ () => (x = S {} << 1; ());")
        self.assertEqual(raised.exception.id, "missing-implementation")

    def test_text_literals(self) -> None:
        # Longer than an instruction can list; equal literals share their data.
        long = "x" * 20000
        text = main_program(f'(print("{long}\\n"); print("{long}\\n"))')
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
                parse(main_program(f"print({literal})"))
            self.assertEqual(raised.exception.id, "invalid-escape")
        with self.assertRaises(UserError) as raised:
            parse(r'f = extern Π () unit from "\x";')
        self.assertEqual(raised.exception.id, "invalid-escape")

    def test_number_rules(self) -> None:
        # The least value divided by -1 traps at every width, as a zero divisor does.
        failures = {
            "(x = the(u8, -1); ())": "literal-out-of-range",
            "(x = the(i8, 128); ())": "literal-out-of-range",
            "show(1e999)": "literal-out-of-range",
            "(f = the(f32, 1e39); ())": "literal-out-of-range",
            "(x = the(u32, 5); show(-x))": "missing-implementation",
            # Explicit mismatched operand types still fail against the expected type.
            "(x = the(i32, i64(1) + 2); ())": "type-mismatch",
            "(x = the(u8, 1 + i32(2)); ())": "type-mismatch",
            "(y = the(f32, f64(1.0) / 3.0); ())": "type-mismatch",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body))
            self.assertEqual(raised.exception.id, id_)
        # The extremes themselves are numbers.
        compile_text(main_program("(a = the(u8, 255); b = the(i8, -128); ())"))

    def test_modules(self) -> None:
        files = {
            "src/geo/points.volute": """\
                export { Point, Area, sum, area_of }
                Point = struct { x: i32, y: i32 };
                sum = λ (it: Point) i32 => it.x + it.y;
                Hidden = struct {};
                Area = λ (T: Type) => struct { area: Π (it: T) i32 };
                impl _ = Area(Point) { area = λ (it) => it.x * it.y };
                area_of = λ [T: Type] (shape: T) {a: Area(T)} i32 => a.area(shape);
                """,
            "src/other.volute": """\
                export { Point, make, z }
                # Another Point, which must not collide with geo.points'.
                Point = struct { z: i64 };
                make = λ () Point => Point { z = 7 };
                z = λ (p: Point) i32 => i32(p.z);
                """,
            "app/main.volute": """\
                import {
                  geo.points { Point, sum, area_of }
                  other
                }
                main = λ () i32 => (
                  p = Point { x = 2, y = 3 };
                  sum(p) * 1000 + area_of(p) * 10 + other.z(other.make())
                );
                """,
        }
        names = [fn.name for fn in load_program(files).functions]
        self.assertEqual(
            names,
            [
                "main",
                "sum",
                "area_of(Point, Area(Point) { area = Area(Point).area })",
                "make",
                "z",
                "Area(Point).area",
            ],
        )
        # A module `pkg.volute` sits beside its sibling `pkg/` directory and can re-export symbols;
        # entry scripts outside `src/` may share its stem (`app/pkg.volute`) without colliding.
        # `__lib__.volute` is not resolved as a directory module, and entry scripts under `app/` cannot be imported.
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "src/legacy/__lib__.volute": "export { Value }\nValue = struct {};",
                    "app/main.volute": "import { legacy { Value } }\nmain = λ () => ();",
                }
            )
        self.assertEqual(raised.exception.id, "missing-module")
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "app/helper.volute": "export { Helper }\nHelper = struct {};",
                    "app/main.volute": "import { helper { Helper } }\nmain = λ () => ();",
                }
            )
        self.assertEqual(raised.exception.id, "missing-module")
        failures = {
            "import { geo.points { Hidden } }": "missing-symbol",
            "import { nowhere { Thing } }": "missing-module",
            "import { geo.points { Point } }\nPoint = struct {};": "duplicate-name",
            "import { geo.points { Point } }\n"
            "impl _ = Eq(Point) { eq = λ (_, _) => true };": "orphan-impl",
            # A builtin type belongs to no module.
            "impl _ = Eq(Text) { eq = λ (_, _) => true };": "orphan-impl",
            # A function is in scope only where it is imported.
            "import { geo.points { Point } }\n"
            "main2 = λ () => (p = Point { x = 1, y = 2 }; _ = area_of(p); ());": (
                "missing-symbol"
            ),
            # The module's name does not bring in its parts, but its alias does.
            "import { geo.points { Point } }\n"
            "main2 = λ () => (_ = geo.points.sum(Point { x = 1, y = 2 }); ());": (
                "missing-symbol"
            ),
            "import { geo.points { Point } }\n"
            "main2 = λ () => (_ = Point { x = 1, y = 2 }:area(); ());": "missing-symbol",
        }
        for text, id_ in failures.items():
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                load_program(
                    {**files, "app/main.volute": text + "\nmain = λ () => ();"}
                )
            self.assertEqual(raised.exception.id, id_)
        # A module written alone is reached through its last name.
        load_program(
            {
                **files,
                "app/main.volute": "import { geo.points }\n"
                "main = λ () => (_ = points.area_of(points.Point { x = 1, y = 2 }); ());",
            }
        )
        # `prelude` and `std` are reserved stdlib namespaces: workspace files under `src/`
        # cannot shadow them or be compiled as stdlib modules.
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "app/main.volute": "import { prelude { Thing } }\nmain = λ () => ();",
                    "src/prelude.volute": "export { Thing }\nThing = struct {};",
                }
            )
        self.assertEqual(raised.exception.id, "missing-symbol")
        for reserved in ("src/prelude.volute", "src/std/webgpu.volute"):
            with (
                self.subTest(reserved=reserved),
                self.assertRaises(UserError) as raised,
            ):
                load_program({reserved: "main = λ () => ();"}, entry=reserved)
            self.assertEqual(raised.exception.id, "duplicate-name")
        for reserved_name in ("prelude", "prelude.extra", "std", "std.webgpu"):
            with (
                self.subTest(reserved_name=reserved_name),
                self.assertRaises(UserError) as raised,
            ):
                parser.Parser().program_from_file(
                    reserved_name, parse("main = λ () => ();"), vocab.build_config()
                )
            self.assertEqual(raised.exception.id, "duplicate-name")
        # A declaration does not take the name of a builtin type.
        for text in ("i32 = struct { flag: bool };", "Arc = struct {};"):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(f"{text}\nmain = λ () => ();")
            self.assertEqual(raised.exception.id, "duplicate-name")
        # A module's own names come before the prelude's.
        compile_text("Display = struct {};\nmain = λ () => ();")

    def test_include_str(self) -> None:
        files = {
            "app/main.volute": """\
                import { gfx.shaders }
                vertex = λ () Text => include_str("tri.wgsl");
                common = λ () Text => include_str("../shared/common.wgsl",);
                empty = λ () Text => include_str("empty.txt");
                main = λ () usize =>
                  text.len(vertex()) + text.len(common())
                    + text.len(shaders.fragment()) + text.len(empty());
                """,
            "app/tri.wgsl": "@vertex\nfn vs() -> @builtin(position) vec4f\n",
            "app/empty.txt": "",
            "shared/common.wgsl": "// shared é🐚\n",
            "src/gfx/shaders.volute": """\
                export { fragment }
                fragment = λ () Text => include_str("frag.wgsl");
                """,
            "src/gfx/frag.wgsl": "@fragment\nfn fs() -> @location(0) vec4f\n",
        }
        # Each file is found next to the source that includes it.
        ir = llvm.emit(load_program(files)).ir
        # `include_bytes` takes a file as it is, text or not.
        blob = bytes(range(256))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "blob.bin").write_bytes(blob)
            main_path = root / "main.volute"
            main_path.write_text(
                'main = λ () usize => span.len(include_bytes("blob.bin",));',
                encoding="utf-8",
            )
            parsed = parser.Parser().parse_program(
                main_path, root / "src", vocab.build_config()
            )
            checked = elaborator.elaborate(parsed, "main")
            lowered = perceus.apply(mir.lower(tir.specialize(checked)))
            self.assertIn(
                "".join(f"\\{byte:02x}" for byte in blob[128:136]),
                llvm.emit(lowered).ir.lower(),
            )
        for included in ("fn vs() -> @builtin", "// shared ", "fn fs() -> @location"):
            self.assertIn(included, ir)
        for bad_path in ("missing.wgsl", "", "/shader.wgsl", "."):
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(UserError) as raised:
                    load_program(
                        {
                            "app/main.volute": (
                                f'main = λ () Text => include_str("{bad_path}");'
                            )
                        }
                    )
                self.assertEqual(raised.exception.id, "include-failed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bad.bin").write_bytes(b"\xff\xfe")
            main_path = root / "main.volute"
            main_path.write_text(
                'main = λ () Text => include_str("bad.bin");', encoding="utf-8"
            )
            with self.assertRaises(UserError) as raised:
                parsed = parser.Parser().parse_program(
                    main_path, root / "src", vocab.build_config()
                )
                elaborator.elaborate(parsed, "main")
            self.assertEqual(raised.exception.id, "include-failed")

    def test_patterns_are_checked(self) -> None:
        declarations = textwrap.dedent("""\
            E = enum { A { value: i32 }, B };
            derive(Eq)
            One = enum { Only { value: i32 } };
            P = struct { x: bool, y: bool };
            Q = struct { x: bool };
            """)
        failures = {
            # An arm the arms before it leave nothing for.
            "show(match (true) { _ => 1, true => 2 })": "unreachable-arm",
            "show(match (true) { true => 1, false => 2, _ => 3 })": "unreachable-arm",
            "show(match (5) { 1 => 1, 1 => 2, _ => 3 })": "unreachable-arm",
            'show(match ("a") { "a" => 1, "a" => 2, _ => 3 })': "unreachable-arm",
            "show(match (E.B) { E.A { value = _ } => 1, E.B => 2, E.A { value = 3 } => 3 })": (
                "unreachable-arm"
            ),
            "show(match (P { x = true, y = true }) { P { x = true } => 1, "
            "P { x = false } => 2, P { y = true } => 3 })": "unreachable-arm",
            'show(match ("a") { "a" => 1 })': "non-exhaustive-match",
            # A case is built from exactly its fields, and tested by their names.
            "(e = E.A; ())": "missing-field",
            "(e = E.A { other = 1 }; ())": "missing-field",
            "(e = E.A { value = 1, value = 2 }; ())": "duplicate-name",
            "show(match (E.B) { E.A { other } => 1, _ => 2 })": "field-mismatch",
            "show(match (E.B) { E.A { value, value } => 1, _ => 2 })": "duplicate-name",
            # A pattern names its type as an expression does: through the scope.
            "show(match (E.B) { F.B => 1, _ => 2 })": "missing-symbol",
            "show(match (E.B) { One.Only { value = _ } => 1, _ => 2 })": (
                "pattern-mismatch"
            ),
            "show(match (P { x = true, y = true }) { Q { x } => 1 })": "pattern-mismatch",
            "show(match (P { x = true, y = true }) { E { x } => 1 })": "not-a-struct",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body, declarations))
            self.assertEqual(raised.exception.id, id_)

    def test_two_typeclasses_may_share_a_field_name(self) -> None:
        declarations = textwrap.dedent("""\
            A = λ (T: Type) => struct { name: Π (it: T) Text };
            B = λ (T: Type) => struct { name: Π (it: T) Text };
            S = struct {};
            impl _ = A(S) { name = λ (_) => "a" };
            impl _ = B(S) { name = λ (_) => "b" };
            name_a = λ [T: Type] (it: T) {a: A(T)} Text => a.name(it);
            name_b = λ [T: Type] (it: T) {b: B(T)} Text => b.name(it);
            both = λ [T: Type] (value: T) {a: A(T), b: B(T)} Text =>
              text.concat(a.name(value), b.name(value));
            twice = λ [T: Type, V: Type] (_: T, value: V) {_: A(T)} V => value;
            """)
        body = (
            '(show(fmt("{}{}{}", name_a(S {}), name_b(S {}), both(S {})));'
            " show(twice(S {}, 7)); show(twice(S {}, 8)))"
        )
        names = [
            fn.name for fn in compile_text(main_program(body, declarations)).functions
        ]
        self.assertIn("A(S).name", names)
        self.assertIn("B(S).name", names)
        failures = {
            # A field is read from an instance, not from a value.
            "show(S {}.name())": "missing-field",
            "show(name_a())": "argument-count",
            "show(name_a(1))": "missing-implementation",
            "show(name_c(S {}))": "missing-symbol",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body, declarations))
            self.assertEqual(raised.exception.id, id_)
        # Two instances at the same distance are not told apart.
        with self.assertRaises(UserError) as raised:
            compile_text(
                main_program(
                    "show(name_a(S {}))",
                    declarations + 'impl _ = A(S) { name = λ (_) => "again" };\n',
                )
            )
        self.assertEqual(raised.exception.id, "overlapping-impls")

    def test_functions_are_checked_where_they_are_written(self) -> None:
        # Nothing here is called by `main`, which only prints.
        shape = (
            "Shape = λ (T: Type) => struct { area: Π (it: T) i32 };\nSq = struct {};\n"
        )
        tr = "Tr = λ (T: Type) => struct { f: Π (it: T) i32 };\nS = struct {};\n"
        pick = "Tr = λ (T: Type) => struct { pick: Π [U: Type] (it: T, x: U) U };\nS = struct {};\n"
        failures = {
            'broken = λ () i32 => "text";': "type-mismatch",
            "name_of = λ [T: Type] (x: T) Text => x.name();": "missing-field",
            "one = λ [T: Type] () T => 1;": "type-mismatch",
            tr + "g = λ [T: Type] (it: T) {t: Tr(T)} i32 => t.missing(it);": (
                "missing-field"
            ),
            # An instance is held to its typeclass's signature.
            shape + "impl _ = Shape(Sq) { area = λ (it, extra: bool) => 1 };": (
                "type-mismatch"
            ),
            shape + "impl _ = Shape(Sq) { area = λ (_) i64 => 1 };": "type-mismatch",
            # A function's type parameter needs the instances the typeclass gives it.
            pick
            + "impl _ = Tr(S) { pick = λ [U: Type] (_: S, x: U) {_: Eq(U)} U => x };": (
                "type-mismatch"
            ),
            pick + "impl _ = Tr(S) { pick = λ [V: Type] (_: S, _: V) V => 1 };": (
                "type-mismatch"
            ),
            # Instances that fit one type overlap, once something asks for it.
            "Show = λ (T: Type) => struct { show: Π (it: T) Text };\n"
            'impl _ = Show(i32) { show = λ (_) => "int" };\n'
            'impl _ = λ [T: Type] => Show(T) { show = λ (_) => "any" };\n'
            "use = λ [T: Type] (x: T) {s: Show(T)} Text => s.show(x);\n"
            "using = λ () => use(1);": "overlapping-impls",
            "p = λ () i32 => 1;\np = λ () i32 => 2;": "duplicate-name",
            tr
            + "B = λ (T: Type) => struct { x: T };\n"
            + "impl _ = λ [T: Type] => Tr(B(T)) { f = λ (_) => 1 };\n"
            + "impl _ = Tr(B(i32)) { f = λ (_) => 2 };\n"
            + "use = λ [T: Type] (x: T) {s: Tr(T)} i32 => s.f(x);\n"
            + "using = λ () => use(B(i32) { x = 1 });": "overlapping-impls",
            "NoEq = struct {};\nderive(Eq)\nF = struct { f: NoEq };": (
                "missing-implementation"
            ),
        }
        for declarations, id_ in failures.items():
            with self.subTest(declarations=declarations):
                with self.assertRaises(UserError) as raised:
                    compile_text(main_program('print("x")', declarations))
                self.assertEqual(raised.exception.id, id_)
        # A field that an instance leaves out is not filled from that
        # instance: the one it builds on is missing, wherever it is written.
        missing = {
            "impl _ = Ord(Score) { lt = λ (a, b) => a.v < b.v };": "Eq(Score)",
            "impl by_value = Ord(Score) { lt = λ (a, b) => a.v < b.v };": "Eq(Score)",
            "Box = λ (T: Type) => struct { v: T };\n"
            "impl _ = λ [T: Type] {o: Ord(T)}=>"
            " Ord(Box(T)) { lt = λ (a, b) => a.v < b.v };": "Eq(Box(T))",
            "Both = λ (T: Type) => struct { impl ord: Ord(T) };\n"
            "impl _ = Ord(Score) { lt = λ (a, b) => a.v < b.v };\n"
            "impl _ = Both(Score) {};": "Eq(Score)",
        }
        for declarations, goal in missing.items():
            with self.subTest(declarations=declarations):
                with self.assertRaises(UserError) as raised:
                    compile_text(
                        main_program(
                            'print("x")', "Score = struct { v: i32 };\n" + declarations
                        )
                    )
                self.assertEqual(raised.exception.id, "missing-implementation")
                self.assertIn(f"no instance of {goal}", raised.exception.message)
        # One check of a generic body holds for every type: an instance
        # parameter gives its typeclass's functions and those of the
        # instances it holds.
        declarations = textwrap.dedent("""\
            Named = λ (T: Type) => struct { name: Π (it: T) Text };
            Loud = λ (T: Type) => struct { impl named: Named(T), shout: Π (it: T) Text };
            S = struct { n: i32 };
            impl _ = Named(S) { name = λ (_) => "s" };
            impl _ = Loud(S) { shout = λ (it) => fmt("{}!", name(it)) };
            name = λ [T: Type] (it: T) {n: Named(T)} Text => n.name(it);
            shout = λ [T: Type] (it: T) {l: Loud(T)} Text => l.shout(it);
            twice = λ [T: Type] (x: T) {l: Loud(T)} Text =>
              fmt("{}{}", shout(x), name(x));
            """)
        compile_text(main_program("show(twice(S { n = 1 }))", declarations))

    def test_operator_overloading(self) -> None:
        declarations = textwrap.dedent("""\
            derive(Eq)
            Vec2 = struct { x: i32, y: i32 };
            impl _ = Display(Vec2) { display = λ (it) => fmt("({}, {})", it.x, it.y) };
            impl _ = Add(Vec2, Vec2, Vec2) {
              add = λ (a, b) => Vec2 { x = a.x + b.x, y = a.y + b.y },
            };
            impl _ = Sub(Vec2, Vec2, Vec2) {
              sub = λ (a, b) => Vec2 { x = a.x - b.x, y = a.y - b.y },
            };
            impl _ = Mul(Vec2, Vec2, Vec2) {
              mul = λ (a, b) => Vec2 { x = a.x * b.x, y = a.y * b.y },
            };
            impl _ = Div(Vec2, Vec2, Vec2) {
              div = λ (a, b) => Vec2 { x = a.x / b.x, y = a.y / b.y },
            };
            impl _ = Rem(Vec2, Vec2, Vec2) {
              rem = λ (a, b) => Vec2 { x = a.x % b.x, y = a.y % b.y },
            };
            impl _ = Neg(Vec2, Vec2) { neg = λ (a) => Vec2 { x = -a.x, y = -a.y } };
            derive(Eq)
            Bits = struct { raw: u32 };
            impl _ = BitAnd(Bits, Bits, Bits) {
              bit_and = λ (a, b) => Bits { raw = a.raw & b.raw },
            };
            impl _ = BitOr(Bits, Bits, Bits) {
              bit_or = λ (a, b) => Bits { raw = a.raw | b.raw },
            };
            impl _ = BitXor(Bits, Bits, Bits) {
              bit_xor = λ (a, b) => Bits { raw = a.raw ^ b.raw },
            };
            impl _ = BitNot(Bits, Bits) { bit_not = λ (a) => Bits { raw = ~a.raw } };
            impl _ = Shl(Bits, Bits, Bits) {
              shl = λ (a, b) => Bits { raw = a.raw << b.raw },
            };
            impl _ = Shr(Bits, Bits, Bits) {
              shr = λ (a, b) => Bits { raw = a.raw >> b.raw },
            };
            Flag = struct { on: bool };
            impl _ = Not(Flag, Flag) { not = λ (a) => Flag { on = !a.on } };
            derive(Eq)
            Score = struct { value: i32 };
            impl _ = Ord(Score) { lt = λ (a, b) => a.value < b.value };
            add_twice = λ [T: Type] (a: T, b: T) {plus: Add(T, T, T)} T => a + b + b;
            clamp = λ [T: Type] (x: T, lo: T, hi: T) {o: Ord(T)} T =>
              if (x < lo) lo else if (x > hi) hi else x;
            sum_neg = λ (a: Vec2, b: Vec2) Vec2 => a + -b;
            """)
        body = textwrap.dedent("""\
            (
              a = Vec2 { x = 7, y = 9 };
              b = Vec2 { x = 2, y = 3 };
              bits = Bits { raw = 12 };
              show(a + b); show(a - b); show(a * b); show(a / b); show(a % b); show(-a);
              show(add_twice(a, b)); show(sum_neg(a, b)); show(a == b); show(a != b);
              show((bits & bits | bits ^ bits).raw); show((~bits).raw);
              show((bits << bits).raw); show((bits >> bits).raw);
              show((!Flag { on = true }).on);
              show(clamp(Score { value = 5 }, Score { value = 1 }, Score { value = 3 }).value);
              show(Score { value = 1 } <= Score { value = 2 })
            )""")
        names = [
            fn.name for fn in compile_text(main_program(body, declarations)).functions
        ]
        for operator in ("Add", "Sub", "Mul", "Div", "Rem"):
            self.assertIn(
                f"{operator}(Vec2, Vec2, Vec2).{operator.lower()}", names, operator
            )
        for instance in ("Neg(Vec2, Vec2).neg", "Not(Flag, Flag).not", "Eq(Vec2).eq"):
            self.assertIn(instance, names)
        # A missing instance is `missing-implementation`, whatever the operands.
        failures = {
            "(f = Flag { on = true }; _ = f + f; ())": "missing-implementation",
            "(f = Flag { on = true }; _ = -f; ())": "missing-implementation",
            "(a = Vec2 { x = 1, y = 2 }; _ = a + 1; ())": "missing-implementation",
            "(a = Vec2 { x = 1, y = 2 }; _ = a < a; ())": "missing-implementation",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body, declarations))
            self.assertEqual(raised.exception.id, id_)

    def test_mir_verifier(self) -> None:
        span_layout = mir.Layout(24, 8, None, rc=mir.RcSpan(0, 0))
        bool_layout = mir.Layout(1, 1, "i32", prim="bool")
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
                perceus.verify(mir.Program((fn,), (), vocab.build_config()))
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
                perceus.verify(mir.Program((callee, caller), (), vocab.build_config()))
            self.assertIn("use/drop of unowned local", str(raised.exception))

    def test_static_calls_infer_type_arguments(self) -> None:
        # `make_box(41)`: the square arguments of a function are inferred from
        # the arguments it is given, and from where its result goes.
        declarations = textwrap.dedent("""\
            Box = λ (T: Type) => struct { value: T };
            make_box = λ [T: Type] (value: T) Box(T) => Box(T) { value = value };
            get = λ [T: Type] (it: Box(T)) T => it.value;
            Tree = λ (T: Type) => enum { Leaf, Node { value: T } };
            leaf = λ [T: Type] () Tree(T) => Tree(T).Leaf;
            node = λ [T: Type] (value: T) Tree(T) => Tree(T).Node { value = value };
            value_or = λ [T: Type] (it: Tree(T), other: T) T =>
              match (it) {
                Tree(T).Leaf => other,
                Tree(T).Node { value } => value,
              };
            Shown = λ (T: Type) => struct { value: T };
            shown = λ [T: Type] (value: T) {_: Display(T)} Shown(T) =>
              Shown(T) { value = value };
            Pair = λ (A: Type, B: Type) => struct { a: A, b: B };
            swap = λ [A: Type, B: Type] (it: Pair(A, B)) Pair(B, A) =>
              Pair(B, A) { a = it.b, b = it.a };
            zero = λ [A: Type, B: Type] (a: A, b: B) Pair(A, B) => Pair(A, B) { a = a, b = b };
            Plain = struct {};
            """)
        body = (
            "(a = get(make_box(41)); b = value_or(node(1), 2); c = value_or(leaf(), 3);"
            " d = the(Tree(i32), leaf()); e = swap(zero(1, true)); f = shown(5); ())"
        )
        names = [
            fn.name for fn in compile_text(main_program(body, declarations)).functions
        ]
        for copy in (
            "make_box(i32)",
            "get(i32)",
            "node(i32)",
            "value_or(i32)",
            "leaf(i32)",
            "zero(i32, bool)",
            "swap(i32, bool)",
        ):
            self.assertIn(copy, names)
        failures = {
            # Nothing says what `T` is.
            "(_ = leaf(); ())": "cannot-infer",
            "(_ = shown(Plain {}); ())": "missing-implementation",
            "(_ = nope(1); ())": "missing-symbol",
            "(_ = get(1); ())": "type-mismatch",
            "(_ = get(); ())": "argument-count",
            "(_ = zero(1); ())": "argument-count",
        }
        for body, id_ in failures.items():
            with self.subTest(body=body), self.assertRaises(UserError) as raised:
                compile_text(main_program(body, declarations))
            self.assertEqual(raised.exception.id, id_)

    def test_typeclasses_with_several_parameters_and_the_orphan_rule(self) -> None:
        cls = (
            "C = λ (S: Type, T: Type) => struct { get: Π (it: S) T };\n"
            "get = λ [S: Type, T: Type] (it: S) {c: C(S, T)} T => c.get(it);\n"
        )
        two = (
            cls
            + "impl _ = C(i32, i32) { get = λ (_) => 1 };\n"
            + "impl _ = C(i32, bool) { get = λ (_) => true };\n"
        )
        cases = (
            # The result type picks the instance; without it, two fit.
            (two + "main2 = λ () => (x = get(1); ());", "overlapping-impls"),
            (
                cls
                + "impl _ = λ [T: Type] => C(i32, T) { get = λ (_) => trap() };\n"
                + "impl _ = C(i32, i32) { get = λ (_) => 1 };\n"
                + "main2 = λ () => (x = the(i32, get(1)); ());",
                "overlapping-impls",
            ),
            (
                cls + "impl _ = C(i32, i32, i32) { get = λ (_) => 1 };",
                "argument-count",
            ),
            (cls + "impl _ = C(i32) { get = λ (_) => 1 };", "argument-count"),
            (cls + "impl _ = C(i32, i32) { get = λ (_) => true };", "type-mismatch"),
        )
        for text, expected_id in cases:
            with self.subTest(expected_id=expected_id, text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(main_program("()", text))
                self.assertEqual(raised.exception.id, expected_id)
        # The result type does pick one.
        names = [
            fn.name
            for fn in compile_text(
                main_program("(x = the(bool, get(1)); ())", two)
            ).functions
        ]
        self.assertIn("C(i32, bool).get", names)
        self.assertNotIn("C(i32, i32).get", names)
        # A search that keeps asking for a bigger instance is cut off, and says so
        # rather than printing the ever larger type.
        with self.assertRaises(UserError) as depth_err:
            compile_text(
                main_program(
                    "()",
                    "R = λ (A: Type, B: Type) => struct { a: Phantom(A), b: Phantom(B) };\n"
                    "W = λ (T: Type) => struct { x: T };\n"
                    "impl _ = λ [A: Type, B: Type] {_: R(A, W(B))}=> R(A, B) { a = phantom, b = phantom };\n"
                    "need = λ [X: Type] (_: X) {_: R(X, i32)} => ();\n"
                    "main2 = λ () => need(1);",
                )
            )
        self.assertEqual(depth_err.exception.id, "bound-cycle")
        self.assertIn("does not end", depth_err.exception.message)

        # An anonymous instance is written in the module of its typeclass or of
        # a type it is for, so no two modules can offer the same one.
        foreign = textwrap.dedent("""\
            export { Foreign }
            Foreign = λ (S: Type, T: Type) => struct { tag: Π (it: S, x: T) i32 };
            """)
        ok_files = {
            "src/ext.volute": foreign,
            "app/main.volute": """\
                import { ext { Foreign } }
                Local = struct { n: i32 };
                impl _ = Foreign(i32, Local) { tag = λ (it, x) => it + x.n };
                tag = λ [S: Type, T: Type] (it: S, x: T) {f: Foreign(S, T)} i32 =>
                  f.tag(it, x);
                main = λ () => (_ = tag(1, Local { n = 2 }); ());
                """,
        }
        load_program(ok_files)
        # A typeclass that only names a local type is offered by the local module too.
        load_program(
            {
                "src/ext.volute": foreign,
                "app/main.volute": """\
                    import { ext { Foreign } }
                    Local = struct {};
                    impl _ = λ [T: Type] => Foreign(T, Local) { tag = λ (_, _) => 0 };
                    main = λ () => ();
                    """,
            }
        )
        bad_orphan_mains = (
            """
                import { ext { Foreign } }
                impl _ = Foreign(i32, i32) { tag = λ (_, _) => 0 };
                main = λ () => ();
            """,
            """
                import { ext { Foreign } }
                impl _ = λ [T: Type] => Foreign(Option(T), Option(T)) {
                  tag = λ (_, _) => 0,
                };
                main = λ () => ();
            """,
        )
        for bad_main in bad_orphan_mains:
            with self.subTest(bad_main=bad_main):
                with self.assertRaises(UserError) as raised:
                    load_program(
                        {"src/ext.volute": foreign, "app/main.volute": bad_main}
                    )
                self.assertEqual(raised.exception.id, "orphan-impl")
        # A named instance may be written anywhere, and is found where its name is in scope.
        named = """
            import { ext { Foreign } }
            impl named = Foreign(i32, i32) { tag = λ (_, _) => 0 };
            tag = λ [S: Type, T: Type] (it: S, x: T) {f: Foreign(S, T)} i32 =>
              f.tag(it, x);
            main = λ () => (_ = tag(1, 2); ());
        """
        load_program({"src/ext.volute": foreign, "app/main.volute": named})

    def test_prefix_cfg_selection_and_validation(self) -> None:
        host_os = vocab.host_os()
        host_arch = vocab.host_arch()
        other_os = "macos" if host_os != "macos" else "linux"
        other_arch = "aarch64" if host_arch != "aarch64" else "x86_64"
        declarations = textwrap.dedent(f"""\
            cfg(os = {host_os})
            derive(Eq)
            HostTag = struct {{ code: i32 }};

            cfg(os = {host_os}, arch = {host_arch})
            bits = λ () i32 => 64;

            cfg(os = {host_os}, arch = {other_arch})
            bits = λ () i32 => 32;

            cfg(os = {other_os})
            HostTag = struct {{ missing: NoSuchType }};

            cfg(os = {other_os})
            absent = λ () Text => include_str("does_not_exist.wgsl");

            cfg(os = {host_os}, arch = {host_arch})
            kind = λ () Text => "active64";

            cfg(os = {host_os}, arch = {other_arch})
            kind = λ () Text => "other_arch";

            cfg(os = {other_os})
            kind = extern Π () Text from "other_os_kind";
            """)
        prog = compile_text(
            main_program(
                "(t = HostTag { code = 7 }; _ = t == t; _ = bits(); _ = kind(); ())",
                declarations,
            )
        )
        src = llvm.emit(prog).ir
        self.assertNotIn("other_os_kind", src)
        self.assertNotIn("other_arch", src)
        self.assertIn("active64", src)

        # Cross-target triple selects the matching OS extern link name.
        cross_src = main_program(
            "(_ = kind(); ())",
            textwrap.dedent("""\
                cfg(os = linux)
                kind = extern Π () Text from "linux_kind";
                cfg(os = macos)
                kind = extern Π () Text from "macos_kind";
                cfg(os = windows)
                kind = extern Π () Text from "windows_kind";
                """),
        )
        mac_ir = llvm.emit(
            compile_text(cross_src, vocab.build_config("aarch64-apple-darwin"))
        ).ir
        self.assertIn('target triple = "aarch64-apple-darwin"', mac_ir)
        self.assertIn("macos_kind", mac_ir)
        self.assertNotIn("linux_kind", mac_ir)
        win_ir = llvm.emit(
            compile_text(cross_src, vocab.build_config("x86_64-w64-windows-gnu"))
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
                    main = λ () => ();
                """
            }
        )
        load_program(
            {
                "src/platform/only.volute": """
                    export { Handle }
                    Handle = struct { bad: DoesNotExist };
                """,
                "app/main.volute": f"""
                    import {{
                      cfg(os = {other_os})
                      platform.only {{ Handle }}
                    }}
                    main = λ () => ();
                """,
            }
        )

        # Invalid cfg predicates are rejected on declarations and imports.
        invalid_cases = (
            "cfg(host = native) S = struct {};\nmain = λ () => ();",
            "cfg(os = browser) S = struct {};\nmain = λ () => ();",
            "cfg(arch = wasm32) S = struct {};\nmain = λ () => ();",
            "cfg(os = linux) cfg(arch = bad) f = λ () => ();\nmain = λ () => ();",
            "import { cfg(os = bad) foo { Bar } }\nmain = λ () => ();",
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

    def test_static_values_and_value_parameters(self) -> None:
        # 1. Arithmetic on static values wraps at its width, as it does when the
        #    program runs, and a conversion drops the high bits.
        wrapped = {
            "255 + 1": "zero_len(0)",
            "u8(256)": "zero_len(0)",
            "the(u8, 0) - 1": "zero_len(255)",
            "200 + 100": "zero_len(44)",
            "1 << 8": "zero_len(1)",
        }
        for argument, copy in wrapped.items():
            with self.subTest(argument=argument):
                program = compile_text(
                    "zero_len = λ (n: u8) Arr(unit, usize(n)) => array.fill(usize(n), ());\n"
                    f"main = λ () => (s = zero_len({argument}); ());"
                )
                self.assertEqual([fn.name for fn in program.functions], ["main", copy])
        # 2. What cannot run while compiling is `not-comptime`: a trap, a
        #    division that traps, and the heap.
        not_comptime_cases = (
            "f = λ () usize => trap();\n"
            "main = λ () => (a = the(Arr(u8, f()), []); ());",
            "main = λ () => (a = the(Arr(i32, 4 / 0), []); ());",
            "f = λ (n: i8) Arr(unit, usize(n)) => [];\n"
            "main = λ () => (s = f(the(i8, -128) / -1); ());",
            "f = λ () usize => span.len(array.span([1, 2]));\n"
            "main = λ () => (a = the(Arr(i32, f()), []); ());",
        )
        for bad in not_comptime_cases:
            with self.subTest(not_comptime=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, "not-comptime")
        # A call that works out a count, with a block, a struct and a float inside.
        four = textwrap.dedent("""\
            Box = struct { x: usize };
            f = λ () usize => (b = Box { x = 4 }; _ = the(f64, 1.0 + 2.0); b.x);
            main = λ () => (a = the(Arr(i32, f()), [1, 2, 3, 4]); ());
            """)
        compile_text(four)
        # 3. Comptime cycles are detected cleanly.
        cycle_cases = (
            "f = λ (x: usize) usize => f(x);\n"
            "main = λ () => (a = the(Arr(i32, f(1)), []); ());",
            "a = λ (n: usize) usize => b(n);\n"
            "b = λ (n: usize) usize => a(n);\n"
            "main = λ () => (x = the(Arr(i32, a(1)), []); ());",
            "A = struct { xs: Arr(i32, n()) };\n"
            "n = λ () usize => (a = A { xs = [] }; 0);\n"
            "main = λ () => ();",
        )
        for bad in cycle_cases:
            with self.subTest(cycle=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, "comptime-cycle")
        # 4. Type vs value argument mismatches and unconstrained value parameters.
        buf = "Buf = λ (T: Type, n: usize) => struct { data: Arr(T, n) };\n"
        kind_cases = (
            (
                "type-mismatch",
                buf + "main = λ () => (b = Buf(i32, i32) { data = [] }; ());",
            ),
            (
                "type-mismatch",
                buf + "main = λ () => (b = Buf(3, 4) { data = [] }; ());",
            ),
            (
                "type-mismatch",
                "S = λ (n: i32) => struct { a: Arr(i32, n) };\nmain = λ () => ();",
            ),
            (
                "cannot-infer",
                "S = struct {};\nf = λ [_: usize] (x: S) S => x;\n"
                "main = λ () => (_ = f(S {}); ());",
            ),
            (
                "missing-implementation",
                "S = struct {};\n"
                "impl _ = λ [_: usize] => Eq(S) { eq = λ (_, _) => true };\n"
                "main = λ () => (_ = S {} == S {}; ());",
            ),
        )
        for err_id, bad in kind_cases:
            with self.subTest(kind=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, err_id)
        # A type may hold a count that follows from another: `n + 1`.
        program = compile_text(
            buf
            + "size = λ [T: Type, n: usize] (_: Buf(T, n)) usize => n;\n"
            + "main = λ () => (_ = size(Buf(i32, 2) { data = [1, 2] }); ());"
        )
        self.assertEqual(
            [fn.name for fn in program.functions], ["main", "size(i32, 2)"]
        )

    def test_index_operator(self) -> None:
        declarations = textwrap.dedent("""\
            PairMap = struct { k0: Text, v0: i32, has0: bool };
            empty = λ () PairMap => PairMap { k0 = "", v0 = 0, has0 = false };
            put = λ (_: PairMap, key: Text, value: i32) PairMap =>
              PairMap { k0 = key, v0 = value, has0 = true };

            impl _ = Index(PairMap, Text, Option(i32)) {
              index = λ (it, key) =>
                if (it.has0 and it.k0 == key)
                  Option(i32).Some { value = it.v0 }
                else
                  Option(i32).None,
            };

            read = λ [C: Type] (m: C, key: Text) {i: Index(C, Text, Option(i32))} i32 =>
              match (m[key]) {
                Option(i32).Some { value } => value,
                Option(i32).None => -1,
              };
            """)
        body = 'show(read(put(empty(), "a", 5), "a"))'
        names = [
            fn.name for fn in compile_text(main_program(body, declarations)).functions
        ]
        self.assertIn("Index(PairMap, Text, Option(i32)).index", names)
        with self.assertRaises(UserError) as raised:
            compile_text(main_program('(x = "a"[0]; ())', declarations))
        self.assertEqual(raised.exception.id, "missing-implementation")

    def test_builtin_generics_arc_span_and_ptr(self) -> None:
        program = compile_text(
            textwrap.dedent("""\
                pass_ptr = extern Π (p: Ptr(f32)) Ptr(f32) from "ffi_pass_ptr";

                inspect = λ (a: Arc(i64), s: Span(f32)) Ptr(f32) => (
                  _ = the(i64, arc.get(a));
                  _ = the(usize, span.len(s));
                  sub = span.subspan(s, 0, 1);
                  _ = the(f32, sub[0]);
                  pass_ptr(span.raw(sub))
                );

                main = λ () => (
                  a1 = arc.new(42);
                  a2 = arc.new(the(i64, 42));
                  a3 = the(Arc(i64), arc.new(42));
                  _ = the(bool, a2 == a3 and a3 == a3);
                  _ = the(Text, fmt("{}", a1));
                  s1 = span.alloc(4, the(f32, 1.0));
                  s2 = the(Span(f32), span.alloc(4, 1.0));
                  s5 = span.set(s2, 0, 2.0);
                  _ = the(bool, s1 == s2 and s2 == s5);
                  arr = the(Arr(f32, 2), [1.0, 2.0]);
                  s6 = the(Span(f32), array.span(arr));
                  _ = the(Ptr(f32), inspect(a2, s6));
                  _ = s1;
                  ()
                );
                """)
        )
        # `array.span(arr)` of an `Arr(f32, 2)` made a `Span(f32)`.
        main = next(fn for fn in program.functions if fn.name == "main")
        to_span = next(
            s for s in perceus.iter_stmts(main.body) if isinstance(s, mir.ArrayToSpan)
        )
        self.assertIsInstance(main.locals[to_span.dst].layout.rc, mir.RcSpan)
        # Built-in generic arity, kind, opacity, reserved-name and orphan checks.
        other_failures = (
            ("S = struct { a: Arc };", "type-mismatch"),
            ("S = struct { a: Arc(i32, bool) };", "argument-count"),
            ("S = struct { s: Span(3) };", "type-mismatch"),
            ("S = struct { p: Ptr };", "type-mismatch"),
            ("Arc = struct { x: i32 };", "duplicate-name"),
            ("Span = struct { x: i32 };", "duplicate-name"),
            ("Ptr = struct { x: i32 };", "duplicate-name"),
            ("f = λ (p: Ptr(i32)) => p.x;", "missing-field"),
            ("f = λ () => (_ = arc.bogus(1); ());", "missing-symbol"),
            ("f = λ () => (_ = arc.get(123); ());", "type-mismatch"),
            ("f = λ () => (_ = arc.get(); ());", "argument-count"),
            ("f = λ () => (_ = arc.eq(1, 2); ());", "missing-symbol"),
            (
                "Tag = λ (T: Type) => struct { tag: Π (it: T) i32 };\n"
                "impl _ = λ [T: Type] => Tag(Ptr(T)) { tag = λ (_) => 1 };\n"
                "tag = λ [T: Type] (it: T) {t: Tag(T)} i32 => t.tag(it);\n"
                "f = λ () => (_ = tag(); ());",
                "argument-count",
            ),
            (
                "Tag = λ (T: Type) => struct { tag: Π (it: T) i32 };\n"
                "impl _ = λ [T: Type] => Tag(Ptr(T)) { tag = λ (_) => 1 };\n"
                "tag = λ [T: Type] (it: T) {t: Tag(T)} i32 => t.tag(it);\n"
                "f = λ () => (_ = tag(123); ());",
                "missing-implementation",
            ),
            (
                "f = λ (a: Arc(i32)) => match (a) { Arc { x } => () };",
                "pattern-mismatch",
            ),
            (
                "f = λ (a: Arc(i32)) => match (a) { Arc.Some => () };",
                "pattern-mismatch",
            ),
            ("S = struct {};\nimpl _ = Arc(S) {};", "not-a-struct"),
            ("f = λ () => (_ = Arc { x = 1 }; ());", "type-mismatch"),
            ("f = λ () => (_ = Arc.Some; ());", "missing-field"),
            (
                "impl _ = Eq(Arc(i32)) { eq = λ (_, _) => true };",
                "orphan-impl",
            ),
            (
                "impl _ = Eq(Span(i32)) { eq = λ (_, _) => true };",
                "orphan-impl",
            ),
            (
                "impl _ = Eq(Ptr(i32)) { eq = λ (_, _) => true };",
                "orphan-impl",
            ),
            # Only what is known while compiling is a count: the heap is not.
            (
                "f = λ () usize => span.len(array.span([1, 2]));\n"
                "g = λ () => (a = the(Arr(i32, f()), []); ());",
                "not-comptime",
            ),
        )
        for bad, err_id in other_failures:
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                elaborate_text(bad + "\nmain = λ () => ();")
            self.assertEqual(raised.exception.id, err_id)
        # An instance of a local typeclass for `Ptr(T)`, and `Ptr(T)` inside structs
        # and `Option(Ptr(T))`, lower cleanly through MIR and C.
        ptr_prog = compile_text(
            textwrap.dedent("""\
                Tag = λ (T: Type) => struct { tag: Π (it: T) i32 };
                impl _ = λ [T: Type] => Tag(Ptr(T)) { tag = λ (_) => 7 };
                tag = λ [T: Type] (it: T) {t: Tag(T)} i32 => t.tag(it);

                Wrap = struct { p: Ptr(f32), opt: Option(Ptr(f32)) };

                make_ptr = extern Π () Ptr(f32) from "ffi_make_ptr";
                take_ptr = extern Π (p: Ptr(f32)) unit from "ffi_take_ptr";

                main = λ () => (
                  p = make_ptr();
                  _ = tag(p);
                  w = Wrap { p = p, opt = Option(Ptr(f32)).Some { value = p } };
                  take_ptr(w.p);
                  match (w.opt) {
                    Option(Ptr(f32)).Some { value } => take_ptr(value),
                    Option(Ptr(f32)).None => (),
                  }
                );
                """)
        )
        ptr_ir = llvm.emit(ptr_prog).ir
        self.assertIn('declare ptr @"ffi_make_ptr"()', ptr_ir)
        self.assertIn('declare void @"ffi_take_ptr"(ptr', ptr_ir)
        self.assertIn("store ptr", ptr_ir)
        self.assertIn("load ptr", ptr_ir)

    def test_option_and_result_are_what_the_runtime_header_says(self) -> None:
        # `VOLUTE_OPTION` and `VOLUTE_RESULT` in volute_runtime.h are these
        # layouts: a tag of four bytes, and then each case's fields where a C
        # struct that began with that tag would have them.
        program = tir.specialize(
            elaborate_text(
                textwrap.dedent("""\
                    H = extern struct;
                    Reading = enum { Taken { at: u64, level: u8 } };
                    probe = λ (
                      narrow: Option(i32),
                      wide: Option(u64),
                      text: Option(Text),
                      mixed: Result(i32, Text),
                      handle: Result(H, i32),
                      nothing: Result(unit, i32),
                      pointer: Option(H),
                      alone: Reading,
                    ) => (
                      _ = narrow;
                      _ = wide;
                      _ = text;
                      _ = mixed;
                      _ = handle;
                      _ = nothing;
                      _ = pointer;
                      _ = alone;
                      ()
                    );
                    main = λ () => probe(trap(), trap(), trap(), trap(), trap(), trap(), trap(), trap());
                    """)
            )
        )
        lowerer = mir.Lowerer(program)
        probe = next(fn for fn in program.functions if fn.name == "probe")
        layouts = {param.name: lowerer.layout_of(param.type) for param in probe.params}
        described = {
            name: (layout.size, layout.align, layout.tag_size, layout.case_offsets)
            for name, layout in layouts.items()
        }
        self.assertEqual(
            described,
            {
                "narrow": (8, 4, 4, ((), (4,))),
                "wide": (16, 8, 4, ((), (8,))),
                "text": (32, 8, 4, ((), (8,))),
                "mixed": (32, 8, 4, ((4,), (8,))),
                "handle": (16, 8, 4, ((8,), (4,))),
                "nothing": (8, 4, 4, ((4,), (4,))),
                # An `Option` of one counted pointer is that pointer.
                "pointer": (8, 8, 0, ((), (0,))),
                # An enum of one case has no tag: it is a struct of its fields.
                "alone": (16, 8, 0, ((0, 8),)),
            },
        )
        self.assertEqual(layouts["pointer"].scalar, "ptr")

    def test_natural_c_alignment_layouts(self) -> None:
        program = tir.specialize(
            elaborate_text(
                textwrap.dedent("""\
                    Empty = struct {};
                    Padded = struct { a: u8, b: i64 };
                    Trailing = struct { a: i64, b: u8 };
                    Mixed = struct { a: u8, b: i16, c: u8 };
                    Inner = struct { x: i32, y: u8 };
                    Nested = struct { a: u8, inner: Inner };
                    Single = enum { Only { a: u8, b: i64 } };
                    Dir = enum { North, South };
                    Tagged = enum { Small { a: u8 }, Big { b: i64 } };
                    MixedEnum = enum { Wide { a: u8, b: i64 }, Narrow { c: i32 } };
                    List = λ (T: Type) => enum { Nil, Cons { head: T, tail: Arc(List(T)) } };

                    probe = λ (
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
                      arr: Arr(Trailing, 3),
                      empty_arr: Arr(i64, 0),
                      unit_arr: Arr(unit, 3),
                      arc: Arc(i64),
                      sp: Span(i64),
                      ptr: Ptr(i64),
                      lst: List(i32),
                    ) => (
                      _ = e; _ = p; _ = t; _ = m; _ = i; _ = n; _ = sg; _ = dr;
                      _ = tg; _ = me; _ = arr; _ = empty_arr; _ = unit_arr;
                      _ = arc; _ = sp; _ = ptr; _ = lst;
                    );

                    main = λ () => probe(
                      trap(), trap(), trap(), trap(), trap(), trap(), trap(), trap(), trap(),
                      trap(), trap(), trap(), trap(), trap(), trap(), trap(), trap(),
                    );
                    """)
            )
        )
        lowerer = mir.Lowerer(program)
        probe = next(fn for fn in program.functions if fn.name == "probe")
        tys = {param.name: param.type for param in probe.params}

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
                "Cycle = struct { next: Cycle };\n"
                "f = λ (_: Cycle) => ();\n"
                "main = λ () => f(trap());"
            )
        self.assertEqual(raised.exception.id, "infinite-size")
        self.assertIn("Arc(Cycle)", raised.exception.message)

    def test_llvm_tailcc_and_host_ref_ffi(self) -> None:
        # Internal functions use `tailcc`; exported `volute_main` and an extern use `ccc`.
        prog = compile_text(
            textwrap.dedent("""\
                add1 = λ (x: i32) i32 => x + 1;
                main = λ () i32 => add1(41);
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
                    Chain = enum { End, Link { rest: Arc(Chain) } };

                    down = λ (n: i32, chain: Arc(Chain)) i32 =>
                      if (n == 0)
                        0
                      else
                        down(n - 1, arc.new(Chain.Link { rest = chain }));

                    main = λ () i32 => down(3, arc.new(Chain.End));
                    """)
            )
        ).ir
        self.assertIn("musttail call tailcc i32", tail_ir)
        self.assertIn("musttail call tailcc void", tail_ir)
        self.assertNotIn(" tail call ", tail_ir)

        # On Win64, a mutual tail-call cycle pads narrower members so both stay
        # `musttail`, while an acyclic call to a wider (> 4 slots) callee drops
        # `musttail` because Win64 SEH prologues cannot shift the return slot.
        win64 = vocab.build_config("x86_64-w64-windows-gnu")
        win64_tail_ir = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                    even = λ (n: i64, buf: Span(i64)) i64 =>
                      if (n == 0) buf[0] else odd(n - 1, buf, 1, 2);

                    odd = λ (n: i64, buf: Span(i64), a: i64, b: i64) i64 =>
                      if (n == 0) a + b else even(n - 1, buf);

                    entry = λ (n: i64) i64 => odd(n, span.alloc(1, the(i64, 0)), 1, 2);

                    main = λ () i64 => entry(4);
                    """),
                win64,
            )
        ).ir
        even_ir = win64_tail_ir.split('define internal tailcc i64 @"volute_even"')[
            1
        ].split("\n}\n")[0]
        entry_ir = win64_tail_ir.split('define internal tailcc i64 @"volute_entry"')[
            1
        ].split("\n}\n")[0]
        self.assertIn('musttail call tailcc i64 @"volute_odd"', even_ir)
        self.assertIn('notail call tailcc i64 @"volute_odd"', entry_ir)

        # `extern struct` (`VoluteHostRef`) and `Option(ExternStruct)` round-trip via `_ffi.c`.
        ffi_prog = compile_text(
            textwrap.dedent("""\
                Handle = extern struct;
                open = extern Π (id: i32) Handle from "host_open";
                maybe_open = extern Π (id: i32) Option(Handle) from "host_maybe_open";
                read = extern Π (it: Handle) i32 from "host_read";
                probe = extern Π (h: Option(Handle)) i32 from "host_probe";

                main = λ () i32 => (
                  h = open(10);
                  a = maybe_open(20);
                  b = maybe_open(0);
                  read(h) + probe(a) + probe(b)
                );
                """)
        )
        ffi_unit = llvm.emit(ffi_prog)
        self.assertIn("VoluteHostRef *out", ffi_unit.ffi)
        self.assertIn("host_open(", ffi_unit.ffi)
        self.assertIn("host_maybe_open(", ffi_unit.ffi)
        # Duplicate/colliding/reserved extern link names are `extern-signature` errors at the extern,
        # while compatible `Handle` + `Option(Handle)` share one `_ffi.c` wrapper.
        dedup_unit = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                    Handle = extern struct;
                    open = extern Π (id: i32) Handle from "same_open";
                    try_open = extern Π (id: i32) Option(Handle) from "same_open";
                    main = λ () => (
                      _ = open(1);
                      _ = try_open(2);
                      ()
                    );
                    """)
            )
        )
        self.assertEqual(dedup_unit.ffi.count("void volute_ffi_"), 2)  # proto + def
        self.assertNotIn("volute_ffi_1", dedup_unit.ffi)

        bad_externs = (
            'f = extern Π (x: i32) unit from "dup";\n'
            'g = extern Π (x: i64) unit from "dup";\n'
            "main = λ () => (f(1); g(1));",
            "H = extern struct;\n"
            'f = extern Π () H from "dup";\n'
            'g = extern Π () i32 from "dup";\n'
            "main = λ () => (_ = f(); _ = g(); ());",
            "H = extern struct;\n"
            'f = extern Π (x: i32) H from "dup";\n'
            'g = extern Π (x: i64) H from "dup";\n'
            "main = λ () => (_ = f(1); _ = g(1); ());",
            'f = extern Π () unit from "return";\nmain = λ () => f();',
            'f = extern Π () unit from "volute_main";\nmain = λ () => f();',
            'f = extern Π () unit from "volute_ffi_0";\nmain = λ () => f();',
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
                    call = extern Π () unit from "volute_bar";
                    bar = λ () => call();
                    main = λ () => bar();
                    """)
            )
        )
        self.assertIn('declare void @"volute_bar"()', collide_unit.ir)
        self.assertIn('define internal tailcc void @"volute_bar_1"()', collide_unit.ir)

        # `returns_never` functions and calls terminate blocks with `unreachable` (no `ret void`).
        never_unit = llvm.emit(
            compile_text(
                textwrap.dedent("""\
                    die = extern Π () never from "host_die";
                    S = struct { x: i32 };
                    wrap = λ () never => die();
                    pick = λ (c: bool) S => if (c) wrap() else S { x = 1 };
                    main = λ () S => pick(false);
                    """)
            )
        )
        self.assertIn("unreachable", never_unit.ir)
        self.assertIn("volute_main_result", never_unit.header)

    def test_stack_arguments_end_at_a_multiple_of_16_bytes(self) -> None:
        # A `tailcc` function pops its stack arguments rounded up to 16 bytes
        # and may write all of that, and on AArch64 an ordinary call reserves
        # only what they take. Arguments that do not fit eight registers
        # therefore end with an `i128`, which the stack has at a multiple of 16.
        program = textwrap.dedent("""\
            Wide = struct { a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, h: u64, i: u64 };
            seed = extern Π () {IO} u64 from "host_seed";
            ends = λ (it: Wide) {IO} u64 => it.a + it.i + seed();
            both = λ (a: u64, b: u64) {IO} u64 => a + b + seed();
            main = λ () {IO} u64 => (
              n = seed();
              both(ends(Wide { a = n, b = n, c = n, d = n, e = n, f = n, g = n, h = n, i = n }), n)
            );
            """)
        unit = llvm.emit(
            compile_text(program, vocab.build_config("aarch64-unknown-linux-gnu"))
        )
        defined: dict[str, str] = dict(
            re.findall(
                r'define internal tailcc i64 @"volute_(ends|both)"\(([^)]*)\)', unit.ir
            )
        )
        self.assertRegex(defined["ends"], r'^\[9 x i64\] %"[^"]+", i128 %"[^"]+"$')
        self.assertNotIn("i128", defined["both"])
        self.assertRegex(
            unit.ir,
            r'call tailcc i64 @"volute_ends"\(\[9 x i64\] %"[^"]+", i128 undef\)',
        )
        # Only AArch64 needs it.
        elsewhere = llvm.emit(
            compile_text(program, vocab.build_config("x86_64-unknown-linux-gnu"))
        )
        self.assertNotIn("i128 undef", elsewhere.ir)

    def test_entry_result_has_a_drop_for_its_c_caller(self) -> None:
        def unit_of(result: str, value: str) -> llvm.Unit:
            return llvm.emit(compile_text(f"main = λ () {result} => {value};\n"))

        # An aggregate is written through a pointer and let go of through one.
        text = unit_of("Result(Text, i32)", 'Result(Text, i32).Ok { value = "made" }')
        self.assertIn("void volute_main(volute_main_result *out);", text.header)
        self.assertIn(
            "void volute_main_result_drop(volute_main_result * result);", text.header
        )
        self.assertIn('define void @"volute_main_result_drop"(ptr', text.ir)
        # A reference is returned, and its drop takes it.
        counted = unit_of("Arc(i32)", "arc.new(1)")
        self.assertIn("void * volute_main(void);", counted.header)
        self.assertIn("void volute_main_result_drop(void * result);", counted.header)
        # A number is nobody's to let go of.
        number = unit_of("i32", "1")
        self.assertNotIn("volute_main_result_drop", number.header)
        self.assertNotIn("volute_main_result_drop", number.ir)

    def test_perceus_arc_span_cow_and_drop(self) -> None:
        # `span.raw` keeps its backing `Span(T)` alive across `Ptr(T)` uses
        # (both straight-line and merged across `if` branches, and when `s` is
        # simultaneously passed by value alongside `span.raw(s)`).
        raw_lifetime = textwrap.dedent("""\
            make = λ (n: i32) Span(i32) =>
              span.set(span.set(span.alloc(3, n), 1, n + 10), 2, n + 20);
            both = λ (p: Ptr(i32), s: Span(i32)) i32 => (
              _ = p;
              s[0] + s[1] + s[2]
            );
            use_ptr = λ (p: Ptr(Text)) {IO} => (
              _ = p;
              print("used\\n")
            );
            branch_raw = λ (cond: bool) {IO} => (
              s1 = array.span([fmt("a{}", 1)]);
              s2 = array.span([fmt("b{}", 2)]);
              p = if (cond) span.raw(s1) else span.raw(s2);
              use_ptr(p)
            );
            """)
        raw_program = main_program(
            "(s = make(5); show(both(span.raw(s), s)); branch_raw(true))",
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
        # 1. Nullable-pointer optimization (`Option(Arc(T))`, `Option(Cont(T))`,
        #    and custom non-empty-first 2-case enum = 8-byte scalar `"ptr"`).
        nullable_decls = textwrap.dedent("""\
            Maybe = enum { Just { value: Arc(i64) }, Empty };

            PairOpt = struct { opt: Option(Arc(i64)), n: i64 };
            PairMaybe = struct { m: Maybe, n: i64 };

            touch = λ (
              a: Option(Arc(i64)),
              b: PairOpt,
              c: PairMaybe,
              d: Option(Cont(i32)),
            ) i64 => (
              x = the(
                i64,
                match (a) {
                  Option(Arc(i64)).None => 0,
                  Option(Arc(i64)).Some { value } => arc.get(value),
                },
              );
              y = the(
                i64,
                match (b.opt) {
                  Option(Arc(i64)).None => 0,
                  Option(Arc(i64)).Some { value } => arc.get(value),
                },
              );
              z = the(
                i64,
                match (c.m) {
                  Maybe.Empty => 0,
                  Maybe.Just { value } => arc.get(value),
                },
              );
              _ = d;
              x + y + z + b.n + c.n
            );
            """)
        nullable_prog = compile_text(
            main_program(
                "(a = the(Option(Arc(i64)), Option(Arc(i64)).Some { value = arc.new(10) });"
                " b = PairOpt { opt = a, n = 2 };"
                " c = PairMaybe { m = Maybe.Just { value = arc.new(30) }, n = 3 };"
                " d = the(Option(Cont(i32)), Option(Cont(i32)).None);"
                " show(touch(a, b, c, d)))",
                nullable_decls,
            )
        )
        touch_fn = next(f for f in nullable_prog.functions if f.name == "touch")
        p_layouts = [touch_fn.locals[pid].layout for pid in touch_fn.param_locals]
        # `Option(Arc(i64))` is 8-byte scalar ptr with null_tag=0.
        self.assertEqual(
            (p_layouts[0].size, p_layouts[0].align, p_layouts[0].scalar), (8, 8, "ptr")
        )
        self.assertEqual(p_layouts[0].nullable_null_tag, 0)
        # `{ opt: Option(Arc(i64)), n: i64 }` is 16 bytes (not 24!).
        self.assertEqual((p_layouts[1].size, p_layouts[1].align), (16, 8))
        # `{ m: Maybe, n: i64 }` is 16 bytes (non-empty-first enum also 8 bytes!).
        self.assertEqual((p_layouts[2].size, p_layouts[2].align), (16, 8))
        # `Option(Cont(i32))` is 8-byte scalar ptr.
        self.assertEqual(
            (p_layouts[3].size, p_layouts[3].align, p_layouts[3].scalar), (8, 8, "ptr")
        )

        # 2. Static immortal `ConstArc`, `DropReuse` in-place reuse (unique & shared),
        #    and O(1)-stack box-last-field TRMC (`lmap`, `lfilter`, `lappend`, mutual TRMC) at `-O0`.
        trmc_decls = textwrap.dedent("""\
            List = enum { Nil, Cons { head: i64, tail: Arc(List) } };

            Tree = enum { Leaf { v: i64 }, Node { left: Arc(Tree), right: Arc(Tree) } };

            build = λ (n: i64, acc: Arc(List)) Arc(List) =>
              if (n <= 0)
                acc
              else
                build(n - 1, arc.new(List.Cons { head = n, tail = acc }));

            lmap = λ (xs: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { head, tail } =>
                  arc.new(List.Cons { head = head + 1, tail = lmap(tail) }),
              };

            lfilter = λ (xs: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { head, tail } =>
                  if (head % 2 == 0)
                    arc.new(List.Cons { head = head, tail = lfilter(tail) })
                  else
                    lfilter(tail),
              };

            lappend = λ (xs: Arc(List), ys: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => ys,
                List.Cons { head, tail } =>
                  arc.new(List.Cons { head = head, tail = lappend(tail, ys) }),
              };

            even_map = λ (xs: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { head, tail } =>
                  arc.new(List.Cons { head = head + 1, tail = odd_map(tail) }),
              };

            odd_map = λ (xs: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { head, tail } =>
                  arc.new(List.Cons { head = head + 2, tail = even_map(tail) }),
              };

            lsum = λ (xs: Arc(List), acc: i64) i64 =>
              match (arc.get(xs)) {
                List.Nil => acc,
                List.Cons { head, tail } => lsum(tail, acc + head),
              };

            inc_tree = λ (t: Arc(Tree)) Arc(Tree) =>
              match (arc.get(t)) {
                Tree.Leaf { v } => arc.new(Tree.Leaf { v = v + 1 }),
                Tree.Node { left, right } =>
                  arc.new(Tree.Node { left = inc_tree(left), right = inc_tree(right) }),
              };

            sum_tree = λ (t: Arc(Tree)) i64 =>
              match (arc.get(t)) {
                Tree.Leaf { v } => v,
                Tree.Node { left, right } => sum_tree(left) + sum_tree(right),
              };
            """)
        trmc_body = textwrap.dedent("""\
            (
              nil = arc.new(List.Nil);
              _ = arc.get(nil);
              xs = build(1000000, nil);
              mapped = lmap(xs);
              filtered = lfilter(mapped);
              s1 = lsum(filtered, 0);
              a = build(250000, arc.new(List.Nil));
              b = build(250000, arc.new(List.Nil));
              s2 = lsum(even_map(lappend(a, b)), 0);
              sh = build(10, arc.new(List.Nil));
              sh2 = lmap(sh);
              s3 = lsum(sh, 0) + lsum(sh2, 0);
              t = arc.new(
                Tree.Node {
                  left = arc.new(Tree.Leaf { v = 3 }),
                  right = arc.new(Tree.Leaf { v = 4 }),
                },
              );
              t_shared = inc_tree(t);
              t_uniq = inc_tree(t_shared);
              s4 = sum_tree(t) + sum_tree(t_uniq);
              print(fmt("{} {} {} {}\\n", s1, s2, s3, s4))
            )""")
        trmc_prog = compile_text(main_program(trmc_body, trmc_decls))
        by_name = {f.name: f for f in trmc_prog.functions}
        # Immortal `ConstArc` emitted for `arc.new(List.Nil)`.
        self.assertTrue(
            any(
                isinstance(s, mir.ConstArc)
                for s in perceus.iter_stmts(by_name["main"].body)
            )
        )
        # TRMC `$into` variants generated with `WriteArcHole(..., reuse=...)` + `TailCall`.
        for fn_name in (
            "lmap$into",
            "lfilter$into",
            "lappend$into",
            "even_map$into",
            "odd_map$into",
        ):
            self.assertIn(fn_name, by_name)
            stmts = list(perceus.iter_stmts(by_name[fn_name].body))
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
        inc_stmts = list(perceus.iter_stmts(by_name["inc_tree$into"].body))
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
        self.assertEqual(by_name["lmap"].borrowed_params, ())
        self.assertEqual(by_name["lsum"].borrowed_params, ())

        # 3. TCO-preserving borrowed parameters: zero `Retain` at call sites & `TailCall` preserved,
        #    plus mixed borrowed + owned same-variable call.
        borrow_decls = textwrap.dedent("""\
            sum_at = λ (s: Span(i64), i: usize, acc: i64) i64 =>
              if (i >= span.len(s)) acc else sum_at(s, i + 1, acc + s[i]);

            mix = λ (borrowed: Span(i64), owned: Span(i64)) i64 => (
              updated = span.set(owned, 0, 99);
              borrowed[0] + updated[0]
            );
            """)
        borrow_body = (
            "(arr = the(Arr(i64, 4), [1, 2, 3, 4]);"
            " s = array.span(arr);"
            " r = sum_at(s, 0, 0) + sum_at(s, 0, 0);"
            " m = mix(s, s);"
            " show(r + m))"
        )
        borrow_prog = compile_text(main_program(borrow_body, borrow_decls))
        b_fns = {f.name: f for f in borrow_prog.functions}
        sum_fn = b_fns["sum_at"]
        mix_fn = b_fns["mix"]
        self.assertEqual(sum_fn.borrowed_params, (sum_fn.param_locals[0],))
        self.assertTrue(
            any(isinstance(s, mir.TailCall) for s in perceus.iter_stmts(sum_fn.body))
        )
        self.assertEqual(mix_fn.borrowed_params, (mix_fn.param_locals[0],))
        # Calling `sum_at(s, ...)` twice retains nothing; only `mix(s, s)` retains, once.
        main_retains = [
            s
            for s in perceus.iter_stmts(b_fns["main"].body)
            if isinstance(s, mir.Retain)
        ]
        self.assertEqual(len(main_retains), 1)

    def test_codebase_review_regressions(self) -> None:
        # 1. Unused named parameters raise `unused-parameter`; `_`, `_ = p;`, and
        #    `Phantom(p)` satisfy the check.
        with self.assertRaises(UserError) as raised:
            elaborate_text("f = λ (x: i32, y: i32) i32 => x;\nmain = λ () => ();")
        self.assertEqual(raised.exception.id, "unused-parameter")

        compile_text(
            textwrap.dedent("""\
                Tagged = λ (T: Type) => struct { raw: i32, tag: Phantom(T) };
                Sized = λ (n: usize) => struct { raw: i32, tag: Phantom(n) };
                f = λ (_: i32, y: i32) i32 => (_ = y; 1);
                main = λ () => (
                  a = Tagged(i32) { raw = f(1, 2), tag = phantom };
                  b = Sized(3) { raw = a.raw, tag = phantom };
                  _ = b.tag == b.tag;
                  ()
                );
                """)
        )

        # 2. `Box(Box(Type))` is static-only; `Meta` occurs check and type-fit checks.
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                "Box = λ (T: Type) => struct { value: T };\n"
                "main = λ () Box(Box(Type)) => Box(Box(Type)) { value = Box(Type) { value = i32 } };"
            )
        self.assertEqual(raised.exception.id, "invalid-entry")

        with self.assertRaises(UserError) as raised:
            elaborate_text(
                "bad = λ [T: Type] (x: T, y: Option(T)) => if (true) x else y;\n"
                "main = λ () => ();"
            )
        self.assertEqual(raised.exception.id, "type-mismatch")

        # 3. `Matcher` unit/bool checks, duplicate field rejection, exhaustive empty enum.
        for bad, expected_id in (
            ("main = λ () => match (1) { () => 1 };", "pattern-mismatch"),
            ("main = λ () => match (1) { true => 1, _ => 2 };", "pattern-mismatch"),
            (
                "P = struct { x: i32, y: i32 };\n"
                "f = λ (p: P) i32 => match (p) { P { x = a, x = b } => a + b };\n"
                "main = λ () => ();",
                "duplicate-name",
            ),
        ):
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                elaborate_text(bad)
            self.assertEqual(raised.exception.id, expected_id)

        compile_text(
            "Empty = enum {};\n"
            "absurd = λ (e: Empty) i32 => match (e) {};\n"
            "main = λ () => (_ = absurd; ());"
        )

        # 4. Orphan bypass via `impl` field and non-struct anonymous `impl` rejected.
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "app/main.volute": textwrap.dedent("""\
                        Wrap = struct { impl eq: Eq(i32) };
                        impl _ = Wrap { eq = Eq(i32) { eq = λ (_, _) => false } };
                        main = λ () => ();
                        """)
                }
            )
        self.assertEqual(raised.exception.id, "orphan-impl")

        with self.assertRaises(UserError) as raised:
            load_program({"app/main.volute": "impl _ = 42;\nmain = λ () => ();"})
        self.assertEqual(raised.exception.id, "orphan-impl")

        # 5. Deep nested `Eq(Option^20(i32))` does not hit exponential search blowup.
        nested_opt = "Option(" * 20 + "i32" + ")" * 20
        elaborate_text(
            f"eq_deep = λ (a: {nested_opt}, b: {nested_opt}) bool => a == b;\n"
            "main = λ () => ();"
        )

        # 6. `main = trap` (`invalid-entry`), static trap in field decl, `array.fill` cap,
        #    and extern ABI rejections.
        for bad, expected_id in (
            ("main = trap;", "invalid-entry"),
            (
                "S = struct { a: Arr(i32, 1 / 0) };\nmain = λ () => (_ = S; ());",
                "not-comptime",
            ),
            (
                "main = λ () => (_ = array.fill(10000000000, 0); ());",
                "array-too-long",
            ),
            (
                'f = extern Π () Arr(i64, 10000000000000000000) from "f";\n'
                "main = λ () => (_ = f(); ());",
                "array-too-long",
            ),
            (
                'f = extern Π (x: Arc(i32)) unit from "f";\nmain = λ () => f(arc.new(1));',
                "extern-signature",
            ),
            (
                "main = λ () => (_ = the(u8, -0); ());",
                "missing-implementation",
            ),
        ):
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                compile_text(bad)
            self.assertEqual(raised.exception.id, expected_id)

        # 7. `never`-returning tail-recursive function gets `TailCall` + `noreturn`,
        #    and LLVM IR uses atomic RC, target datalayout, stack probes, and `inbounds`.
        never_prog = compile_text(
            textwrap.dedent("""\
                spin = λ (n: i64, box: Arc(i64)) never =>
                  spin(n + arc.get(box), arc.new(n));

                main = λ () => (
                  a = arc.new(the(i64, 1));
                  b = a;
                  if (a == b) spin(0, a) else ()
                );
                """)
        )
        by_name = {f.name: f for f in never_prog.functions}
        self.assertTrue(
            any(
                isinstance(s, mir.TailCall)
                for s in perceus.iter_stmts(by_name["spin"].body)
            )
        )
        ir_text = llvm.emit(never_prog).ir
        self.assertIn("target datalayout = ", ir_text)
        self.assertIn("atomicrmw add ptr", ir_text)
        self.assertIn("atomicrmw sub ptr", ir_text)
        self.assertIn("fence acquire", ir_text)
        self.assertIn("load atomic i64", ir_text)
        self.assertIn("getelementptr inbounds", ir_text)
        self.assertIn("noreturn", ir_text)
        self.assertIn("nounwind", ir_text)
        if never_prog.config.os != "windows":
            self.assertIn('"probe-stack"="inline-asm"', ir_text)

        # 8. `fuzz.program` generates valid programs that compile and verify cleanly.
        decls, body, _expected = fuzz.program(seed=42, count=12)
        compile_text(main_program(body, decls))

    def test_unified_implicits_and_effects(self) -> None:
        header = textwrap.dedent("""\
            Log = struct { write: Π (message: Text) unit };
            Clock = struct { now: Π () i32 };
            Read = λ (n: usize) => struct { read: Π () Arr(u8, n) };
            BoxFn = struct { inner: Π () unit };
            Wrap = struct { b: BoxFn };
            """)
        negative_cases = (
            # Second-class context bindings cannot be returned, passed, or stored.
            (
                "steal = λ () {log: Log} Log => log;\nmain = λ () => ();",
                "context-escape",
            ),
            (
                "hide = λ (_: Log) unit => ();\n"
                "f = λ () {log: Log} unit => hide(log);\n"
                "main = λ () => ();",
                "context-escape",
            ),
            (
                "f = λ () Log => (\n"
                "  impl log = Log { write = λ (_) => () };\n"
                "  log\n"
                ");\n"
                "main = λ () => ();",
                "context-escape",
            ),
            # Taking an operation field as a value preserves `{Log}` in its type.
            (
                "pick = λ () {log: Log} Π (s: Text) unit => log.write;\n"
                "main = λ () => ();",
                "type-mismatch",
            ),
            # Reading a non-function field that holds a function is rejected.
            (
                "leak = λ () {w: Wrap} BoxFn => w.b;\nmain = λ () => ();",
                "context-escape",
            ),
            # Closures never capture local `impl` handlers.
            (
                'greet = λ () {Log} unit => write("hi");\n'
                "escape = λ () Π () unit => (\n"
                "  impl _ = Log { write = λ (_) => () };\n"
                "  λ () => greet()\n"
                ");\n"
                "main = λ () => ();",
                "missing-implementation",
            ),
            # Ordinary struct construction does NOT close over outer `{IO}`.
            (
                "bad = λ () {IO} Log => Log { write = print };\nmain = λ () => ();",
                "type-mismatch",
            ),
            # `IO` is unconstructible.
            ("main = λ () => (impl _ = IO {}; ());", "not-a-struct"),
            # Ambiguous unqualified operation across two context capabilities.
            (
                "f = λ () {Read(4), Read(8)} => (_ = read(); ());\nmain = λ () => ();",
                "ambiguous-field",
            ),
            # `main` accepts only `()` or `() {IO}`.
            ("main = λ () {Log} unit => ();", "invalid-entry"),
            # `extern` accepts at most `{IO}`.
            (
                'ext = extern Π () {Log} unit from "ext";\nmain = λ () => ();',
                "extern-signature",
            ),
            # `trust` discharges only `IO`, never user effects like `Log`.
            (
                'f = λ () unit => trust(λ () {Log | IO} => (write("a"); print("b")));\n'
                "main = λ () => ();",
                "missing-implementation",
            ),
            # Global anonymous `impl` does not pollute module scope with field names.
            (
                "Named = struct { who: Π () Text };\n"
                'impl _ = Named { who = λ () => "volute" };\n'
                "main = λ () => (_ = who(); ());",
                "missing-symbol",
            ),
            # Compile-time functions cannot require `IO`.
            (
                "bad_ct = λ [T: Type] {IO} => T;\nmain = λ () => ();",
                "signature-mismatch",
            ),
        )
        for bad, expected_id in negative_cases:
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                elaborate_text(header + bad)
            self.assertEqual(raised.exception.id, expected_id)

        # Positive checks: pure closure with global impl, `Pure | E == E`,
        # order-independent `both`, local `impl` shadowing `Ord(i32)`, and `IO` erasure.
        program = compile_text(
            header
            + textwrap.dedent("""\
                # Pure closure resolves global `impl Display(i32)`.
                show_val = λ [T: Type] (it: T) {Display(T)} Text => display(it);
                show_int = λ () Π (x: i32) Text => λ (x) => show_val(x);

                # `Pure | Log == Log` and `Log | Pure == Log`.
                f_left = λ () {Pure | Log} unit => write("a");
                f_right = λ () {Log | Pure} unit => write("b");
                takes_log = λ (g: Π () {Log} unit) {Log} unit => g();

                both = λ [E: Type] (f: Π () {E} unit, g: Π () {E} unit) {E} unit => (
                  f();
                  g()
                );

                reverse_ord = Ord(i32) {
                  eq = Eq(i32) { eq = λ (a, b) => a == b },
                  lt = λ (a, b) => b < a,
                };

                io_helper = λ (x: i32) {IO} i32 => (
                  print(fmt("{}\\n", x));
                  x + 1
                );

                main = λ () {IO} unit => (
                  _ = show_int()(7);
                  impl _ = Log { write = print };
                  impl _ = Clock { now = λ () => 1 };
                  takes_log(f_left);
                  takes_log(f_right);
                  both(λ () {Log} => write("l"), λ () {Clock} => (_ = now();));
                  both(λ () {Clock} => (_ = now();), λ () {Log} => write("r"));
                  _ = (
                    impl _ = reverse_ord;
                    1 < 2
                  );
                  _ = io_helper(3);
                  ()
                );
                """)
        )
        # `IO` is completely erased from lowered function signatures.
        helper = next(fn for fn in program.functions if fn.name == "io_helper")
        self.assertEqual(len(helper.param_locals), 1)
        ir_text = llvm.emit(program).ir
        self.assertIn('define internal tailcc i32 @"volute_io_helper"(i32 %', ir_text)

    def test_implicits_review_regressions(self) -> None:
        # 1. Derived instances built from run-time instances (closure `$ctx` and
        #    local `impl` capturing run-time values) compile cleanly.
        compile_text(
            textwrap.dedent("""\
                Named = λ (T: Type) => struct { who: Π (it: T) Text };
                Dog = struct { tag: i32 };
                Pair = λ (A: Type, B: Type) => struct { first: A, second: B };
                impl _ = λ [A: Type, B: Type] {a: Named(A), b: Named(B)} => Named(Pair(A, B)) {
                  who = λ (p) => fmt("{}+{}", a.who(p.first), b.who(p.second)),
                };
                name_of = λ [T: Type] (x: T) {n: Named(T)} Text => n.who(x);

                apply_map = λ [A: Type, B: Type, E: Type] (x: A, f: Π (a: A) {E} B) {E} B => f(x);
                show_arc = λ [T: Type] (x: Arc(T)) {Display(T)} Text => apply_map(x, λ (v) => fmt("{}", v));

                run_local = λ (prefix: Text) Text => (
                  impl q = Named(Dog) { who = λ (d) => fmt("{}:{}", prefix, d.tag) };
                  name_of(Pair(Dog, Dog) { first = Dog { tag = 1 }, second = Dog { tag = 2 } })
                );

                main = λ () => (
                  _ = show_arc(arc.new(42));
                  _ = run_local("bark");
                  ()
                );
                """)
        )

        # 2. `await` on both a direct function and a closure carrying a run-time
        #    `{Log, IO}` curly pack after `Cont(i32)`.
        compile_text(
            textwrap.dedent("""\
                Log = struct { write: Π (message: Text) unit };
                step = λ (x: i32, k: Cont(i32)) {Log, IO} => (
                  write("s");
                  cont.resume(k, x + 1)
                );
                via_closure = λ (cb: Π (x: i32, k: Cont(i32)) {Log, IO} unit) {Log, IO} i32 =>
                  await cb(1);
                main = λ () {IO} => (
                  task.run(
                    task.start(
                      λ () {IO} => (
                        impl _ = Log { write = print };
                        _ = await step(1);
                        _ = via_closure(step);
                        ()
                      ),
                      task.default_stack_size,
                    ),
                  )
                );
                """)
        )

        # 3. No written result type still rejects using an `{IO}` call in a type.
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                textwrap.dedent("""\
                    get = λ () {IO} usize => 4;
                    f = λ () {IO} => (
                      n = get();
                      xs = array.fill(n, 0);
                      _ = xs;
                      ()
                    );
                    main = λ () {IO} => f();
                    """)
            )
        self.assertEqual(raised.exception.id, "not-comptime")

        # 4. Mixed static-only capability (`Functor(F)`) beside a run-time handler (`Log`).
        compile_text(
            textwrap.dedent("""\
                Log = struct { write: Π (message: Text) unit };
                Box = λ (T: Type) => struct { value: T };
                Functor = λ (F: Π (A: Type) Type) => struct {
                  fmap: Π [A: Type, B: Type] (xs: F(A), f: Π (a: A) B) F(B),
                };
                impl _ = Functor(Box) {
                  fmap = λ [A: Type, B: Type] (xs, f) => Box(B) { value = f(xs.value) },
                };
                traverse = λ [F: Π (A: Type) Type, A: Type] (xs: F(A)) {Functor(F), Log} F(A) => (
                  write("traversing");
                  fmap(xs, λ (x) => x)
                );
                run_log = λ (prefix: Text) {IO} Box(i32) => (
                  impl _ = Log { write = λ (m) => print(fmt("{}:{}", prefix, m)) };
                  traverse(Box(i32) { value = 7 })
                );
                main = λ () {IO} => (_ = run_log("p"); ());
                """)
        )

        # 5. Pure typeclass leaf beside `IO` can size a type; `IO` leaf beside it cannot.
        sized_header = textwrap.dedent("""\
            Sized = λ (T: Type) => struct { size: Π (it: T) usize };
            Tag = struct {};
            impl _ = Sized(Tag) { size = λ (_) => 4 };
            get_io = λ () {IO} usize => 4;
            """)
        compile_text(
            sized_header
            + textwrap.dedent("""\
                f = λ [T: Type] (x: T) {s: Sized(T), IO} unit => (
                  n = s.size(x);
                  xs = array.fill(n, 0);
                  _ = xs;
                  print("ok")
                );
                main = λ () {IO} => f(Tag {});
                """)
        )
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                sized_header
                + textwrap.dedent("""\
                    bad = λ [T: Type] (_: T) {Sized(T), IO} unit => (
                      n = get_io();
                      xs = array.fill(n, 0);
                      _ = xs;
                      ()
                    );
                    main = λ () {IO} => bad(Tag {});
                    """)
            )
        self.assertEqual(raised.exception.id, "not-comptime")

        # 6. `satisfy_provider_field` preserves stuck `Same` checks on static values.
        with self.assertRaises(UserError) as raised:
            compile_text(
                textwrap.dedent("""\
                    Reader = λ (n: usize) => struct { read: Π () {IO} Arr(u8, n) };
                    fetch = λ () {IO} Arr(u8, 4) => [the(u8, 1), 2, 3, 4];
                    use_reader = λ (n: usize) {IO} Arr(u8, n) => (
                      impl r = Reader(n) { read = fetch };
                      r.read()
                    );
                    main = λ () {IO} => (_ = use_reader(8); ());
                    """)
            )
        self.assertEqual(raised.exception.id, "type-mismatch")

        # 7. `main` with parameters and a dependent curly pack reports `invalid-entry`.
        with self.assertRaises(UserError) as raised:
            elaborate_text("main = λ [T: Type] () {Display(T)} => ();")
        self.assertEqual(raised.exception.id, "invalid-entry")

        # 8. Coercing a function requiring a twice-derived instance over `T` keeps `env`.
        compile_text(
            textwrap.dedent("""\
                show2 = λ [T: Type] (x: Arc(Arc(T))) {Display(Arc(Arc(T)))} Text => display(x);
                apply = λ [A: Type, E: Type] (x: A, f: Π (a: A) {E} Text) {E} Text => f(x);
                f = λ [T: Type] (x: Arc(Arc(T))) {Display(T)} Text => apply(x, show2);
                main = λ () => (_ = f(arc.new(arc.new(5))); ());
                """)
        )

        # 9. `key_of_at` assigns the same key to `Π () {E} Π (n: usize) Arr(u8, n)`
        #    at `E = Pure` and `Π () Π (n: usize) Arr(u8, n)`.
        key_prog = compile_text(
            textwrap.dedent("""\
                id_ty = λ (T: Type, x: i32) i32 => (
                  _ = the(Phantom(T), phantom);
                  x
                );
                with_e = λ (E: Type) => Π () {E} Π (n: usize) Arr(u8, n);
                plain = Π () Π (n: usize) Arr(u8, n);
                main = λ () => (
                  _ = id_ty(with_e(Pure), 1);
                  _ = id_ty(plain, 2);
                  ()
                );
                """)
        )
        id_copies = [fn for fn in key_prog.functions if fn.name.startswith("id_ty")]
        self.assertEqual(len(id_copies), 1)

        # 10. Speculative `record_open_lookup` rolls back when a farther candidate loses.
        compile_text(
            textwrap.dedent("""\
                Box = λ (T: Type) => struct { value: T };
                OnlyEq = struct { v: i32 };
                impl _ = Eq(OnlyEq) { eq = λ (a, b) => a.v == b.v };
                impl _ = λ [T: Type] {e: Eq(T)} => Eq(Box(T)) {
                  eq = λ (a, b) => e.eq(a.value, b.value),
                };
                impl _ = λ [T: Type] {o: Ord(T)} => Ord(Box(T)) {
                  eq = Eq(Box(T)) { eq = λ (a, b) => o.eq.eq(a.value, b.value) },
                  lt = λ (a, b) => o.lt(a.value, b.value),
                };
                apply_eq = λ [A: Type, E: Type] (x: A, f: Π (a: A) {E} bool) {E} bool => f(x);
                check_box = λ (a: Box(OnlyEq), b: Box(OnlyEq)) bool => apply_eq(a, λ (x) => x == b);
                main = λ () => (_ = check_box(Box(OnlyEq) { value = OnlyEq { v = 1 } }, Box(OnlyEq) { value = OnlyEq { v = 1 } }); ());
                """)
        )

        # 11. Chained field access `o.eq.eq(a, b)` on a named context works, while
        #     returning `o.eq` as a value is still rejected as `context-escape`.
        compile_text(
            textwrap.dedent("""\
                same = λ [T: Type] (a: T, b: T) {o: Ord(T)} bool => o.eq.eq(a, b);
                main = λ () => (_ = same(1, 1); ());
                """)
        )
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                "leak = λ [T: Type] () {o: Ord(T)} Eq(T) => o.eq;\nmain = λ () => ();"
            )
        self.assertEqual(raised.exception.id, "context-escape")

        # 12. Failing `And` goals report the failing leaf with its own error kind.
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                textwrap.dedent("""\
                    show = λ [T: Type] (x: T) {Display(T), IO} unit => print(display(x));
                    main = λ () => show(1);
                    """)
            )
        self.assertEqual(raised.exception.id, "missing-implementation")
        self.assertIn("no instance of IO", str(raised.exception))

        with self.assertRaises(UserError) as raised:
            elaborate_text(
                textwrap.dedent("""\
                    Tag = struct {};
                    impl a = Display(Tag) { display = λ (_) => "a" };
                    impl b = Display(Tag) { display = λ (_) => "b" };
                    show = λ [T: Type] (x: T) {Display(T), IO} unit => print(display(x));
                    main = λ () {IO} => show(Tag {});
                    """)
            )
        self.assertEqual(raised.exception.id, "overlapping-impls")
        self.assertIn("Display(Tag)", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
