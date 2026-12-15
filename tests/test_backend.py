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
    run_unittest,
)
from volute import (
    anf,
    anf_gen,
    anf_verify,
    ast,
    ast_gen,
    core_gen,
    cst_gen,
    llvm,
    llvm_gen,
    modules,
    mono_gen,
    source,
    vocab,
)
from volute.excepts import InternalError, UserError

__all__ = ["BackendTests"]


#
# Compiler tests
#


class BackendTests(unittest.TestCase):
    def test_externs_are_declared_under_their_link_names(self) -> None:
        src = llvm_gen.emit(compile_text(main_program('print("hello")'))).ir
        self.assertIn('declare void @"volute_runtime__print_utf8"(ptr', src)
        # The host supplies one function for an import, not one per type.
        with self.assertRaises(UserError) as raised:
            compile_text(
                main_program("()", 'f = extern Fn [T: Type] (x: T) unit from "f";')
            )
        self.assertEqual(raised.exception.id, "extern-signature")
        # Only the standard library binds a compiler intrinsic.
        with self.assertRaises(UserError) as raised:
            compile_text(
                main_program("()", 'f = intrinsic Fn () usize from "heap_base";')
            )
        self.assertEqual(raised.exception.id, "intrinsic-outside-stdlib")

    def test_rule_diagnostics(self) -> None:
        typeclass = (
            "I = lambda (T: Type) => struct { f: Fn (it: T) i32 };\nS = struct {};\n"
        )
        choice = "C = enum { A, B { value: i32 } };\n"
        point = "P = struct { a: i32 };\n"
        cases = {
            # The entry is a function of no arguments.
            "main = lambda (_: i32) => ();": "invalid-entry",
            "main = 3;": "invalid-entry",
            "other = lambda () => ();": "invalid-entry",
            # An operator on other than two scalars of one type is an instance.
            "main = lambda () => 1.5 & 2.5;": "missing-implementation",
            "main = lambda () => -true;": "missing-implementation",
            'main = lambda () => "a" + "b";': "missing-implementation",
            "main = lambda () => (x = [1]; y = x[i32(0)]; ());": "missing-implementation",
            "S = struct {};\nmain = lambda () => (b = S {} == S {}; ());": (
                "missing-implementation"
            ),
            # A type parameter is opaque: it has what its `impl` binders give.
            "same = lambda [T: Type] (a: T, b: T) bool => a == b;\nmain = lambda () => ();": (
                "missing-implementation"
            ),
            typeclass
            + "g = lambda [T: Type] (v: T) {i: I(T)} i32 => v.x;\nmain = lambda () => ();": (
                "missing-field"
            ),
            typeclass
            + "g = lambda [T: Type] (v: T) {i: I(T)} i32 => v;\nmain = lambda () => ();": (
                "type-mismatch"
            ),
            "id = lambda [T: Type] (x: T) i32 => x;\nmain = lambda () => ();": "type-mismatch",
            typeclass
            + "g = lambda [T: Type] (_: T) {_: I(T)} => ();\nmain = lambda () => g(S {});": (
                "missing-implementation"
            ),
            # Numbers and conversions.
            "main = lambda () => i32(true);": "invalid-conversion",
            "main = lambda () => (x = the(u8, 256); ());": "literal-out-of-range",
            "main = lambda () => [];": "cannot-infer",
            "main = lambda () => (x = if (true) 1 else false; ());": "type-mismatch",
            "main = lambda () => (a = the(Span(i32), [1, 2]); ());": "type-mismatch",
            "main = lambda () => (a = the(Arr(i32, 2), [1, 2, 3]); ());": "type-mismatch",
            # Instances.
            typeclass + "impl _ = I(S) {};\nmain = lambda () => ();": "missing-field",
            typeclass
            + "impl _ = I(S) { f = lambda (_) => 1, h = lambda (_) => 2 };\nmain = lambda () => ();": (
                "field-mismatch"
            ),
            typeclass
            + "impl _ = I(S) { f = lambda (_) => () };\nmain = lambda () => ();": (
                "type-mismatch"
            ),
            typeclass
            + "impl _ = I(S) { f = lambda (_) => 1 };\n"
            + "impl _ = lambda [T: Type] => I(T) { f = lambda (_) => 2 };\n"
            + "f = lambda [T: Type] (it: T) {i: I(T)} i32 => i.f(it);\n"
            + "main = lambda () => (x = f(S {}); ());": "overlapping-impls",
            "f = lambda (impl x: i32) => ();\nmain = lambda () => ();": "invalid-syntax",
            "derive(Show)\nS = struct {};\nmain = lambda () => ();": "not-derivable",
            # Matches cover every value, and each arm can be reached.
            choice
            + "f = lambda (c: C) i32 => match (c) { C.A => 1 };\nmain = lambda () => ();": (
                "non-exhaustive-match"
            ),
            choice
            + "f = lambda (c: C) i32 => match (c) { C.A => 1, C.B { value = 0 } => 2 };\n"
            + "main = lambda () => ();": "non-exhaustive-match",
            choice
            + "f = lambda (c: C) i32 => match (c) { C.A => 1, _ => 2, C.B => 3 };\n"
            + "main = lambda () => ();": "unreachable-arm",
            choice + "main = lambda () => (x = C.D; ());": "missing-case",
            choice + "main = lambda () => (x = C.B; ());": "missing-field",
            choice + "main = lambda () => match (1) { C.A => (), _ => () };": (
                "pattern-mismatch"
            ),
            point
            + "main = lambda () => match (1) { P { a } => () };": "pattern-mismatch",
            point + "main = lambda () => match (P { a = 1 }) { P { z } => () };": (
                "field-mismatch"
            ),
            "P = struct { x: i32, y: i32 };\n"
            "main = lambda () => match (P { x = 1, y = 2 }) { P { x, y = x } => () };": (
                "duplicate-name"
            ),
            # A type that takes arguments is a function, applied before its
            # cases are named.
            "L = lambda (T: Type) => enum { E, N { value: T } };\n"
            "main = lambda () => (x = L.E; ());": "missing-field",
            # Constructions.
            point
            + "main = lambda () => (p = P { a = 1, b = 2 }; ());": "field-mismatch",
            point + "main = lambda () => (p = P {}; ());": "missing-field",
            point
            + "main = lambda () => (p = P { a = 1, a = 2 }; ());": "duplicate-name",
            point
            + "main = lambda () => (p = P { a = 1 }; q = p.z; ());": "missing-field",
            "C = enum { A };\nmain = lambda () => (p = C {}; ());": "not-a-struct",
            "H = extern struct;\nmain = lambda () => (h = H {}; ());": (
                "extern-struct-construction"
            ),
            # Names and calls.
            "f = lambda (x: i32, x: i32) i32 => x;\nmain = lambda () => ();": "duplicate-name",
            "a = 1;\na = 2;\nmain = lambda () => ();": "duplicate-name",
            "i32 = 1;\nmain = lambda () => ();": "duplicate-name",
            "main = lambda () => missing(1);": "missing-symbol",
            "main = lambda () => (t = text; ());": "missing-symbol",
            "main = lambda () => (t = text.nothing; ());": "missing-symbol",
            "f = lambda (x: i32) i32 => x;\nmain = lambda () => (y = f(1, 2); ());": (
                "argument-count"
            ),
            "f = lambda (x: i32) i32 => x;\nmain = lambda () => (y = f(true); ());": (
                "type-mismatch"
            ),
            "main = lambda () => (x = 1; x(2));": "type-mismatch",
            "main = lambda () => (xs = [1, 2]; ys = xs.len; ());": "missing-field",
            "make = lambda [_: Type] () i32 => 1;\nmain = lambda () => (b = make(); ());": (
                "cannot-infer"
            ),
            # What a function's first line must say.
            "f = lambda (x) => x;\nmain = lambda () => ();": "missing-annotation",
            "loop = lambda (n: i32) => loop(n);\nmain = lambda () => ();": "missing-annotation",
            "x = y;\ny = x;\nmain = lambda () => ();": "missing-annotation",
            "main () = (loop (n: i32) = loop(n); loop(1));": "missing-annotation",
            # A value in a block does not see itself; a function does.
            "main () = (x = x; ());": "missing-symbol",
            # Copies and layouts.
            "Box = lambda (T: Type) => struct { value: T };\n"
            "grow = lambda [T: Type] (x: T) unit => grow(Box(T) { value = x });\n"
            "main = lambda () => grow(1);": "specialization-limit",
            "main = lambda () => (a = Option(Arr(i64, 1152921504606846976)).None; ());": (
                "array-too-long"
            ),
            "Bad = struct { next: Bad };\n"
            "main = lambda () => (b = Option(Bad).None; ());": "infinite-size",
        }
        for text, id_ in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(text)
                self.assertEqual(raised.exception.id, id_)
        # An array too long to lay out is reported at the function that needs it.
        with self.assertRaises(UserError) as too_long:
            compile_text(
                "f = lambda () => (a = Option(Arr(i64, 1152921504606846976)).None; ());\n"
                "main = lambda () => f();"
            )
        self.assertEqual(too_long.exception.id, "array-too-long")
        self.assertEqual(too_long.exception.loc.span.beg.line, 0)

    def test_static_values_and_stuck_comparisons(self) -> None:
        read = 'read = extern Fn () usize from "read";\n'
        cases = {
            # Only what is known while compiling can be in a type.
            read + "main = lambda () => (n = read(); xs = array.fill(n, 0); ());": (
                "not-comptime"
            ),
            # A top-level binding is worked out while compiling.
            read + "n = read();\nmain = lambda () => ();": "not-comptime",
            # Two types that differ whatever the static values are differ
            # where the function is written.
            "wrong = lambda [n: usize] (xs: Arr(i32, n)) Span(i32) => xs;\n"
            "main = lambda () => ();": "type-mismatch",
            # A function type says which of its parameters are static.
            "f = lambda (_: Fn (n: usize) Arr(i32, n)) i32 => 0;\n"
            "h = lambda (_: usize) Arr(i32, 2) => [1, 2];\n"
            "main = lambda () => (x = f(h); ());": "type-mismatch",
        }
        for text, id_ in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(text)
                self.assertEqual(raised.exception.id, id_)
        # A comparison that is stuck on a static value is asked in each copy,
        # and one that fails there is reported with that copy's values.
        stuck = "grow = lambda [n: usize] (xs: Arr(i32, n)) Arr(i32, n + 1) => xs;\n"
        elaborate_text(stuck + "main = lambda () => ();")
        with self.assertRaises(UserError) as raised:
            compile_text(stuck + "main = lambda () => (ys = grow([1, 2]); ());")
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
                "twice = lambda (n: usize) Arr(i32, n + n) => array.fill(2 * n, 7);\n"
                "main = lambda () => (a = twice(1); b = twice(3); c = twice(1); ());"
            ).functions
        ]
        self.assertEqual(names, ["main", "twice(1)", "twice(3)"])

    def test_a_function_says_whether_it_has_an_effect(self) -> None:
        declarations = textwrap.dedent("""\
            print = extern Fn (text: Text) {IO} unit from "print";
            read = extern Fn () {IO} usize from "read";
            Sink = lambda (T: Type) => struct { put: Fn (it: T) unit };
            S = struct {};
            """)
        cases = {
            # A function written without `{IO}` calls nothing that requires
            # `IO`: not an extern, not a function it is handed, and not
            # where a typeclass says that its function has none.
            'f = lambda (x: i32) i32 => (print("x"); x);': "missing-implementation",
            "f = lambda (g: Fn () {IO} unit) unit => g();": "missing-implementation",
            'f = lambda (x: i32) i32 => if (x == 0) 0 else (print("x"); f(x - 1));': (
                "missing-implementation"
            ),
            'impl _ = Sink(S) { put = lambda (_) => print("x") };': "missing-implementation",
            # A function with an effect is not one with none, wherever a
            # value goes: an argument, a field, a result.
            "apply = lambda (f: Fn (x: i32) i32) i32 => f(1);\n"
            'noisy = lambda (x: i32) {IO} i32 => (print("x"); x);\n'
            "y = lambda () {IO} i32 => apply(noisy);": "type-mismatch",
            'impl _ = Sink(S) { put = lambda (_) {IO} => print("x") };': "type-mismatch",
            'f = lambda () Fn () unit => lambda () {IO} => print("x");': "type-mismatch",
            # A parameter is not a value that goes somewhere: what a function
            # says it takes is what it is handed.
            "each = lambda (f: Fn (g: Fn () {IO} unit) {IO} unit) {IO} unit => f(lambda () {IO} => ());\n"
            "y = lambda () {IO} => each(lambda (g: Fn () unit) => g());": "type-mismatch",
            # Nor does a type that holds a function type stand for another.
            "f = lambda (fs: Span(Fn () unit)) Span(Fn () {IO} unit) => fs;": "type-mismatch",
            # Nothing has an effect while compiling: not a top-level binding,
            # not what a type mentions, and not a function that runs then.
            'x = print("x");': "missing-implementation",
            "f = lambda () {IO} => (n = read(); xs = array.fill(n, 0); ());": "not-comptime",
            "f = lambda [T: Type] {IO} => 1;": "signature-mismatch",
            "F = lambda (T: Type) {IO} Type => T;": "signature-mismatch",
            "F = Fn [T: Type] {IO} T;": "signature-mismatch",
            # Nor does what is taken on trust run then.
            "n = trust(lambda () {IO} => read());\n"
            "f = lambda () => (xs = array.fill(n, 0); ());": "not-comptime",
        }
        for text, id_ in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(UserError) as raised:
                    compile_text(f"{declarations}{text}\nmain = lambda () => ();")
                self.assertEqual(raised.exception.id, id_)
        # The error is at the call, and names the missing implicit (`IO`).
        with self.assertRaises(UserError) as raised:
            elaborate_text(declarations + 'main = lambda () => (\n  print("x")\n);')
        self.assertEqual(raised.exception.message, "no instance of IO")
        self.assertEqual(raised.exception.loc.span.beg.line, 5)
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                "f = lambda (x: i32) {IO} i32 => x;\n"
                "g = lambda (h: Fn (x: i32) i32) i32 => h(1);\n"
                "main = lambda () => (y = g(f); ());"
            )
        self.assertEqual(
            raised.exception.message,
            "expected Fn (x: i32) i32, found Fn (x: i32) {IO} i32",
        )
        # A function with an effect is a value like any other: a function
        # with none may make one, pass one on, and hold one. A function need
        # not have the effect it is allowed.
        program = compile_text(
            declarations
            + textwrap.dedent("""\
            logger = lambda (prefix: Text) Fn (line: Text) {IO} unit =>
              lambda (line: Text) {IO} => print(text.concat(prefix, line));
            each = lambda (f: Fn (x: i32) {IO} unit, n: i32) {IO} unit =>
              if (n == 0) () else (f(n); each(f, n - 1));
            Pair = struct { first: Fn (line: Text) {IO} unit, second: Fn () {IO} usize };
            idle = lambda () {IO} => ();
            traced = lambda (x: i32) i32 => trust(lambda () {IO} => (print("traced"); x + 1));
            # A function with no effect goes where one that may have one is
            # wanted: named, written there, a field, a result, an intrinsic.
            quiet = lambda (_: i32) unit => ();
            Voice = lambda (T: Type) => struct { speak: Fn (it: T) {IO} unit };
            impl _ = Voice(S) { speak = lambda (_) => () };
            still = lambda () Fn (x: i32) {IO} unit => quiet;
            sized = lambda (measure: Fn (it: Span(i32)) {IO} usize) {IO} usize =>
              measure(span.alloc(2, 0));
            main = lambda () {IO} => (
              pair = Pair { first = logger("a"), second = read };
              pair.first("b");
              each(lambda (_) {IO} => print("x"), i32(pair.second()));
              each(quiet, 1);
              each(lambda (_) => (), 1);
              each(still(), 1);
              quieter = Pair { first = lambda (_) => (), second = lambda () => 2 };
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
            llvm_gen.emit(
                compile_text(
                    f"f = lambda (x: i32){pack} i32 => x + 1;\nmain = lambda () {{IO}} => f(1);"
                )
            ).ir
            for pack in (" {IO}", "")
        )
        self.assertEqual(marked, plain)

    def test_only_reachable_copies_are_lowered(self) -> None:
        program = compile_text(
            textwrap.dedent("""\
            main = lambda () => (
              _ = identity(1) + identity(2);
            );
            unused = lambda () Text => identity("never lowered");
            identity = lambda [T: Type] (value: T) T => value;
            """)
        )
        names = [fn.name for fn in program.functions]
        self.assertEqual(names, ["main", "identity(i32)"])
        self.assertNotIn("never lowered", llvm_gen.emit(program).ir)

    def test_static_calls_and_extern_signatures(self) -> None:
        file = parse(
            'print = extern Fn (text: Text) {IO} unit from "print";\n'
            'main = lambda () {IO} => print("hello");'
        )
        print_binding, main_binding = file.bindings
        assert isinstance(print_binding.value, ast.ExternExpr)
        assert isinstance(main_binding.value, ast.LambdaExpr)
        self.assertEqual(print_binding.value.link_name, "print")
        self.assertFalse(print_binding.value.is_intrinsic)
        self.assertIsInstance(main_binding.value.body, ast.CallExpr)
        src = llvm_gen.emit(
            compile_text(
                'print = extern Fn (text: Text) {IO} unit from "print";\n'
                'main = lambda () {IO} => print("hello");'
            )
        ).ir
        self.assertIn('declare void @"print"(ptr', src)
        # An extern is a type and a link name, ended by `;`.
        for text in (
            'f = extern Fn () unit from "f"',
            'f = extern Fn () unit "f";',
            "f = extern Fn () unit from f;",
            'f = extern Fn (x: i32) from "f";',
            'f = extern lambda (x: i32) unit => () from "f";',
            "f = intrinsic Fn () unit;",
            "f = extern;",
            "extern Print = print(text: Text)",
        ):
            with self.subTest(text=text), self.assertRaises(UserError):
                parse(text)
        # The host supplies one function for an import, not one per type.
        for text in (
            'f = extern Fn [T: Type] (x: T) unit from "f";',
            'f = extern Fn [T: Type] (x: T) unit from "volute_intrinsic__id";',
        ):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(main_program("()", text))
            self.assertEqual(raised.exception.id, "extern-signature")
        # `intrinsic` is reserved for the standard library.
        for text in (
            'f = intrinsic Fn () usize from "heap_base";',
            'f = intrinsic Fn [T: Type] () usize from "size_of";',
        ):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(main_program("()", text))
            self.assertEqual(raised.exception.id, "intrinsic-outside-stdlib")
        # In `Fn (...)`, a bare identifier is an unnamed parameter's type, not an
        # unannotated parameter name; `missing-annotation` applies to square
        # packs and `lambda` parameters without an expected type.
        with self.assertRaises(UserError) as raised:
            compile_text(main_program("()", 'f = extern Fn (x) unit from "f";'))
        self.assertEqual(raised.exception.id, "missing-symbol")
        with self.assertRaises(UserError) as raised:
            compile_text(main_program("()", 'f = extern Fn [x] () unit from "f";'))
        self.assertEqual(raised.exception.id, "missing-annotation")
        # Unnamed parameters in `Fn` work for externs, typeclasses, higher-order
        # functions, and mixed named/unnamed dependent signatures.
        compile_text(
            textwrap.dedent("""\
            f = extern Fn (i32, f64) unit from "f";
            Area (T: Type) = struct { area: Fn (T) f32 };
            apply [A: Type, B: Type] (g: Fn (A) B, x: A) B = g(x);
            use_fill (mk: Fn (n: usize, i32) Arr(i32, n)) Arr(i32, 3) = mk(3, 0);
            main () {IO} = (
              f(1, 2.0);
              _ = apply(lambda (x: i32) => x + 1, 2);
              _ = use_fill(lambda (n: usize, v: i32) Arr(i32, n) => array.fill(n, v));
            );
            """)
        )

    def test_a_struct_that_holds_a_handle_is_a_struct_to_the_host(self) -> None:
        # A struct with one handle in it is counted as that handle is, and
        # still goes to C by address, as any struct does, and comes back
        # through the pointer that C takes first.
        src = llvm_gen.emit(
            compile_text(
                textwrap.dedent("""\
                Handle = extern struct;
                Tagged = struct { handle: Handle, bonus: i32 };
                Found = struct { code: i32, handle: Option(Handle) };
                open = extern Fn (id: i32) Handle from "host_open";
                find = extern Fn (id: i32) Found from "host_find";
                read = extern Fn (tagged: Tagged) i32 from "host_read_tagged";
                main = lambda () i32 => (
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
            Sink = lambda (T: Type) => struct { write: Fn (it: T, text: Text) {IO} unit };
            line = lambda [T: Type] (it: T, text: Text) {s: Sink(T), IO} =>
              s.write(it, fmt("{}\\n", text));
            Console = struct { tag: i32 };
            impl _ = Sink(Console) {
              write = extern Fn (it: Console, text: Text) {IO} unit from "volute_runtime__write_to",
            };
            Null = struct {};
            impl _ = Sink(Null) {
              write = extern Fn (it: Null, text: Text) {IO} unit from "volute_runtime__print_utf8",
            };
            twice = lambda [S: Type] (sink: S, text: Text) {s: Sink(S), IO} => (
              line(sink, text);
              line(sink, text)
            );
            """)
        # `it` is handed to the host first, unless it has no size.
        console = compile_text(
            main_program('line(Console { tag = 1 }, "x")', declarations)
        )
        self.assertIn(
            'declare void @"volute_runtime__write_to"(ptr', llvm_gen.emit(console).ir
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
            "Tr = lambda (T: Type) => struct { f: Fn (it: T) i32 };\n"
            "S = struct {};\n"
            'impl _ = Tr(S) { f = extern Fn (it: S) Text from "f" };': "type-mismatch",
            "Tr = lambda (T: Type) => struct { f: Fn (it: T) i32 };\n"
            "S = struct {};\n"
            'impl _ = Tr(S) { f = extern Fn [U: Type] (it: S) i32 from "f" };': (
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
            sum = lambda (it: Mixed) i32 => it.b + it.d;
            Maybe = lambda (T: Type) => enum { None, Some { value: T } };
            id = lambda [T: Type] (x: T) T => x;
            payload = lambda (m: Maybe(unit)) i32 =>
              match (m) {
                Maybe(unit).Some { value = () } => 7,
                Maybe(unit).None => 0,
              };
            main = lambda () i32 => (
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
        src = llvm_gen.emit(compiled).ir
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
            for s in anf.statements(fmt_main.body)
            if isinstance(s, anf.Call) and s.callee == "$text_join"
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
            compile_text("S = struct {};\nmain = lambda () => (x = S {} << 1; ());")
        self.assertEqual(raised.exception.id, "missing-implementation")

    def test_text_literals(self) -> None:
        # Longer than an instruction can list; equal literals share their data.
        long = "x" * 20000
        text = main_program(f'(print("{long}\\n"); print("{long}\\n"))')
        self.assertEqual(llvm_gen.emit(compile_text(text)).ir.count("x" * 20000), 1)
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
            parse(r'f = extern Fn () unit from "\x";')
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
                sum = lambda (it: Point) i32 => it.x + it.y;
                Hidden = struct {};
                Area = lambda (T: Type) => struct { area: Fn (it: T) i32 };
                impl _ = Area(Point) { area = lambda (it) => it.x * it.y };
                area_of = lambda [T: Type] (shape: T) {a: Area(T)} i32 => a.area(shape);
                """,
            "src/other.volute": """\
                export { Point, make, z }
                # Another Point, which must not collide with geo.points'.
                Point = struct { z: i64 };
                make = lambda () Point => Point { z = 7 };
                z = lambda (p: Point) i32 => i32(p.z);
                """,
            "app/main.volute": """\
                import {
                  geo.points { Point, sum, area_of }
                  other
                }
                main = lambda () i32 => (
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
                    "app/main.volute": "import { legacy { Value } }\nmain = lambda () => ();",
                }
            )
        self.assertEqual(raised.exception.id, "missing-module")
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "app/helper.volute": "export { Helper }\nHelper = struct {};",
                    "app/main.volute": "import { helper { Helper } }\nmain = lambda () => ();",
                }
            )
        self.assertEqual(raised.exception.id, "undeclared-dependency")
        failures = {
            "import { geo.points { Hidden } }": "missing-symbol",
            "import { nowhere { Thing } }": "undeclared-dependency",
            "import { geo.nowhere { Thing } }": "missing-module",
            "import { geo.points { Point } }\nPoint = struct {};": "duplicate-name",
            "import { geo.points { Point } }\n"
            "impl _ = Eq(Point) { eq = lambda (_, _) => true };": "orphan-impl",
            # A builtin type belongs to no module.
            "impl _ = Eq(Text) { eq = lambda (_, _) => true };": "orphan-impl",
            # A function is in scope only where it is imported.
            "import { geo.points { Point } }\n"
            "main2 = lambda () => (p = Point { x = 1, y = 2 }; _ = area_of(p); ());": (
                "missing-symbol"
            ),
            # The module's name does not bring in its parts, but its alias does.
            "import { geo.points { Point } }\n"
            "main2 = lambda () => (_ = geo.points.sum(Point { x = 1, y = 2 }); ());": (
                "missing-symbol"
            ),
            "import { geo.points { Point } }\n"
            "main2 = lambda () => (_ = Point { x = 1, y = 2 }:area(); ());": "missing-symbol",
        }
        for text, id_ in failures.items():
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                load_program(
                    {**files, "app/main.volute": text + "\nmain = lambda () => ();"}
                )
            self.assertEqual(raised.exception.id, id_)
        # A module written alone is reached through its last name.
        load_program(
            {
                **files,
                "app/main.volute": "import { geo.points }\n"
                "main = lambda () => (_ = points.area_of(points.Point { x = 1, y = 2 }); ());",
            }
        )
        # Mutual module imports and chained re-exports resolve; cyclic or dangling exports fail.
        load_program(
            {
                "src/a.volute": "export { f }\nimport { b { g } }\nf (n: i32) i32 = if (n == 0) 0 else g(n - 1);",
                "src/b.volute": "export { g }\nimport { a { f } }\ng (n: i32) i32 = if (n == 0) 1 else f(n - 1);",
                "src/re1.volute": "export { f }\nimport { a { f } }",
                "src/re2.volute": "export { f }\nimport { re1 { f } }",
                "app/main.volute": "import { re2 { f } }\nmain () i32 = f(4);",
            },
            dependencies=("re2",),
            packages={"a": ("b",), "b": ("a",), "re1": ("a",), "re2": ("re1",)},
        )
        for bad_modules, bad_pkgs in (
            (
                {
                    "src/ca.volute": "export { X }\nimport { cb { X } }",
                    "src/cb.volute": "export { X }\nimport { ca { X } }",
                    "app/main.volute": "import { ca { X } }\nmain () = ();",
                },
                {"ca": ("cb",), "cb": ("ca",)},
            ),
            (
                {
                    "src/dangling.volute": "export { Missing }\n",
                    "app/main.volute": "import { dangling }\nmain () = ();",
                },
                {"dangling": ()},
            ),
        ):
            with self.assertRaises(UserError) as raised:
                load_program(bad_modules, packages=bad_pkgs)
            self.assertEqual(raised.exception.id, "missing-symbol")
        # A package imports from itself, from the standard library and from the
        # packages it depends on, and what one of those depends on is not its own.
        packaged = {
            "src/units.volute": "export { Meters }\nMeters = struct { value: i32 };",
            "src/shapes.volute": """\
                export { Square, one, side }
                import {
                  shapes.sides { side }
                  units { Meters }
                }
                Square = struct { side: Meters };
                one = lambda () Square => Square { side = Meters { value = 1 } };
                """,
            "src/shapes/sides.volute": """\
                export { side }
                import { units { Meters } }
                side = lambda (length: Meters) i32 => length.value;
                """,
            "app/main.volute": """\
                import { shapes { one, side } }
                main = lambda () i32 => side(one().side);
                """,
        }
        through = {
            **packaged,
            "app/main.volute": "import { units { Meters } }\nmain = lambda () => ();",
        }
        declared = {"shapes": ("units",), "units": ()}
        load_program(packaged, dependencies=("shapes",), packages=declared)
        undeclared = {
            "which shapes does not name": (
                packaged,
                ("shapes",),
                {**declared, "shapes": ()},
            ),
            "which this program does not name": (packaged, (), declared),
            "units is in the package units": (through, ("shapes",), declared),
        }
        for message, (files_, dependencies, packages) in undeclared.items():
            with self.subTest(message=message), self.assertRaises(UserError) as raised:
                load_program(files_, dependencies=dependencies, packages=packages)
            self.assertEqual(raised.exception.id, "undeclared-dependency")
            self.assertIn(message, raised.exception.message)
        # `prelude` and `std` are reserved stdlib namespaces: a package cannot shadow
        # them, and no other file is compiled as a stdlib module.
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "app/main.volute": "import { prelude { Thing } }\nmain = lambda () => ();",
                    "src/prelude.volute": "export { Thing }\nThing = struct {};",
                }
            )
        self.assertEqual(raised.exception.id, "missing-symbol")
        for reserved in ("src/prelude.volute", "src/std/webgpu.volute"):
            with (
                self.subTest(reserved=reserved),
                self.assertRaises(UserError) as raised,
            ):
                load_program(
                    {
                        reserved: 'stop = intrinsic Fn () never from "trap";\n'
                        "main = lambda () => ();"
                    },
                    entry=reserved,
                )
            self.assertEqual(raised.exception.id, "intrinsic-outside-stdlib")
        for reserved_name in ("prelude", "prelude.extra", "std", "std.webgpu"):
            with (
                self.subTest(reserved_name=reserved_name),
                self.assertRaises(UserError) as raised,
            ):
                cst_gen.Parser().program_from_file(
                    reserved_name,
                    cst_gen.Parser().parse(
                        source.File(Path("reserved.volute"), "main = lambda () => ();")
                    ),
                    vocab.build_config(),
                )
            self.assertEqual(raised.exception.id, "duplicate-name")
        # A declaration does not take the name of a builtin type.
        for text in ("i32 = struct { flag: bool };", "Arc = struct {};"):
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                compile_text(f"{text}\nmain = lambda () => ();")
            self.assertEqual(raised.exception.id, "duplicate-name")
        # A module's own names come before the prelude's.
        compile_text("Display = struct {};\nmain = lambda () => ();")

    def test_include_str(self) -> None:
        files = {
            "app/main.volute": """\
                import { gfx.shaders }
                vertex = lambda () Text => include_str("tri.wgsl");
                common = lambda () Text => include_str("../shared/common.wgsl",);
                empty = lambda () Text => include_str("empty.txt");
                main = lambda () usize =>
                  text.len(vertex()) + text.len(common())
                    + text.len(shaders.fragment()) + text.len(empty());
                """,
            "app/tri.wgsl": "@vertex\nfn vs() -> @builtin(position) vec4f\n",
            "app/empty.txt": "",
            "shared/common.wgsl": "// shared é🐚\n",
            "src/gfx/shaders.volute": """\
                export { fragment }
                fragment = lambda () Text => include_str("frag.wgsl");
                """,
            "src/gfx/frag.wgsl": "@fragment\nfn fs() -> @location(0) vec4f\n",
        }
        # Each file is found next to the source that includes it.
        ir = llvm_gen.emit(load_program(files)).ir
        # `include_bytes` takes a file as it is, text or not.
        blob = bytes(range(256))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "blob.bin").write_bytes(blob)
            main_path = root / "main.volute"
            main_path.write_text(
                'main = lambda () usize => span.len(include_bytes("blob.bin",));',
                encoding="utf-8",
            )
            concrete = cst_gen.Parser().parse_program(
                main_path, (), {}, vocab.build_config()
            )
            parsed = ast_gen.lower(concrete)
            checked = core_gen.elaborate(parsed, modules.resolve(parsed), "main")
            lowered = anf_gen.lower(mono_gen.specialize(checked))
            self.assertIn(
                "".join(f"\\{byte:02x}" for byte in blob[128:136]),
                llvm_gen.emit(lowered).ir.lower(),
            )
        for included in ("fn vs() -> @builtin", "// shared ", "fn fs() -> @location"):
            self.assertIn(included, ir)
        for bad_path in ("missing.wgsl", "", "/shader.wgsl", "."):
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(UserError) as raised:
                    load_program(
                        {
                            "app/main.volute": (
                                f'main = lambda () Text => include_str("{bad_path}");'
                            )
                        }
                    )
                self.assertEqual(raised.exception.id, "include-failed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bad.bin").write_bytes(b"\xff\xfe")
            main_path = root / "main.volute"
            main_path.write_text(
                'main = lambda () Text => include_str("bad.bin");', encoding="utf-8"
            )
            with self.assertRaises(UserError) as raised:
                concrete = cst_gen.Parser().parse_program(
                    main_path, (), {}, vocab.build_config()
                )
                parsed = ast_gen.lower(concrete)
                core_gen.elaborate(parsed, modules.resolve(parsed), "main")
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
            A = lambda (T: Type) => struct { name: Fn (it: T) Text };
            B = lambda (T: Type) => struct { name: Fn (it: T) Text };
            S = struct {};
            impl _ = A(S) { name = lambda (_) => "a" };
            impl _ = B(S) { name = lambda (_) => "b" };
            name_a = lambda [T: Type] (it: T) {a: A(T)} Text => a.name(it);
            name_b = lambda [T: Type] (it: T) {b: B(T)} Text => b.name(it);
            both = lambda [T: Type] (value: T) {a: A(T), b: B(T)} Text =>
              text.concat(a.name(value), b.name(value));
            twice = lambda [T: Type, V: Type] (_: T, value: V) {_: A(T)} V => value;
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
                    declarations + 'impl _ = A(S) { name = lambda (_) => "again" };\n',
                )
            )
        self.assertEqual(raised.exception.id, "overlapping-impls")

    def test_functions_are_checked_where_they_are_written(self) -> None:
        # Nothing here is called by `main`, which only prints.
        shape = "Shape = lambda (T: Type) => struct { area: Fn (it: T) i32 };\nSq = struct {};\n"
        tr = "Tr = lambda (T: Type) => struct { f: Fn (it: T) i32 };\nS = struct {};\n"
        pick = "Tr = lambda (T: Type) => struct { pick: Fn [U: Type] (it: T, x: U) U };\nS = struct {};\n"
        failures = {
            'broken = lambda () i32 => "text";': "type-mismatch",
            "name_of = lambda [T: Type] (x: T) Text => x.name();": "missing-field",
            "one = lambda [T: Type] () T => 1;": "type-mismatch",
            tr + "g = lambda [T: Type] (it: T) {t: Tr(T)} i32 => t.missing(it);": (
                "missing-field"
            ),
            # An instance is held to its typeclass's signature.
            shape + "impl _ = Shape(Sq) { area = lambda (it, extra: bool) => 1 };": (
                "type-mismatch"
            ),
            shape
            + "impl _ = Shape(Sq) { area = lambda (_) i64 => 1 };": "type-mismatch",
            # A function's type parameter needs the instances the typeclass gives it.
            pick
            + "impl _ = Tr(S) { pick = lambda [U: Type] (_: S, x: U) {_: Eq(U)} U => x };": (
                "type-mismatch"
            ),
            pick + "impl _ = Tr(S) { pick = lambda [V: Type] (_: S, _: V) V => 1 };": (
                "type-mismatch"
            ),
            # Instances that fit one type overlap, once something asks for it.
            "Show = lambda (T: Type) => struct { show: Fn (it: T) Text };\n"
            'impl _ = Show(i32) { show = lambda (_) => "int" };\n'
            'impl _ = lambda [T: Type] => Show(T) { show = lambda (_) => "any" };\n'
            "use = lambda [T: Type] (x: T) {s: Show(T)} Text => s.show(x);\n"
            "using = lambda () => use(1);": "overlapping-impls",
            "p = lambda () i32 => 1;\np = lambda () i32 => 2;": "duplicate-name",
            tr
            + "B = lambda (T: Type) => struct { x: T };\n"
            + "impl _ = lambda [T: Type] => Tr(B(T)) { f = lambda (_) => 1 };\n"
            + "impl _ = Tr(B(i32)) { f = lambda (_) => 2 };\n"
            + "use = lambda [T: Type] (x: T) {s: Tr(T)} i32 => s.f(x);\n"
            + "using = lambda () => use(B(i32) { x = 1 });": "overlapping-impls",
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
            "impl _ = Ord(Score) { lt = lambda (a, b) => a.v < b.v };": "Eq(Score)",
            "impl by_value = Ord(Score) { lt = lambda (a, b) => a.v < b.v };": "Eq(Score)",
            "Box = lambda (T: Type) => struct { v: T };\n"
            "impl _ = lambda [T: Type] {o: Ord(T)}=>"
            " Ord(Box(T)) { lt = lambda (a, b) => a.v < b.v };": "Eq(Box(T))",
            "Both = lambda (T: Type) => struct { impl ord: Ord(T) };\n"
            "impl _ = Ord(Score) { lt = lambda (a, b) => a.v < b.v };\n"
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
            Named = lambda (T: Type) => struct { name: Fn (it: T) Text };
            Loud = lambda (T: Type) => struct { impl named: Named(T), shout: Fn (it: T) Text };
            S = struct { n: i32 };
            impl _ = Named(S) { name = lambda (_) => "s" };
            impl _ = Loud(S) { shout = lambda (it) => fmt("{}!", name(it)) };
            name = lambda [T: Type] (it: T) {n: Named(T)} Text => n.name(it);
            shout = lambda [T: Type] (it: T) {l: Loud(T)} Text => l.shout(it);
            twice = lambda [T: Type] (x: T) {l: Loud(T)} Text =>
              fmt("{}{}", shout(x), name(x));
            """)
        compile_text(main_program("show(twice(S { n = 1 }))", declarations))

    def test_operator_overloading(self) -> None:
        declarations = textwrap.dedent("""\
            derive(Eq)
            Vec2 = struct { x: i32, y: i32 };
            impl _ = Display(Vec2) { display = lambda (it) => fmt("({}, {})", it.x, it.y) };
            impl _ = Add(Vec2, Vec2, Vec2) {
              add = lambda (a, b) => Vec2 { x = a.x + b.x, y = a.y + b.y },
            };
            impl _ = Sub(Vec2, Vec2, Vec2) {
              sub = lambda (a, b) => Vec2 { x = a.x - b.x, y = a.y - b.y },
            };
            impl _ = Mul(Vec2, Vec2, Vec2) {
              mul = lambda (a, b) => Vec2 { x = a.x * b.x, y = a.y * b.y },
            };
            impl _ = Div(Vec2, Vec2, Vec2) {
              div = lambda (a, b) => Vec2 { x = a.x / b.x, y = a.y / b.y },
            };
            impl _ = Rem(Vec2, Vec2, Vec2) {
              rem = lambda (a, b) => Vec2 { x = a.x % b.x, y = a.y % b.y },
            };
            impl _ = Neg(Vec2, Vec2) { neg = lambda (a) => Vec2 { x = -a.x, y = -a.y } };
            derive(Eq)
            Bits = struct { raw: u32 };
            impl _ = BitAnd(Bits, Bits, Bits) {
              bit_and = lambda (a, b) => Bits { raw = a.raw & b.raw },
            };
            impl _ = BitOr(Bits, Bits, Bits) {
              bit_or = lambda (a, b) => Bits { raw = a.raw | b.raw },
            };
            impl _ = BitXor(Bits, Bits, Bits) {
              bit_xor = lambda (a, b) => Bits { raw = a.raw ^ b.raw },
            };
            impl _ = BitNot(Bits, Bits) { bit_not = lambda (a) => Bits { raw = ~a.raw } };
            impl _ = Shl(Bits, Bits, Bits) {
              shl = lambda (a, b) => Bits { raw = a.raw << b.raw },
            };
            impl _ = Shr(Bits, Bits, Bits) {
              shr = lambda (a, b) => Bits { raw = a.raw >> b.raw },
            };
            Flag = struct { on: bool };
            impl _ = Not(Flag, Flag) { not = lambda (a) => Flag { on = !a.on } };
            derive(Eq)
            Score = struct { value: i32 };
            impl _ = Ord(Score) { lt = lambda (a, b) => a.value < b.value };
            add_twice = lambda [T: Type] (a: T, b: T) {plus: Add(T, T, T)} T => a + b + b;
            clamp = lambda [T: Type] (x: T, lo: T, hi: T) {o: Ord(T)} T =>
              if (x < lo) lo else if (x > hi) hi else x;
            sum_neg = lambda (a: Vec2, b: Vec2) Vec2 => a + -b;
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
        span_layout = anf.Layout(24, 8, None, rc=anf.RcSpan(0, 0))
        bool_layout = anf.Layout(1, 1, "i32", prim="bool")
        owned_slot = anf.LocalDecl(0, "s", "slot", span_layout)
        flag = anf.LocalDecl(1, "cond", "scalar", bool_layout)
        make_zero = (anf.ConstBytes(0, b""),)
        cases: tuple[tuple[str, anf.Function, str], ...] = (
            (
                "leak-on-return",
                anf.Function(
                    "leak",
                    (owned_slot, flag),
                    (),
                    None,
                    None,
                    (*make_zero, anf.Return(None)),
                ),
                "leaked owned locals on return",
            ),
            (
                "double-drop",
                anf.Function(
                    "double_drop",
                    (owned_slot, flag),
                    (),
                    None,
                    None,
                    (
                        *make_zero,
                        anf.Drop(0),
                        anf.Drop(0),
                        anf.Return(None),
                    ),
                ),
                "use/drop of unowned local",
            ),
            (
                "overwrite-owned",
                anf.Function(
                    "overwrite",
                    (owned_slot, flag),
                    (),
                    None,
                    None,
                    (
                        *make_zero,
                        *make_zero,
                        anf.Drop(0),
                        anf.Return(None),
                    ),
                ),
                "overwriting owned local",
            ),
            (
                "branch-mismatch",
                anf.Function(
                    "branch_mismatch",
                    (owned_slot, flag),
                    (1,),
                    None,
                    None,
                    (
                        anf.If(1, make_zero, ()),
                        anf.Return(None),
                    ),
                ),
                "branch ownership mismatch",
            ),
            (
                "leak-before-tailcall",
                anf.Function(
                    "leak_tail",
                    (owned_slot, flag),
                    (),
                    None,
                    None,
                    (*make_zero, anf.TailCall("leak_tail", ())),
                ),
                "leaked owned locals before TailCall",
            ),
        )
        for label, fn, expected in cases:
            with self.subTest(case=label), self.assertRaises(InternalError) as raised:
                anf_verify.verify(anf.Program((fn,), (), vocab.build_config()))
            self.assertIn(expected, str(raised.exception))

        # Passing the same owned local to both an owned and a borrowed param must fail
        # regardless of parameter order (`(owned, borrowed)` or `(borrowed, owned)`).
        p0 = anf.LocalDecl(0, "a", "slot", span_layout)
        p1 = anf.LocalDecl(1, "b", "slot", span_layout)
        for label, borrowed_p, call_stmt in (
            (
                "alias-owned-borrowed-call",
                (1,),
                anf.Call(None, "callee", (0, 0), live_rc=()),
            ),
            (
                "alias-borrowed-owned-call",
                (0,),
                anf.Call(None, "callee", (0, 0), live_rc=()),
            ),
            (
                "alias-borrowed-owned-tailcall",
                (0,),
                anf.TailCall("callee", (0, 0)),
            ),
        ):
            callee = anf.Function(
                "callee",
                (p0, p1),
                (0, 1),
                None,
                None,
                (anf.Drop(0 if borrowed_p == (1,) else 1), anf.Return(None)),
                borrowed_params=borrowed_p,
            )
            caller = anf.Function(
                "caller",
                (owned_slot,),
                (),
                None,
                None,
                (*make_zero, call_stmt, anf.Return(None)),
            )
            with self.subTest(case=label), self.assertRaises(InternalError) as raised:
                anf_verify.verify(
                    anf.Program((callee, caller), (), vocab.build_config())
                )
            self.assertIn("use/drop of unowned local", str(raised.exception))

    def test_static_calls_infer_type_arguments(self) -> None:
        # `make_box(41)`: the square arguments of a function are inferred from
        # the arguments it is given, and from where its result goes.
        declarations = textwrap.dedent("""\
            Box = lambda (T: Type) => struct { value: T };
            make_box = lambda [T: Type] (value: T) Box(T) => Box(T) { value = value };
            get = lambda [T: Type] (it: Box(T)) T => it.value;
            Tree = lambda (T: Type) => enum { Leaf, Node { value: T } };
            leaf = lambda [T: Type] () Tree(T) => Tree(T).Leaf;
            node = lambda [T: Type] (value: T) Tree(T) => Tree(T).Node { value = value };
            value_or = lambda [T: Type] (it: Tree(T), other: T) T =>
              match (it) {
                Tree(T).Leaf => other,
                Tree(T).Node { value } => value,
              };
            Shown = lambda (T: Type) => struct { value: T };
            shown = lambda [T: Type] (value: T) {_: Display(T)} Shown(T) =>
              Shown(T) { value = value };
            Pair = lambda (A: Type, B: Type) => struct { a: A, b: B };
            swap = lambda [A: Type, B: Type] (it: Pair(A, B)) Pair(B, A) =>
              Pair(B, A) { a = it.b, b = it.a };
            zero = lambda [A: Type, B: Type] (a: A, b: B) Pair(A, B) => Pair(A, B) { a = a, b = b };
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
            "C = lambda (S: Type, T: Type) => struct { get: Fn (it: S) T };\n"
            "get = lambda [S: Type, T: Type] (it: S) {c: C(S, T)} T => c.get(it);\n"
        )
        two = (
            cls
            + "impl _ = C(i32, i32) { get = lambda (_) => 1 };\n"
            + "impl _ = C(i32, bool) { get = lambda (_) => true };\n"
        )
        cases = (
            # The result type picks the instance; without it, two fit.
            (two + "main2 = lambda () => (x = get(1); ());", "overlapping-impls"),
            (
                cls
                + "impl _ = lambda [T: Type] => C(i32, T) { get = lambda (_) => trap() };\n"
                + "impl _ = C(i32, i32) { get = lambda (_) => 1 };\n"
                + "main2 = lambda () => (x = the(i32, get(1)); ());",
                "overlapping-impls",
            ),
            (
                cls + "impl _ = C(i32, i32, i32) { get = lambda (_) => 1 };",
                "argument-count",
            ),
            (cls + "impl _ = C(i32) { get = lambda (_) => 1 };", "argument-count"),
            (
                cls + "impl _ = C(i32, i32) { get = lambda (_) => true };",
                "type-mismatch",
            ),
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
                    "R = lambda (A: Type, B: Type) => struct { a: Phantom(A), b: Phantom(B) };\n"
                    "W = lambda (T: Type) => struct { x: T };\n"
                    "impl _ = lambda [A: Type, B: Type] {_: R(A, W(B))}=> R(A, B) { a = phantom, b = phantom };\n"
                    "need = lambda [X: Type] (_: X) {_: R(X, i32)} => ();\n"
                    "main2 = lambda () => need(1);",
                )
            )
        self.assertEqual(depth_err.exception.id, "bound-cycle")
        self.assertIn("does not end", depth_err.exception.message)

        # An anonymous instance is written in the module of its typeclass or of
        # a type it is for, so no two modules can offer the same one.
        foreign = textwrap.dedent("""\
            export { Foreign }
            Foreign = lambda (S: Type, T: Type) => struct { tag: Fn (it: S, x: T) i32 };
            """)
        ok_files = {
            "src/ext.volute": foreign,
            "app/main.volute": """\
                import { ext { Foreign } }
                Local = struct { n: i32 };
                impl _ = Foreign(i32, Local) { tag = lambda (it, x) => it + x.n };
                tag = lambda [S: Type, T: Type] (it: S, x: T) {f: Foreign(S, T)} i32 =>
                  f.tag(it, x);
                main = lambda () => (_ = tag(1, Local { n = 2 }); ());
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
                    impl _ = lambda [T: Type] => Foreign(T, Local) { tag = lambda (_, _) => 0 };
                    main = lambda () => ();
                    """,
            }
        )
        bad_orphan_mains = (
            """
                import { ext { Foreign } }
                impl _ = Foreign(i32, i32) { tag = lambda (_, _) => 0 };
                main = lambda () => ();
            """,
            """
                import { ext { Foreign } }
                impl _ = lambda [T: Type] => Foreign(Option(T), Option(T)) {
                  tag = lambda (_, _) => 0,
                };
                main = lambda () => ();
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
            impl named = Foreign(i32, i32) { tag = lambda (_, _) => 0 };
            tag = lambda [S: Type, T: Type] (it: S, x: T) {f: Foreign(S, T)} i32 =>
              f.tag(it, x);
            main = lambda () => (_ = tag(1, 2); ());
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
            bits = lambda () i32 => 64;

            cfg(os = {host_os}, arch = {other_arch})
            bits = lambda () i32 => 32;

            cfg(os = {other_os})
            HostTag = struct {{ missing: NoSuchType }};

            cfg(os = {other_os})
            absent = lambda () Text => include_str("does_not_exist.wgsl");

            cfg(os = {host_os}, arch = {host_arch})
            kind = lambda () Text => "active64";

            cfg(os = {host_os}, arch = {other_arch})
            kind = lambda () Text => "other_arch";

            cfg(os = {other_os})
            kind = extern Fn () Text from "other_os_kind";
            """)
        prog = compile_text(
            main_program(
                "(t = HostTag { code = 7 }; _ = t == t; _ = bits(); _ = kind(); ())",
                declarations,
            )
        )
        src = llvm_gen.emit(prog).ir
        self.assertNotIn("other_os_kind", src)
        self.assertNotIn("other_arch", src)
        self.assertIn("active64", src)

        # Cross-target triple selects the matching OS extern link name.
        cross_src = main_program(
            "(_ = kind(); ())",
            textwrap.dedent("""\
                cfg(os = linux)
                kind = extern Fn () Text from "linux_kind";
                cfg(os = macos)
                kind = extern Fn () Text from "macos_kind";
                cfg(os = windows)
                kind = extern Fn () Text from "windows_kind";
                """),
        )
        mac_ir = llvm_gen.emit(
            compile_text(cross_src, vocab.build_config("aarch64-apple-darwin"))
        ).ir
        self.assertIn('target triple = "aarch64-apple-darwin"', mac_ir)
        self.assertIn("macos_kind", mac_ir)
        self.assertNotIn("linux_kind", mac_ir)
        win_ir = llvm_gen.emit(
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
                    main = lambda () => ();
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
                    main = lambda () => ();
                """,
            }
        )

        # Invalid cfg predicates are rejected on declarations and imports.
        invalid_cases = (
            "cfg(host = native) S = struct {};\nmain = lambda () => ();",
            "cfg(os = browser) S = struct {};\nmain = lambda () => ();",
            "cfg(arch = wasm32) S = struct {};\nmain = lambda () => ();",
            "cfg(os = linux) cfg(arch = bad) f = lambda () => ();\nmain = lambda () => ();",
            "import { cfg(os = bad) foo { Bar } }\nmain = lambda () => ();",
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
                    "zero_len = lambda (n: u8) Arr(unit, usize(n)) => array.fill(usize(n), ());\n"
                    f"main = lambda () => (s = zero_len({argument}); ());"
                )
                self.assertEqual([fn.name for fn in program.functions], ["main", copy])
        # 2. What cannot run while compiling is `not-comptime`: a trap, a
        #    division that traps, and the heap.
        not_comptime_cases = (
            "f = lambda () usize => trap();\n"
            "main = lambda () => (a = the(Arr(u8, f()), []); ());",
            "main = lambda () => (a = the(Arr(i32, 4 / 0), []); ());",
            "f = lambda (n: i8) Arr(unit, usize(n)) => [];\n"
            "main = lambda () => (s = f(the(i8, -128) / -1); ());",
            "f = lambda () usize => span.len(array.span([1, 2]));\n"
            "main = lambda () => (a = the(Arr(i32, f()), []); ());",
        )
        for bad in not_comptime_cases:
            with self.subTest(not_comptime=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, "not-comptime")
        # A call that works out a count, with a block, a struct and a float inside.
        four = textwrap.dedent("""\
            Box = struct { x: usize };
            f = lambda () usize => (b = Box { x = 4 }; _ = the(f64, 1.0 + 2.0); b.x);
            main = lambda () => (a = the(Arr(i32, f()), [1, 2, 3, 4]); ());
            """)
        compile_text(four)
        # 3. Comptime cycles are detected cleanly.
        cycle_cases = (
            "f = lambda (x: usize) usize => f(x);\n"
            "main = lambda () => (a = the(Arr(i32, f(1)), []); ());",
            "a = lambda (n: usize) usize => b(n);\n"
            "b = lambda (n: usize) usize => a(n);\n"
            "main = lambda () => (x = the(Arr(i32, a(1)), []); ());",
            "A = struct { xs: Arr(i32, n()) };\n"
            "n = lambda () usize => (a = A { xs = [] }; 0);\n"
            "main = lambda () => ();",
        )
        for bad in cycle_cases:
            with self.subTest(cycle=bad):
                with self.assertRaises(UserError) as raised:
                    compile_text(bad)
                self.assertEqual(raised.exception.id, "comptime-cycle")
        # 4. Type vs value argument mismatches and unconstrained value parameters.
        buf = "Buf = lambda (T: Type, n: usize) => struct { data: Arr(T, n) };\n"
        kind_cases = (
            (
                "type-mismatch",
                buf + "main = lambda () => (b = Buf(i32, i32) { data = [] }; ());",
            ),
            (
                "type-mismatch",
                buf + "main = lambda () => (b = Buf(3, 4) { data = [] }; ());",
            ),
            (
                "type-mismatch",
                "S = lambda (n: i32) => struct { a: Arr(i32, n) };\nmain = lambda () => ();",
            ),
            (
                "cannot-infer",
                "S = struct {};\nf = lambda [_: usize] (x: S) S => x;\n"
                "main = lambda () => (_ = f(S {}); ());",
            ),
            (
                "missing-implementation",
                "S = struct {};\n"
                "impl _ = lambda [_: usize] => Eq(S) { eq = lambda (_, _) => true };\n"
                "main = lambda () => (_ = S {} == S {}; ());",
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
            + "size = lambda [T: Type, n: usize] (_: Buf(T, n)) usize => n;\n"
            + "main = lambda () => (_ = size(Buf(i32, 2) { data = [1, 2] }); ());"
        )
        self.assertEqual(
            [fn.name for fn in program.functions], ["main", "size(i32, 2)"]
        )

    def test_index_operator(self) -> None:
        declarations = textwrap.dedent("""\
            PairMap = struct { k0: Text, v0: i32, has0: bool };
            empty = lambda () PairMap => PairMap { k0 = "", v0 = 0, has0 = false };
            put = lambda (_: PairMap, key: Text, value: i32) PairMap =>
              PairMap { k0 = key, v0 = value, has0 = true };

            impl _ = Index(PairMap, Text, Option(i32)) {
              index = lambda (it, key) =>
                if (it.has0 and it.k0 == key)
                  Option(i32).Some { value = it.v0 }
                else
                  Option(i32).None,
            };

            read = lambda [C: Type] (m: C, key: Text) {i: Index(C, Text, Option(i32))} i32 =>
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
                pass_ptr = extern Fn (p: Ptr(f32)) Ptr(f32) from "ffi_pass_ptr";

                inspect = lambda (a: Arc(i64), s: Span(f32)) Ptr(f32) => (
                  _ = the(i64, arc.get(a));
                  _ = the(usize, span.len(s));
                  sub = span.subspan(s, 0, 1);
                  _ = the(f32, sub[0]);
                  pass_ptr(span.raw(sub))
                );

                main = lambda () => (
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
            s for s in anf.statements(main.body) if isinstance(s, anf.ArrayToSpan)
        )
        self.assertIsInstance(main.locals[to_span.dst].layout.rc, anf.RcSpan)
        # Built-in generic arity, kind, opacity, reserved-name and orphan checks.
        other_failures = (
            ("S = struct { a: Arc };", "type-mismatch"),
            ("S = struct { a: Arc(i32, bool) };", "argument-count"),
            ("S = struct { s: Span(3) };", "type-mismatch"),
            ("S = struct { p: Ptr };", "type-mismatch"),
            ("Arc = struct { x: i32 };", "duplicate-name"),
            ("Span = struct { x: i32 };", "duplicate-name"),
            ("Ptr = struct { x: i32 };", "duplicate-name"),
            ("f = lambda (p: Ptr(i32)) => p.x;", "missing-field"),
            ("f = lambda () => (_ = arc.bogus(1); ());", "missing-symbol"),
            ("f = lambda () => (_ = arc.get(123); ());", "type-mismatch"),
            ("f = lambda () => (_ = arc.get(); ());", "argument-count"),
            ("f = lambda () => (_ = arc.eq(1, 2); ());", "missing-symbol"),
            (
                "Tag = lambda (T: Type) => struct { tag: Fn (it: T) i32 };\n"
                "impl _ = lambda [T: Type] => Tag(Ptr(T)) { tag = lambda (_) => 1 };\n"
                "tag = lambda [T: Type] (it: T) {t: Tag(T)} i32 => t.tag(it);\n"
                "f = lambda () => (_ = tag(); ());",
                "argument-count",
            ),
            (
                "Tag = lambda (T: Type) => struct { tag: Fn (it: T) i32 };\n"
                "impl _ = lambda [T: Type] => Tag(Ptr(T)) { tag = lambda (_) => 1 };\n"
                "tag = lambda [T: Type] (it: T) {t: Tag(T)} i32 => t.tag(it);\n"
                "f = lambda () => (_ = tag(123); ());",
                "missing-implementation",
            ),
            (
                "f = lambda (a: Arc(i32)) => match (a) { Arc { x } => () };",
                "pattern-mismatch",
            ),
            (
                "f = lambda (a: Arc(i32)) => match (a) { Arc.Some => () };",
                "pattern-mismatch",
            ),
            ("S = struct {};\nimpl _ = Arc(S) {};", "not-a-struct"),
            ("f = lambda () => (_ = Arc { x = 1 }; ());", "type-mismatch"),
            ("f = lambda () => (_ = Arc.Some; ());", "missing-field"),
            (
                "impl _ = Eq(Arc(i32)) { eq = lambda (_, _) => true };",
                "orphan-impl",
            ),
            (
                "impl _ = Eq(Span(i32)) { eq = lambda (_, _) => true };",
                "orphan-impl",
            ),
            (
                "impl _ = Eq(Ptr(i32)) { eq = lambda (_, _) => true };",
                "orphan-impl",
            ),
            # Only what is known while compiling is a count: the heap is not.
            (
                "f = lambda () usize => span.len(array.span([1, 2]));\n"
                "g = lambda () => (a = the(Arr(i32, f()), []); ());",
                "not-comptime",
            ),
        )
        for bad, err_id in other_failures:
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                elaborate_text(bad + "\nmain = lambda () => ();")
            self.assertEqual(raised.exception.id, err_id)
        # An instance of a local typeclass for `Ptr(T)`, and `Ptr(T)` inside structs
        # and `Option(Ptr(T))`, lower cleanly through ANF and C.
        ptr_prog = compile_text(
            textwrap.dedent("""\
                Tag = lambda (T: Type) => struct { tag: Fn (it: T) i32 };
                impl _ = lambda [T: Type] => Tag(Ptr(T)) { tag = lambda (_) => 7 };
                tag = lambda [T: Type] (it: T) {t: Tag(T)} i32 => t.tag(it);

                Wrap = struct { p: Ptr(f32), opt: Option(Ptr(f32)) };

                make_ptr = extern Fn () Ptr(f32) from "ffi_make_ptr";
                take_ptr = extern Fn (p: Ptr(f32)) unit from "ffi_take_ptr";

                main = lambda () => (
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
        ptr_ir = llvm_gen.emit(ptr_prog).ir
        self.assertIn('declare ptr @"ffi_make_ptr"()', ptr_ir)
        self.assertIn('declare void @"ffi_take_ptr"(ptr', ptr_ir)
        self.assertIn("store ptr", ptr_ir)
        self.assertIn("load ptr", ptr_ir)

    def test_option_and_result_are_what_the_runtime_header_says(self) -> None:
        # `VOLUTE_OPTION` and `VOLUTE_RESULT` in volute_runtime.h are these
        # layouts: a tag of four bytes, and then each case's fields where a C
        # struct that began with that tag would have them.
        program = mono_gen.specialize(
            elaborate_text(
                textwrap.dedent("""\
                    H = extern struct;
                    Reading = enum { Taken { at: u64, level: u8 } };
                    probe = lambda (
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
                    main = lambda () => probe(trap(), trap(), trap(), trap(), trap(), trap(), trap(), trap());
                    """)
            )
        )
        lowerer = anf_gen.Lowerer(program)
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
        program = mono_gen.specialize(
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
                    List = lambda (T: Type) => enum { Nil, Cons { head: T, tail: Arc(List(T)) } };

                    probe = lambda (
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

                    main = lambda () => probe(
                      trap(), trap(), trap(), trap(), trap(), trap(), trap(), trap(), trap(),
                      trap(), trap(), trap(), trap(), trap(), trap(), trap(), trap(),
                    );
                    """)
            )
        )
        lowerer = anf_gen.Lowerer(program)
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
        self.assertIsInstance(arc.rc, anf.RcArc)

        sp = lowerer.layout_of(tys["sp"])
        self.assertEqual((sp.size, sp.align, sp.scalar), (24, 8, None))
        self.assertIsInstance(sp.rc, anf.RcSpan)

        ptr = lowerer.layout_of(tys["ptr"])
        self.assertEqual((ptr.size, ptr.align, ptr.scalar, ptr.rc), (8, 8, "ptr", None))

        lst = lowerer.layout_of(tys["lst"])
        self.assertEqual(
            (lst.size, lst.align, lst.tag_size, lst.case_offsets),
            (16, 8, 4, ((), (4, 8))),
        )
        assert isinstance(lst.rc, anf.RcCases)
        self.assertEqual(len(lst.rc.cases), 1)
        self.assertEqual(lst.rc.cases[0][0], 1)
        self.assertIsInstance(lst.rc.cases[0][1], anf.RcArc)
        assert isinstance(lst.rc.cases[0][1], anf.RcArc)
        self.assertEqual(lst.rc.cases[0][1].offset, 8)

        with self.assertRaises(UserError) as raised:
            compile_text(
                "Cycle = struct { next: Cycle };\n"
                "f = lambda (_: Cycle) => ();\n"
                "main = lambda () => f(trap());"
            )
        self.assertEqual(raised.exception.id, "infinite-size")
        self.assertIn("Arc(Cycle)", raised.exception.message)

    def test_llvm_tailcc_and_host_ref_ffi(self) -> None:
        # Internal functions use `tailcc`; exported `volute_main` and an extern use `ccc`.
        prog = compile_text(
            textwrap.dedent("""\
                add1 = lambda (x: i32) i32 => x + 1;
                main = lambda () i32 => add1(41);
                """)
        )
        unit = llvm_gen.emit(prog)
        self.assertIn("define internal tailcc i32", unit.ir)
        self.assertIn('define i32 @"volute_main"()', unit.ir)
        self.assertNotIn('define tailcc i32 @"volute_main"', unit.ir)

        # A tail call, in a function or a drop helper, is `musttail`: LLVM makes
        # it a jump or refuses to compile it.
        tail_ir = llvm_gen.emit(
            compile_text(
                textwrap.dedent("""\
                    Chain = enum { End, Link { rest: Arc(Chain) } };

                    down = lambda (n: i32, chain: Arc(Chain)) i32 =>
                      if (n == 0)
                        0
                      else
                        down(n - 1, arc.new(Chain.Link { rest = chain }));

                    main = lambda () i32 => down(3, arc.new(Chain.End));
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
        win64_tail_ir = llvm_gen.emit(
            compile_text(
                textwrap.dedent("""\
                    even = lambda (n: i64, buf: Span(i64)) i64 =>
                      if (n == 0) buf[0] else odd(n - 1, buf, 1, 2);

                    odd = lambda (n: i64, buf: Span(i64), a: i64, b: i64) i64 =>
                      if (n == 0) a + b else even(n - 1, buf);

                    entry = lambda (n: i64) i64 => odd(n, span.alloc(1, the(i64, 0)), 1, 2);

                    main = lambda () i64 => entry(4);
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
                open = extern Fn (id: i32) Handle from "host_open";
                maybe_open = extern Fn (id: i32) Option(Handle) from "host_maybe_open";
                read = extern Fn (it: Handle) i32 from "host_read";
                probe = extern Fn (h: Option(Handle)) i32 from "host_probe";

                main = lambda () i32 => (
                  h = open(10);
                  a = maybe_open(20);
                  b = maybe_open(0);
                  read(h) + probe(a) + probe(b)
                );
                """)
        )
        ffi_unit = llvm_gen.emit(ffi_prog)
        self.assertIn("VoluteHostRef *out", ffi_unit.ffi)
        self.assertIn("host_open(", ffi_unit.ffi)
        self.assertIn("host_maybe_open(", ffi_unit.ffi)
        # Duplicate/colliding/reserved extern link names are `extern-signature` errors at the extern,
        # while compatible `Handle` + `Option(Handle)` share one `_ffi.c` wrapper.
        dedup_unit = llvm_gen.emit(
            compile_text(
                textwrap.dedent("""\
                    Handle = extern struct;
                    open = extern Fn (id: i32) Handle from "same_open";
                    try_open = extern Fn (id: i32) Option(Handle) from "same_open";
                    main = lambda () => (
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
            'f = extern Fn (x: i32) unit from "dup";\n'
            'g = extern Fn (x: i64) unit from "dup";\n'
            "main = lambda () => (f(1); g(1));",
            "H = extern struct;\n"
            'f = extern Fn () H from "dup";\n'
            'g = extern Fn () i32 from "dup";\n'
            "main = lambda () => (_ = f(); _ = g(); ());",
            "H = extern struct;\n"
            'f = extern Fn (x: i32) H from "dup";\n'
            'g = extern Fn (x: i64) H from "dup";\n'
            "main = lambda () => (_ = f(1); _ = g(1); ());",
            'f = extern Fn () unit from "return";\nmain = lambda () => f();',
            'f = extern Fn () unit from "volute_main";\nmain = lambda () => f();',
            'f = extern Fn () unit from "volute_ffi_0";\nmain = lambda () => f();',
        )
        for bad in bad_externs:
            with self.subTest(bad_extern=bad), self.assertRaises(UserError) as raised:
                llvm_gen.emit(compile_text(bad))
            self.assertEqual(raised.exception.id, "extern-signature")
            self.assertGreater(raised.exception.loc.span.beg.offset, 0)

        # Internal function whose sanitized name matches an extern link_name does not collide.
        collide_unit = llvm_gen.emit(
            compile_text(
                textwrap.dedent("""\
                    call = extern Fn () unit from "volute_bar";
                    bar = lambda () => call();
                    main = lambda () => bar();
                    """)
            )
        )
        self.assertIn('declare void @"volute_bar"()', collide_unit.ir)
        self.assertIn('define internal tailcc void @"volute_bar_1"()', collide_unit.ir)

        # `returns_never` functions and calls terminate blocks with `unreachable` (no `ret void`).
        never_unit = llvm_gen.emit(
            compile_text(
                textwrap.dedent("""\
                    die = extern Fn () never from "host_die";
                    S = struct { x: i32 };
                    wrap = lambda () never => die();
                    pick = lambda (c: bool) S => if (c) wrap() else S { x = 1 };
                    main = lambda () S => pick(false);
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
            seed = extern Fn () {IO} u64 from "host_seed";
            ends = lambda (it: Wide) {IO} u64 => it.a + it.i + seed();
            both = lambda (a: u64, b: u64) {IO} u64 => a + b + seed();
            main = lambda () {IO} u64 => (
              n = seed();
              both(ends(Wide { a = n, b = n, c = n, d = n, e = n, f = n, g = n, h = n, i = n }), n)
            );
            """)
        unit = llvm_gen.emit(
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
        elsewhere = llvm_gen.emit(
            compile_text(program, vocab.build_config("x86_64-unknown-linux-gnu"))
        )
        self.assertNotIn("i128 undef", elsewhere.ir)

    def test_entry_result_has_a_drop_for_its_c_caller(self) -> None:
        def unit_of(result: str, value: str) -> llvm.Unit:
            return llvm_gen.emit(
                compile_text(f"main = lambda () {result} => {value};\n")
            )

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
            make = lambda (n: i32) Span(i32) =>
              span.set(span.set(span.alloc(3, n), 1, n + 10), 2, n + 20);
            both = lambda (p: Ptr(i32), s: Span(i32)) i32 => (
              _ = p;
              s[0] + s[1] + s[2]
            );
            use_ptr = lambda (p: Ptr(Text)) {IO} => (
              _ = p;
              print("used\\n")
            );
            branch_raw = lambda (cond: bool) {IO} => (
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
            if isinstance(stmt, anf.Call) and "use_ptr" in stmt.callee
        )
        use = branch_raw.body[use_at]
        assert isinstance(use, anf.Call)
        self.assertEqual(len(use.live_rc), 2)
        self.assertEqual(
            [type(stmt) for stmt in branch_raw.body[use_at + 1 :]],
            [anf.Drop, anf.Drop, anf.Return],
        )

    def test_phase5_optimizations(self) -> None:
        # 1. Nullable-pointer optimization (`Option(Arc(T))`, `Option(Cont(T))`,
        #    and custom non-empty-first 2-case enum = 8-byte scalar `"ptr"`).
        nullable_decls = textwrap.dedent("""\
            Maybe = enum { Just { value: Arc(i64) }, Empty };

            PairOpt = struct { opt: Option(Arc(i64)), n: i64 };
            PairMaybe = struct { m: Maybe, n: i64 };

            touch = lambda (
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

            build = lambda (n: i64, acc: Arc(List)) Arc(List) =>
              if (n <= 0)
                acc
              else
                build(n - 1, arc.new(List.Cons { head = n, tail = acc }));

            lmap = lambda (xs: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { head, tail } =>
                  arc.new(List.Cons { head = head + 1, tail = lmap(tail) }),
              };

            lfilter = lambda (xs: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { head, tail } =>
                  if (head % 2 == 0)
                    arc.new(List.Cons { head = head, tail = lfilter(tail) })
                  else
                    lfilter(tail),
              };

            lappend = lambda (xs: Arc(List), ys: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => ys,
                List.Cons { head, tail } =>
                  arc.new(List.Cons { head = head, tail = lappend(tail, ys) }),
              };

            even_map = lambda (xs: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { head, tail } =>
                  arc.new(List.Cons { head = head + 1, tail = odd_map(tail) }),
              };

            odd_map = lambda (xs: Arc(List)) Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { head, tail } =>
                  arc.new(List.Cons { head = head + 2, tail = even_map(tail) }),
              };

            lsum = lambda (xs: Arc(List), acc: i64) i64 =>
              match (arc.get(xs)) {
                List.Nil => acc,
                List.Cons { head, tail } => lsum(tail, acc + head),
              };

            inc_tree = lambda (t: Arc(Tree)) Arc(Tree) =>
              match (arc.get(t)) {
                Tree.Leaf { v } => arc.new(Tree.Leaf { v = v + 1 }),
                Tree.Node { left, right } =>
                  arc.new(Tree.Node { left = inc_tree(left), right = inc_tree(right) }),
              };

            sum_tree = lambda (t: Arc(Tree)) i64 =>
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
                isinstance(s, anf.ConstArc)
                for s in anf.statements(by_name["main"].body)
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
            stmts = list(anf.statements(by_name[fn_name].body))
            self.assertTrue(any(isinstance(s, anf.DropReuse) for s in stmts))
            self.assertTrue(
                any(
                    isinstance(s, anf.WriteArcHole) and s.reuse is not None
                    for s in stmts
                )
            )
            self.assertTrue(any(isinstance(s, anf.TailCall) for s in stmts))
        # `inc_tree` also TRMC-specializes its right spine (`inc_tree$into`), reusing
        # `DropReuse` tokens via BOTH `AllocArc(reuse=...)` (Leaf) and `WriteArcHole(reuse=...)` (Node)!
        inc_stmts = list(anf.statements(by_name["inc_tree$into"].body))
        self.assertTrue(any(isinstance(s, anf.DropReuse) for s in inc_stmts))
        self.assertTrue(
            any(isinstance(s, anf.AllocArc) and s.reuse is not None for s in inc_stmts)
        )
        self.assertTrue(
            any(
                isinstance(s, anf.WriteArcHole) and s.reuse is not None
                for s in inc_stmts
            )
        )
        # `lmap` keeps `xs` owned (for reuse) and `lsum` keeps `xs` owned (for TCO).
        self.assertEqual(by_name["lmap"].borrowed_params, ())
        self.assertEqual(by_name["lsum"].borrowed_params, ())

        # 3. TCO-preserving borrowed parameters: zero `Retain` at call sites & `TailCall` preserved,
        #    plus mixed borrowed + owned same-variable call.
        borrow_decls = textwrap.dedent("""\
            sum_at = lambda (s: Span(i64), i: usize, acc: i64) i64 =>
              if (i >= span.len(s)) acc else sum_at(s, i + 1, acc + s[i]);

            mix = lambda (borrowed: Span(i64), owned: Span(i64)) i64 => (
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
            any(isinstance(s, anf.TailCall) for s in anf.statements(sum_fn.body))
        )
        self.assertEqual(mix_fn.borrowed_params, (mix_fn.param_locals[0],))
        # Calling `sum_at(s, ...)` twice retains nothing; only `mix(s, s)` retains, once.
        main_retains = [
            s for s in anf.statements(b_fns["main"].body) if isinstance(s, anf.Retain)
        ]
        self.assertEqual(len(main_retains), 1)

    def test_codebase_review_regressions(self) -> None:
        # 1. Unused named parameters raise `unused-parameter`; `_`, `_ = p;`, and
        #    `Phantom(p)` satisfy the check.
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                "f = lambda (x: i32, y: i32) i32 => x;\nmain = lambda () => ();"
            )
        self.assertEqual(raised.exception.id, "unused-parameter")

        compile_text(
            textwrap.dedent("""\
                Tagged = lambda (T: Type) => struct { raw: i32, tag: Phantom(T) };
                Sized = lambda (n: usize) => struct { raw: i32, tag: Phantom(n) };
                f = lambda (_: i32, y: i32) i32 => (_ = y; 1);
                main = lambda () => (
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
                "Box = lambda (T: Type) => struct { value: T };\n"
                "main = lambda () Box(Box(Type)) => Box(Box(Type)) { value = Box(Type) { value = i32 } };"
            )
        self.assertEqual(raised.exception.id, "invalid-entry")
        # However many types come before it, a `Type` inside is found.
        wide = "".join(f"N{i} = struct {{ a: i32 }};\n" for i in range(64))
        fields = ", ".join(f"f{i}: N{i}" for i in range(64))
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                wide + "Box = lambda (T: Type) => struct { value: T };\n"
                f"Wide = lambda (T: Type) => struct {{ {fields}, last: Box(T) }};\n"
                "main = lambda () Wide(Type) => trap();"
            )
        self.assertEqual(raised.exception.id, "invalid-entry")

        with self.assertRaises(UserError) as raised:
            elaborate_text(
                "bad = lambda [T: Type] (x: T, y: Option(T)) => if (true) x else y;\n"
                "main = lambda () => ();"
            )
        self.assertEqual(raised.exception.id, "type-mismatch")

        # 3. `Matcher` unit/bool checks, duplicate field rejection, exhaustive empty enum.
        for bad, expected_id in (
            ("main = lambda () => match (1) { () => 1 };", "pattern-mismatch"),
            (
                "main = lambda () => match (1) { true => 1, _ => 2 };",
                "pattern-mismatch",
            ),
            (
                "P = struct { x: i32, y: i32 };\n"
                "f = lambda (p: P) i32 => match (p) { P { x = a, x = b } => a + b };\n"
                "main = lambda () => ();",
                "duplicate-name",
            ),
        ):
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                elaborate_text(bad)
            self.assertEqual(raised.exception.id, expected_id)

        compile_text(
            "Empty = enum {};\n"
            "absurd = lambda (e: Empty) i32 => match (e) {};\n"
            "main = lambda () => (_ = absurd; ());"
        )

        # 4. Orphan bypass via `impl` field and non-struct anonymous `impl` rejected.
        with self.assertRaises(UserError) as raised:
            load_program(
                {
                    "app/main.volute": textwrap.dedent("""\
                        Wrap = struct { impl eq: Eq(i32) };
                        impl _ = Wrap { eq = Eq(i32) { eq = lambda (_, _) => false } };
                        main = lambda () => ();
                        """)
                }
            )
        self.assertEqual(raised.exception.id, "orphan-impl")

        with self.assertRaises(UserError) as raised:
            load_program({"app/main.volute": "impl _ = 42;\nmain = lambda () => ();"})
        self.assertEqual(raised.exception.id, "orphan-impl")

        # 5. Deep nested `Eq(Option^20(i32))` does not hit exponential search blowup.
        nested_opt = "Option(" * 20 + "i32" + ")" * 20
        elaborate_text(
            f"eq_deep = lambda (a: {nested_opt}, b: {nested_opt}) bool => a == b;\n"
            "main = lambda () => ();"
        )

        # 6. `main = trap` (`invalid-entry`), static trap in field decl, `array.fill` cap,
        #    and extern ABI rejections.
        for bad, expected_id in (
            ("main = trap;", "invalid-entry"),
            (
                "S = struct { a: Arr(i32, 1 / 0) };\nmain = lambda () => (_ = S; ());",
                "not-comptime",
            ),
            (
                "main = lambda () => (_ = array.fill(10000000000, 0); ());",
                "array-too-long",
            ),
            (
                'f = extern Fn () Arr(i64, 10000000000000000000) from "f";\n'
                "main = lambda () => (_ = f(); ());",
                "array-too-long",
            ),
            (
                'f = extern Fn (x: Arc(i32)) unit from "f";\nmain = lambda () => f(arc.new(1));',
                "extern-signature",
            ),
            (
                "main = lambda () => (_ = the(u8, -0); ());",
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
                spin = lambda (n: i64, box: Arc(i64)) never =>
                  spin(n + arc.get(box), arc.new(n));

                main = lambda () Arc(i64) => (
                  a = arc.new(the(i64, 1));
                  b = a;
                  if (a == b) spin(0, a) else b
                );
                """)
        )
        by_name = {f.name: f for f in never_prog.functions}
        self.assertTrue(
            any(
                isinstance(s, anf.TailCall)
                for s in anf.statements(by_name["spin"].body)
            )
        )
        ir_text = llvm_gen.emit(never_prog).ir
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
            Log = struct { write: Fn (message: Text) unit };
            Clock = struct { now: Fn () i32 };
            Read = lambda (n: usize) => struct { read: Fn () Arr(u8, n) };
            BoxFn = struct { inner: Fn () unit };
            Wrap = struct { b: BoxFn };
            """)
        negative_cases = (
            # Second-class context bindings cannot be returned, passed, or stored.
            (
                "steal = lambda () {log: Log} Log => log;\nmain = lambda () => ();",
                "context-escape",
            ),
            (
                "hide = lambda (_: Log) unit => ();\n"
                "f = lambda () {log: Log} unit => hide(log);\n"
                "main = lambda () => ();",
                "context-escape",
            ),
            (
                "f = lambda () Log => (\n"
                "  impl log = Log { write = lambda (_) => () };\n"
                "  log\n"
                ");\n"
                "main = lambda () => ();",
                "context-escape",
            ),
            # Taking an operation field as a value preserves `{Log}` in its type.
            (
                "pick = lambda () {log: Log} Fn (s: Text) unit => log.write;\n"
                "main = lambda () => ();",
                "type-mismatch",
            ),
            # Reading a non-function field that holds a function is rejected.
            (
                "leak = lambda () {w: Wrap} BoxFn => w.b;\nmain = lambda () => ();",
                "context-escape",
            ),
            # Closures never capture local `impl` handlers.
            (
                'greet = lambda () {Log} unit => write("hi");\n'
                "escape = lambda () Fn () unit => (\n"
                "  impl _ = Log { write = lambda (_) => () };\n"
                "  lambda () => greet()\n"
                ");\n"
                "main = lambda () => ();",
                "missing-implementation",
            ),
            # Ordinary struct construction does NOT close over outer `{IO}`.
            (
                "bad = lambda () {IO} Log => Log { write = print };\nmain = lambda () => ();",
                "type-mismatch",
            ),
            # `IO` is unconstructible.
            ("main = lambda () => (impl _ = IO {}; ());", "not-a-struct"),
            # Ambiguous unqualified operation across two context capabilities.
            (
                "f = lambda () {Read(4), Read(8)} => (_ = read(); ());\nmain = lambda () => ();",
                "ambiguous-field",
            ),
            # `main` accepts only `()` or `() {IO}`.
            ("main = lambda () {Log} unit => ();", "invalid-entry"),
            # `extern` accepts at most `{IO}`.
            (
                'ext = extern Fn () {Log} unit from "ext";\nmain = lambda () => ();',
                "extern-signature",
            ),
            # `trust` discharges only `IO`, never user effects like `Log`.
            (
                'f = lambda () unit => trust(lambda () {Log | IO} => (write("a"); print("b")));\n'
                "main = lambda () => ();",
                "missing-implementation",
            ),
            # Global anonymous `impl` does not pollute module scope with field names.
            (
                "Named = struct { who: Fn () Text };\n"
                'impl _ = Named { who = lambda () => "volute" };\n'
                "main = lambda () => (_ = who(); ());",
                "missing-symbol",
            ),
            # Compile-time functions cannot require `IO`.
            (
                "bad_ct = lambda [T: Type] {IO} => T;\nmain = lambda () => ();",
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
                show_val = lambda [T: Type] (it: T) {Display(T)} Text => display(it);
                show_int = lambda () Fn (x: i32) Text => lambda (x) => show_val(x);

                # `Pure | Log == Log` and `Log | Pure == Log`.
                f_left = lambda () {Pure | Log} unit => write("a");
                f_right = lambda () {Log | Pure} unit => write("b");
                takes_log = lambda (g: Fn () {Log} unit) {Log} unit => g();

                both = lambda [E: Type] (f: Fn () {E} unit, g: Fn () {E} unit) {E} unit => (
                  f();
                  g()
                );

                reverse_ord = Ord(i32) {
                  eq = Eq(i32) { eq = lambda (a, b) => a == b },
                  lt = lambda (a, b) => b < a,
                };

                io_helper = lambda (x: i32) {IO} i32 => (
                  print(fmt("{}\\n", x));
                  x + 1
                );

                main = lambda () {IO} unit => (
                  _ = show_int()(7);
                  impl _ = Log { write = print };
                  impl _ = Clock { now = lambda () => 1 };
                  takes_log(f_left);
                  takes_log(f_right);
                  both(lambda () {Log} => write("l"), lambda () {Clock} => (_ = now();));
                  both(lambda () {Clock} => (_ = now();), lambda () {Log} => write("r"));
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
        ir_text = llvm_gen.emit(program).ir
        self.assertIn('define internal tailcc i32 @"volute_io_helper"(i32 %', ir_text)

    def test_implicits_review_regressions(self) -> None:
        # 1. Derived instances built from run-time instances (closure `$ctx` and
        #    local `impl` capturing run-time values) compile cleanly.
        compile_text(
            textwrap.dedent("""\
                Named = lambda (T: Type) => struct { who: Fn (it: T) Text };
                Dog = struct { tag: i32 };
                Pair = lambda (A: Type, B: Type) => struct { first: A, second: B };
                impl _ = lambda [A: Type, B: Type] {a: Named(A), b: Named(B)} => Named(Pair(A, B)) {
                  who = lambda (p) => fmt("{}+{}", a.who(p.first), b.who(p.second)),
                };
                name_of = lambda [T: Type] (x: T) {n: Named(T)} Text => n.who(x);

                apply_map = lambda [A: Type, B: Type, E: Type] (x: A, f: Fn (a: A) {E} B) {E} B => f(x);
                show_arc = lambda [T: Type] (x: Arc(T)) {Display(T)} Text => apply_map(x, lambda (v) => fmt("{}", v));

                run_local = lambda (prefix: Text) Text => (
                  impl q = Named(Dog) { who = lambda (d) => fmt("{}:{}", prefix, d.tag) };
                  name_of(Pair(Dog, Dog) { first = Dog { tag = 1 }, second = Dog { tag = 2 } })
                );

                main = lambda () => (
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
                Log = struct { write: Fn (message: Text) unit };
                step = lambda (x: i32, k: Cont(i32)) {Log, IO} => (
                  write("s");
                  cont.resume(k, x + 1)
                );
                via_closure = lambda (cb: Fn (x: i32, k: Cont(i32)) {Log, IO} unit) {Log, IO} i32 =>
                  await cb(1);
                main = lambda () {IO} => (
                  task.run(
                    task.start(
                      lambda () {IO} => (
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
                    get = lambda () {IO} usize => 4;
                    f = lambda () {IO} => (
                      n = get();
                      xs = array.fill(n, 0);
                      _ = xs;
                      ()
                    );
                    main = lambda () {IO} => f();
                    """)
            )
        self.assertEqual(raised.exception.id, "not-comptime")

        # 4. Mixed static-only capability (`Functor(F)`) beside a run-time handler (`Log`).
        compile_text(
            textwrap.dedent("""\
                Log = struct { write: Fn (message: Text) unit };
                Box = lambda (T: Type) => struct { value: T };
                Functor = lambda (F: Fn (A: Type) Type) => struct {
                  fmap: Fn [A: Type, B: Type] (xs: F(A), f: Fn (a: A) B) F(B),
                };
                impl _ = Functor(Box) {
                  fmap = lambda [A: Type, B: Type] (xs, f) => Box(B) { value = f(xs.value) },
                };
                traverse = lambda [F: Fn (A: Type) Type, A: Type] (xs: F(A)) {Functor(F), Log} F(A) => (
                  write("traversing");
                  fmap(xs, lambda (x) => x)
                );
                run_log = lambda (prefix: Text) {IO} Box(i32) => (
                  impl _ = Log { write = lambda (m) => print(fmt("{}:{}", prefix, m)) };
                  traverse(Box(i32) { value = 7 })
                );
                main = lambda () {IO} => (_ = run_log("p"); ());
                """)
        )

        # 5. Pure typeclass leaf beside `IO` can size a type; `IO` leaf beside it cannot.
        sized_header = textwrap.dedent("""\
            Sized = lambda (T: Type) => struct { size: Fn (it: T) usize };
            Tag = struct {};
            impl _ = Sized(Tag) { size = lambda (_) => 4 };
            get_io = lambda () {IO} usize => 4;
            """)
        compile_text(
            sized_header
            + textwrap.dedent("""\
                f = lambda [T: Type] (x: T) {s: Sized(T), IO} unit => (
                  n = s.size(x);
                  xs = array.fill(n, 0);
                  _ = xs;
                  print("ok")
                );
                main = lambda () {IO} => f(Tag {});
                """)
        )
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                sized_header
                + textwrap.dedent("""\
                    bad = lambda [T: Type] (_: T) {Sized(T), IO} unit => (
                      n = get_io();
                      xs = array.fill(n, 0);
                      _ = xs;
                      ()
                    );
                    main = lambda () {IO} => bad(Tag {});
                    """)
            )
        self.assertEqual(raised.exception.id, "not-comptime")

        # 6. `satisfy_provider_field` preserves stuck `Same` checks on static values.
        with self.assertRaises(UserError) as raised:
            compile_text(
                textwrap.dedent("""\
                    Reader = lambda (n: usize) => struct { read: Fn () {IO} Arr(u8, n) };
                    fetch = lambda () {IO} Arr(u8, 4) => [the(u8, 1), 2, 3, 4];
                    use_reader = lambda (n: usize) {IO} Arr(u8, n) => (
                      impl r = Reader(n) { read = fetch };
                      r.read()
                    );
                    main = lambda () {IO} => (_ = use_reader(8); ());
                    """)
            )
        self.assertEqual(raised.exception.id, "type-mismatch")

        # 7. `main` with parameters and a dependent curly pack reports `invalid-entry`.
        with self.assertRaises(UserError) as raised:
            elaborate_text("main = lambda [T: Type] () {Display(T)} => ();")
        self.assertEqual(raised.exception.id, "invalid-entry")

        # 8. Coercing a function requiring a twice-derived instance over `T` keeps `env`.
        compile_text(
            textwrap.dedent("""\
                show2 = lambda [T: Type] (x: Arc(Arc(T))) {Display(Arc(Arc(T)))} Text => display(x);
                apply = lambda [A: Type, E: Type] (x: A, f: Fn (a: A) {E} Text) {E} Text => f(x);
                f = lambda [T: Type] (x: Arc(Arc(T))) {Display(T)} Text => apply(x, show2);
                main = lambda () => (_ = f(arc.new(arc.new(5))); ());
                """)
        )

        # 9. `key_of_at` assigns the same key to `Fn () {E} Fn (n: usize) Arr(u8, n)`
        #    at `E = Pure` and `Fn () Fn (n: usize) Arr(u8, n)`.
        key_prog = compile_text(
            textwrap.dedent("""\
                id_ty = lambda (T: Type, x: i32) i32 => (
                  _ = the(Phantom(T), phantom);
                  x
                );
                with_e = lambda (E: Type) => Fn () {E} Fn (n: usize) Arr(u8, n);
                plain = Fn () Fn (n: usize) Arr(u8, n);
                main = lambda () => (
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
                Box = lambda (T: Type) => struct { value: T };
                OnlyEq = struct { v: i32 };
                impl _ = Eq(OnlyEq) { eq = lambda (a, b) => a.v == b.v };
                impl _ = lambda [T: Type] {e: Eq(T)} => Eq(Box(T)) {
                  eq = lambda (a, b) => e.eq(a.value, b.value),
                };
                impl _ = lambda [T: Type] {o: Ord(T)} => Ord(Box(T)) {
                  eq = Eq(Box(T)) { eq = lambda (a, b) => o.eq.eq(a.value, b.value) },
                  lt = lambda (a, b) => o.lt(a.value, b.value),
                };
                apply_eq = lambda [A: Type, E: Type] (x: A, f: Fn (a: A) {E} bool) {E} bool => f(x);
                check_box = lambda (a: Box(OnlyEq), b: Box(OnlyEq)) bool => apply_eq(a, lambda (x) => x == b);
                main = lambda () => (_ = check_box(Box(OnlyEq) { value = OnlyEq { v = 1 } }, Box(OnlyEq) { value = OnlyEq { v = 1 } }); ());
                """)
        )

        # 11. Chained field access `o.eq.eq(a, b)` on a named context works, while
        #     returning `o.eq` as a value is still rejected as `context-escape`.
        compile_text(
            textwrap.dedent("""\
                same = lambda [T: Type] (a: T, b: T) {o: Ord(T)} bool => o.eq.eq(a, b);
                main = lambda () => (_ = same(1, 1); ());
                """)
        )
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                "leak = lambda [T: Type] () {o: Ord(T)} Eq(T) => o.eq;\nmain = lambda () => ();"
            )
        self.assertEqual(raised.exception.id, "context-escape")

        # 12. Failing `And` goals report the failing leaf with its own error kind.
        with self.assertRaises(UserError) as raised:
            elaborate_text(
                textwrap.dedent("""\
                    show = lambda [T: Type] (x: T) {Display(T), IO} unit => print(display(x));
                    main = lambda () => show(1);
                    """)
            )
        self.assertEqual(raised.exception.id, "missing-implementation")
        self.assertIn("no instance of IO", str(raised.exception))

        with self.assertRaises(UserError) as raised:
            elaborate_text(
                textwrap.dedent("""\
                    Tag = struct {};
                    impl a = Display(Tag) { display = lambda (_) => "a" };
                    impl b = Display(Tag) { display = lambda (_) => "b" };
                    show = lambda [T: Type] (x: T) {Display(T), IO} unit => print(display(x));
                    main = lambda () {IO} => show(Tag {});
                    """)
            )
        self.assertEqual(raised.exception.id, "overlapping-impls")
        self.assertIn("Display(Tag)", str(raised.exception))

    def test_register_returns_for_small_aggregates(self) -> None:
        unit = llvm_gen.emit(
            compile_text(
                textwrap.dedent("""\
                Pair = struct { a: u64, b: u64 };
                Triple = struct { a: u64, b: u64, c: u64 };
                Quad = struct { a: u64, b: u64, c: u64, d: u64 };
                mk_pair (x: u64) Pair = Pair { a = x, b = x + 1 };
                mk_triple (x: u64) Triple = Triple { a = x, b = x + 1, c = x + 2 };
                mk_quad (x: u64) Quad = Quad { a = x, b = x + 1, c = x + 2, d = x + 3 };
                rec_pair (n: u64, a: u64, b: u64) Pair =
                  if (n == 0) Pair { a = a, b = b } else rec_pair(n - 1, b, a + b);
                main () Pair = (
                  p = mk_pair(1);
                  t = mk_triple(p.a);
                  q = mk_quad(t.c);
                  rec_pair(4, q.a, q.d)
                );
                """)
            )
        )
        # 2-word and 3-word internal functions return directly in registers.
        self.assertIn("define internal tailcc {i64, i64} @", unit.ir)
        self.assertIn("define internal tailcc {i64, i64, i64} @", unit.ir)
        self.assertIn("musttail call tailcc {i64, i64} @", unit.ir)
        # 4-word aggregates (> 24 bytes) and exported `volute_main` keep slot returns.
        self.assertIn('define internal tailcc void @"volute_mk_quad"(ptr ', unit.ir)
        self.assertIn('define void @"volute_main"(ptr ', unit.ir)

    def test_escape_analysis_stack_arcs_and_non_atomic_rc(self) -> None:
        # 1. Local capturing helper, direct `arc.new`, `Arc` inside structs/enums/
        #    arrays/nested `Arc`s, and non-mutated `Span`s all promote to stack
        #    allocation; thread-local `Arc` and `Span` drop atomic RC completely.
        prog = compile_text(
            textwrap.dedent("""\
            Node = enum { Nil, Cons { head: i32, tail: Arc(Node) } };
            Pair = struct { a: Arc(i32), b: Arc(i32) };
            Tagged = enum { Empty, One { item: Arc(i32) }, Two { x: i32, y: Arc(i32) } };

            sum_with (n: i32) i32 = (
              step (k: i32, acc: i32) i32 =
                if (k == 0) acc else step(k - 1, acc + n);
              step(4, 0)
            );
            read_box (b: Arc(i32)) i32 = arc.get(b);
            read_pair (p: Pair) i32 = arc.get(p.a) + arc.get(p.b);
            read_opt (o: Option(Arc(i32))) i32 =
              match (o) {
                Option(Arc(i32)).None => 0,
                Option(Arc(i32)).Some { value } => arc.get(value),
              };
            read_tagged (t: Tagged) i32 =
              match (t) {
                Tagged.Empty => 0,
                Tagged.One { item } => arc.get(item),
                Tagged.Two { x, y } => x + arc.get(y),
              };
            sum_span (s: Span(i32)) i32 = s[0] + s[1];

            use_local_arc (x: i32) i32 = read_box(arc.new(x));
            use_struct (x: i32) i32 =
              read_pair(Pair { a = arc.new(x), b = arc.new(x + 1) });
            use_nullable_enum (x: i32) i32 =
              read_opt(Option(Arc(i32)).Some { value = arc.new(x) });
            use_tagged_enum (x: i32) i32 =
              read_tagged(Tagged.Two { x = x, y = arc.new(x + 2) });
            use_array_and_nested (x: i32) i32 = (
              arr = [arc.new(x), arc.new(x + 1)];
              nested = arc.new(arc.new(x + 2));
              arc.get(arr[0]) + arc.get(arr[1]) + arc.get(arc.get(nested))
            );
            use_local_list (x: i32) i32 = (
              xs = arc.new(Node.Cons { head = x, tail = arc.new(Node.Nil) });
              ys = xs;
              match (arc.get(ys)) {
                Node.Nil => 0,
                Node.Cons { head, tail } => (
                  _ = tail;
                  head
                ),
              }
            );
            use_stack_spans (x: i32) i32 = (
              s1 = array.span([x, x + 1, x + 2]);
              s2 = span.alloc(4, x);
              sub = span.subspan(s1, 1, 2);
              sum_span(sub) + sum_span(s2)
            );
            use_mutated_span (x: i32) i32 = (
              s = span.alloc(4, x);
              t = span.set(s, 0, x + 1);
              t[0]
            );
            main () i32 =
              sum_with(3)
              + use_local_arc(4)
              + use_struct(5)
              + use_nullable_enum(6)
              + use_tagged_enum(7)
              + use_array_and_nested(8)
              + use_local_list(9)
              + use_stack_spans(10)
              + use_mutated_span(11);
            """)
        )
        fn_by_name = {fn.name: fn for fn in prog.functions}
        for name in (
            "sum_with",
            "use_local_arc",
            "use_struct",
            "use_nullable_enum",
            "use_tagged_enum",
            "use_array_and_nested",
            "use_local_list",
        ):
            allocs = [
                s
                for s in anf.statements(fn_by_name[name].body)
                if isinstance(s, anf.AllocArc)
            ]
            self.assertTrue(allocs, f"expected AllocArc in {name}")
            self.assertTrue(
                all(s.stack for s in allocs),
                f"expected all AllocArc in {name} to be stack-allocated",
            )
        stack_span_stmts = list(anf.statements(fn_by_name["use_stack_spans"].body))
        self.assertTrue(
            any(isinstance(s, anf.ArrayToSpan) and s.stack for s in stack_span_stmts)
        )
        self.assertTrue(
            any(
                isinstance(s, anf.SpanAlloc) and s.stack_len == 4
                for s in stack_span_stmts
            )
        )
        mut_span_stmts = list(anf.statements(fn_by_name["use_mutated_span"].body))
        self.assertTrue(
            all(
                s.stack_len is None
                for s in mut_span_stmts
                if isinstance(s, anf.SpanAlloc)
            )
        )
        self.assertTrue(all(not box.atomic for box in prog.boxes))
        self.assertTrue(all(not buf.atomic for buf in prog.span_bufs))
        ir_text = llvm_gen.emit(prog).ir
        self.assertNotIn("atomicrmw", ir_text)
        self.assertNotIn("fence acquire", ir_text)

        # 2. Soundness: when a callee projects and returns a field of a struct or
        #    enum, allocations stored into that container must stay heap-allocated.
        field_escape = compile_text(
            textwrap.dedent("""\
            Pair = struct { a: Arc(i32), b: Arc(i32) };
            get_a (p: Pair) Arc(i32) = p.a;
            unwrap_or (o: Option(Arc(i32)), fallback: Arc(i32)) Arc(i32) =
              match (o) {
                Option(Arc(i32)).None => fallback,
                Option(Arc(i32)).Some { value } => value,
              };
            call_escaping_field (x: i32) i32 = (
              a = get_a(Pair { a = arc.new(x), b = arc.new(x + 1) });
              b = unwrap_or(Option(Arc(i32)).Some { value = arc.new(x + 2) }, arc.new(0));
              arc.get(a) + arc.get(b)
            );
            main () i32 = call_escaping_field(5);
            """)
        )
        fn_field = next(
            fn for fn in field_escape.functions if fn.name == "call_escaping_field"
        )
        self.assertTrue(
            all(
                not s.stack
                for s in anf.statements(fn_field.body)
                if isinstance(s, anf.AllocArc)
            )
        )

        # 3. Allocations escaping to `volute_main`'s return, `extern`, or `Task`
        #    keep atomic RC (including nested child boxes).
        escaping = compile_text(
            textwrap.dedent("""\
            Inner = struct { v: i32 };
            Outer = struct { inner: Arc(Inner) };
            main () Arc(Outer) = arc.new(Outer { inner = arc.new(Inner { v = 7 }) });
            """)
        )
        self.assertTrue(all(box.atomic for box in escaping.boxes))
        self.assertIn("atomicrmw", llvm_gen.emit(escaping).ir)


if __name__ == "__main__":
    run_unittest()
