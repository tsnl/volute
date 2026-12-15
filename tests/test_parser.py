import tempfile
import unittest
from pathlib import Path

import tree_sitter
import tree_sitter_volute

from tests.helpers import run_cli
from volute import ast, ast_gen, source, vocab
from volute.cst_gen import Package, Parser
from volute.excepts import UserError

__all__ = ["ParserTests"]


#
# Tests
#


class ParserTests(unittest.TestCase):
    def test_parser_reuses_instance_and_keeps_sources_separate(self) -> None:
        reusable = Parser()
        engine = reusable.tree_sitter_parser
        first_source = source.File(Path("first.volute"), "first = 1;")
        second_source = source.File(Path("second.volute"), "second = 2;")
        first = ast_gen.lower_file(reusable.parse(first_source))
        with self.assertRaises(UserError) as raised:
            reusable.parse(source.File(Path("broken.volute"), "f = lambda () => [;"))
        second = ast_gen.lower_file(reusable.parse(second_source))
        self.assertIs(reusable.tree_sitter_parser, engine)
        self.assertIs(first.loc.source, first_source)
        self.assertIs(second.loc.source, second_source)
        self.assertEqual(first.bindings[0].name, "first")
        self.assertEqual(second.bindings[0].name, "second")
        self.assertEqual(raised.exception.loc.source.path, Path("broken.volute"))
        self.assertEqual(raised.exception.id, "invalid-syntax")

    def test_bindings_and_instances(self) -> None:
        file = parse_text(
            "answer = 42;\n"
            "impl _ = Shape(Square) { area = lambda (it) => it.side };\n"
            "impl named = Shape(Square) { area = lambda (_) => 0.0 };\n"
        )
        answer, anonymous, named = file.bindings
        self.assertEqual((answer.name, answer.is_impl), ("answer", False))
        self.assertEqual(expect(answer.value, ast.LiteralExpr).value, 42)
        self.assertEqual((anonymous.name, anonymous.is_impl), (None, True))
        self.assertEqual((named.name, named.is_impl), ("named", True))
        made = expect(anonymous.value, ast.ConstructionExpr)
        self.assertEqual(
            name_of(expect(made.type, ast.CallExpr).arguments[0]), "Square"
        )
        area = expect(made.fields[0].value, ast.LambdaExpr)
        self.assertEqual(made.fields[0].name, "area")
        # A parameter's type may be left to the type expected of the function,
        # and `_` binds nothing.
        assert area.round is not None
        self.assertEqual((area.round[0].name, area.round[0].type), ("it", None))
        ignored = expect(
            expect(named.value, ast.ConstructionExpr).fields[0].value, ast.LambdaExpr
        )
        assert ignored.round is not None
        self.assertIsNone(ignored.round[0].name)

    def test_literal_values_fmt_and_include_str(self) -> None:
        values = {
            "1": 1,
            "-128": -128,
            "2.5": 2.5,
            "-0.5": -0.5,
            "1e3": 1000.0,
            "true": True,
            "false": False,
            "()": None,
            '"a\\n\\u{1F41A}"': "a\n\N{SPIRAL SHELL}",
        }
        for text, value in values.items():
            with self.subTest(text=text):
                self.assertEqual(expect(parse_expr(text), ast.LiteralExpr).value, value)
        formatted = expect(parse_expr('fmt("a {} b {{}} {}", x, 2)'), ast.FmtExpr)
        self.assertEqual(formatted.pieces, ("a ", " b {} ", ""))
        self.assertEqual(name_of(formatted.arguments[0]), "x")
        included = expect(parse_expr('include_str("a.wgsl")'), ast.IncludeStrExpr)
        self.assertEqual(included.path, "a.wgsl")
        bytes_ = expect(parse_expr('include_bytes("a.spv")'), ast.IncludeBytesExpr)
        self.assertEqual(bytes_.path, "a.spv")
        failures = {
            'fmt("{}")': "argument-count",
            'fmt("{}", 1, 2)': "argument-count",
            'fmt("{0}", 1)': "invalid-format",
            '"\\q"': "invalid-escape",
            '"\\u{D800}"': "invalid-escape",
        }
        for text, id_ in failures.items():
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                parse_expr(text)
            self.assertEqual(raised.exception.id, id_)

    def test_functions_and_function_types(self) -> None:
        function = expect(
            parse_expr(
                "lambda [T: Type] (shape: T, _: i32) {s: Shape(T)} Text => s.area(shape)"
            ),
            ast.LambdaExpr,
        )
        self.assertEqual(
            [(p.name, p.type is not None) for p in function.square],
            [("T", True)],
        )
        assert function.round is not None
        self.assertEqual(
            [(p.name, p.type is not None) for p in function.round],
            [("shape", True), (None, True)],
        )
        assert function.curly is not None
        self.assertEqual(
            [(p.name, p.type is not None) for p in function.curly],
            [("s", True)],
        )
        self.assertEqual(name_of(function.result), "Text")
        # A function with only a square pack is a value for each choice of
        # its arguments.
        square_only = expect(parse_expr("lambda [T: Type] => Box(T)"), ast.LambdaExpr)
        self.assertIsNone(square_only.round)
        self.assertIsNone(square_only.curly)
        self.assertIsNone(square_only.result)
        # Conditional global instance: square + curly pack, no round pack.
        conditional = expect(
            parse_expr("lambda [T: Type] {Shape(T)} => Shape(Box(T))"), ast.LambdaExpr
        )
        self.assertIsNone(conditional.round)
        assert conditional.curly is not None
        self.assertEqual(
            [(p.name, p.type is not None) for p in conditional.curly], [(None, True)]
        )
        # After a square pack, a parenthesis opens the round pack.
        nullary = expect(parse_expr("lambda [T: Type] () => 1"), ast.LambdaExpr)
        self.assertEqual(nullary.round, ())
        self.assertEqual(len(nullary.square), 1)
        # A function type's result follows its packs, with no colon, and
        # runs as far right as it can.
        pi = expect(parse_expr("Fn (a: T, b: T) Fn (c: T) bool"), ast.FnExpr)
        assert pi.round is not None
        self.assertEqual([p.name for p in pi.round], ["a", "b"])
        self.assertEqual(name_of(expect(pi.result, ast.FnExpr).result), "bool")
        curried = expect(
            parse_expr("lambda (E: Type) => lambda (A: Type) => E"), ast.LambdaExpr
        )
        self.assertIsInstance(curried.body, ast.LambdaExpr)
        # Curly packs carry implicit context requirements (traits and effects).
        self.assertEqual(pi.curly, ())
        effectful = expect(
            parse_expr(
                "lambda [T: Type] (f: Fn (x: T) {E | IO} unit, x: T) {E | IO} => f(x)"
            ),
            ast.LambdaExpr,
        )
        assert effectful.curly is not None
        self.assertEqual(len(effectful.curly), 1)
        self.assertIsInstance(effectful.curly[0].type, ast.BinaryExpr)
        self.assertEqual([p.name for p in effectful.square], ["T"])
        assert effectful.round is not None
        self.assertEqual([p.name for p in effectful.round], ["f", "x"])
        handed = expect(effectful.round[0].type, ast.FnExpr)
        self.assertEqual(len(handed.curly), 1)
        # Parameter names may be omitted in `Fn` round packs, and mixed with
        # named dependent parameters.
        unnamed = expect(
            parse_expr(
                "Fn [T: Type] (n: usize, T, Arr(T, n), Fn (A) B, struct { x: i32 }, if (b) i32 else f64) Arr(T, n)"
            ),
            ast.FnExpr,
        )
        assert unnamed.round is not None
        self.assertEqual(
            [p.name for p in unnamed.round], ["n", None, None, None, None, None]
        )
        self.assertEqual(name_of(unnamed.round[1].type), "T")
        self.assertIsInstance(unnamed.round[2].type, ast.CallExpr)
        nested_fn = expect(unnamed.round[3].type, ast.FnExpr)
        assert nested_fn.round is not None
        self.assertEqual([p.name for p in nested_fn.round], [None])
        self.assertEqual(name_of(nested_fn.round[0].type), "A")
        self.assertIsInstance(unnamed.round[4].type, ast.StructExpr)
        self.assertIsInstance(unnamed.round[5].type, ast.IfExpr)
        # `!x` is still `not`.
        negated = expect(parse_expr("lambda (x: bool) => !x"), ast.LambdaExpr)
        self.assertIsNone(negated.curly)
        self.assertIsInstance(negated.body, ast.UnaryExpr)

    def test_structs_enums_and_externs(self) -> None:
        struct = expect(
            parse_expr("struct { impl eq: Eq(T), lt: Fn (a: T, b: T) bool }"),
            ast.StructExpr,
        )
        self.assertEqual(
            [(f.name, f.is_impl) for f in struct.fields], [("eq", True), ("lt", False)]
        )
        self.assertEqual(expect(parse_expr("struct {}"), ast.StructExpr).fields, ())
        enum = expect(
            parse_expr("enum { Nil, Cons { head: T, tail: Arc(List(T)) } }"),
            ast.EnumExpr,
        )
        self.assertEqual([c.name for c in enum.cases], ["Nil", "Cons"])
        self.assertEqual([f.name for f in enum.cases[1].fields], ["head", "tail"])
        self.assertIsInstance(parse_expr("extern struct"), ast.ExternStructExpr)
        extern = expect(
            parse_expr('extern Fn (text: Text) unit from "print"'), ast.ExternExpr
        )
        self.assertEqual((extern.link_name, extern.is_intrinsic), ("print", False))
        intrinsic = expect(
            parse_expr('intrinsic Fn [T: Type] (value: T) Arc(T) from "arc_new"'),
            ast.ExternExpr,
        )
        self.assertTrue(intrinsic.is_intrinsic)

    def test_calls_fields_indices_and_construction(self) -> None:
        # `x:f(a)` is `f(x, a)`.
        chain = expect(parse_expr("boxed.value:area():scale(2.0)"), ast.CallExpr)
        self.assertEqual(name_of(chain.function), "scale")
        inner = expect(chain.arguments[0], ast.CallExpr)
        self.assertEqual(name_of(inner.function), "area")
        self.assertEqual(expect(inner.arguments[0], ast.FieldExpr).member, "value")
        index = expect(parse_expr("xs[i + 1].len"), ast.FieldExpr)
        self.assertIsInstance(index.receiver, ast.IndexExpr)
        # A case is its enum, a dot and its name, then its fields.
        case = expect(
            parse_expr("List(i64).Cons { head = 1, tail = t }"), ast.ConstructionExpr
        )
        self.assertEqual(expect(case.type, ast.FieldExpr).member, "Cons")
        self.assertEqual([f.name for f in case.fields], ["head", "tail"])
        elements = expect(parse_expr("[1, 2, 3]"), ast.ArrayExpr).elements
        self.assertEqual(expect(elements[2], ast.LiteralExpr).value, 3)
        awaited = expect(parse_expr("await ops:add_one(5)"), ast.AwaitExpr)
        self.assertEqual(name_of(awaited.call.function), "add_one")

    def test_precedence_is_the_shape_of_the_grammar(self) -> None:
        shapes = {
            "a or b and c": ("or", "a", ("and", "b", "c")),
            "a == b < c": ("==", "a", ("<", "b", "c")),
            "a | b == c": ("==", ("|", "a", "b"), "c"),
            "a & 1 == 0": ("==", ("&", "a", 1), 0),
            "a ^ b & c": ("^", "a", ("&", "b", "c")),
            "a << 1 + 2": ("<<", "a", ("+", 1, 2)),
            "a - b - c": ("-", ("-", "a", "b"), "c"),
            "a + b * c": ("+", "a", ("*", "b", "c")),
            "-a * !b": ("*", ("-", "a"), ("!", "b")),
            "a - -1": ("-", "a", -1),
            "(a + b) * c": ("*", ("+", "a", "b"), "c"),
        }
        for text, shape in shapes.items():
            with self.subTest(text=text):
                self.assertEqual(shape_of(parse_expr(text)), shape)
        # A function, a function type and an `if` are no operand of an operator.
        for text in ("1 + if (c) 1 else 2", "a * lambda (x) => x", "f == Fn (x: T) T"):
            with self.subTest(text=text), self.assertRaises(UserError):
                parse_expr(text)

    def test_blocks_are_nested_bindings(self) -> None:
        block = expect(parse_expr("(a = f(); g(a); impl s = t; a)"), ast.LetExpr)
        self.assertEqual((block.name, block.is_impl), ("a", False))
        discard = expect(block.body, ast.LetExpr)
        self.assertIsNone(discard.name)
        instance = expect(discard.body, ast.LetExpr)
        self.assertEqual((instance.name, instance.is_impl), ("s", True))
        self.assertEqual(name_of(instance.body), "a")
        # A block that ends in `;` is the unit value, as the empty pair is.
        ended = expect(parse_expr("(f();)"), ast.LetExpr)
        self.assertIsNone(expect(ended.body, ast.LiteralExpr).value)
        self.assertIsNone(expect(parse_expr("()"), ast.LiteralExpr).value)
        self.assertEqual(name_of(parse_expr("(a)")), "a")
        hole = expect(parse_expr("(_ = f(); 1)"), ast.LetExpr)
        self.assertIsNone(hole.name)

    def test_function_definitions_are_lambdas(self) -> None:
        file = parse_text(
            "impl _ [T: Type] (x: T) {Log} i32 = 1;\n"
            "f (n: i32) i32 = (g (k: i32) = g(k); h = lambda () => 1; f(n));\n"
            "s = S { area (it) = it.side };"
        )
        instance, top, made = file.bindings
        signature = expect(instance.value, ast.LambdaExpr)
        self.assertTrue(instance.is_impl)
        self.assertEqual(len(signature.square), 1)
        self.assertIsNotNone(signature.curly)
        # A function in a block calls itself; one in a file or a field does not.
        function = expect(top.value, ast.LambdaExpr)
        self.assertIsNone(function.self_name)
        local = expect(function.body, ast.LetExpr)
        self.assertEqual(expect(local.value, ast.LambdaExpr).self_name, "g")
        value = expect(local.body, ast.LetExpr)
        self.assertIsNone(expect(value.value, ast.LambdaExpr).self_name)
        # A call and a definition share their start; a call is not a binding.
        with self.assertRaises(UserError):
            parse_text("f () = (f(1) = 2; 3);")
        construction = expect(made.value, ast.ConstructionExpr)
        field = expect(construction.fields[0].value, ast.LambdaExpr)
        self.assertIsNone(field.self_name)

    def test_conditions_and_matches(self) -> None:
        conditional = expect(parse_expr("if (a) 1 else if (b) 2 else 3"), ast.IfExpr)
        self.assertIsInstance(conditional.alternative, ast.IfExpr)
        match = expect(
            parse_expr(
                "match (p) {"
                " Point { x = 0, y } => 1,"
                " geo.Point { x } => 2,"
                " List(i64).Nil => 3,"
                " Shape.Circle { radius = -1.5 } => 4,"
                ' "text" => 5,'
                " () => 6,"
                " other => 7,"
                " _ => 8 }"
            ),
            ast.MatchExpr,
        )
        point, qualified, nil, circle, text, unit, other, hole = (
            arm.pattern for arm in match.arms
        )
        fields = expect(point, ast.DataPattern).fields
        assert fields is not None
        self.assertEqual(expect(fields[0].pattern, ast.LiteralPattern).value, 0)
        # A field alone binds the field to its own name.
        self.assertEqual(expect(fields[1].pattern, ast.BindPattern).name, "y")
        self.assertIsInstance(expect(qualified, ast.DataPattern).type, ast.FieldExpr)
        # A case alone matches whatever its fields hold.
        self.assertIsNone(expect(nil, ast.DataPattern).fields)
        radius = expect(circle, ast.DataPattern).fields
        assert radius is not None
        self.assertEqual(expect(radius[0].pattern, ast.LiteralPattern).value, -1.5)
        self.assertEqual(expect(text, ast.LiteralPattern).value, "text")
        self.assertIsNone(expect(unit, ast.LiteralPattern).value)
        self.assertEqual(expect(other, ast.BindPattern).name, "other")
        self.assertIsInstance(hole, ast.WildcardPattern)
        # The subject is in parentheses: `match p {` would construct a `p`.
        with self.assertRaises(UserError):
            parse_expr("match p { _ => 1 }")

    def test_derive_writes_an_instance(self) -> None:
        file = parse_text(
            "derive(Eq)\nPoint = struct { x: i32, y: i32 };\n"
            "derive(Eq)\nPair = lambda (A: Type, n: usize) => struct { left: A };\n"
            "derive(Eq)\nShape = enum { Empty, Circle { radius: f64 } };\n"
        )
        point, point_eq, pair, pair_eq, shape, shape_eq = file.bindings
        self.assertEqual(
            [b.name for b in (point, pair, shape)], ["Point", "Pair", "Shape"]
        )
        for derived in (point_eq, pair_eq, shape_eq):
            self.assertEqual((derived.name, derived.is_impl), (None, True))
        made = expect(point_eq.value, ast.ConstructionExpr)
        self.assertEqual(name_of(expect(made.type, ast.CallExpr).function), "Eq")
        self.assertEqual(made.fields[0].name, "eq")
        # A type that takes arguments needs an instance for each `Type` one.
        generic = expect(pair_eq.value, ast.LambdaExpr)
        self.assertIsNone(generic.round)
        self.assertEqual([p.name for p in generic.square], ["A", "n"])
        assert generic.curly is not None
        self.assertEqual([p.name for p in generic.curly], [None])
        compared = expect(shape_eq.value, ast.ConstructionExpr).fields[0].value
        self.assertIsInstance(expect(compared, ast.LambdaExpr).body, ast.MatchExpr)
        with self.assertRaises(UserError) as raised:
            parse_text("derive(Display)\nPoint = struct { x: i32 };")
        self.assertEqual(raised.exception.id, "not-derivable")
        with self.assertRaises(UserError) as raised:
            parse_text("derive(Eq)\nanswer = 42;")
        self.assertEqual(raised.exception.id, "not-derivable")

    def test_modules_and_prefix_cfg_attributes(self) -> None:
        file = parse_text(
            "export { Point, area }\n"
            "import {\n"
            "  geo.shapes { Circle, area }\n"
            "  geo.units\n"
            "  cfg(os = linux, arch = x86_64) host.linux { now }\n"
            "}\n"
            "cfg(os = linux)\n"
            'now = extern Fn () f64 from "linux_now";\n'
            "cfg(os = macos)\ncfg(arch = aarch64)\n"
            "derive(Eq)\nPoint = struct { x: i32 };\n"
        )
        assert file.export is not None
        self.assertEqual(file.export.names, ("Point", "area"))
        shapes, units, linux = file.imports
        self.assertEqual(
            (shapes.module, shapes.filter_names), ("geo.shapes", ("Circle", "area"))
        )
        # A module written alone is brought in under its last name.
        self.assertEqual((units.module, units.filter_names), ("geo.units", None))
        self.assertEqual(
            [(c.key, c.value) for c in linux.cfgs],
            [("os", "linux"), ("arch", "x86_64")],
        )
        now, point, point_eq = file.bindings
        self.assertEqual([(c.key, c.value) for c in now.cfgs], [("os", "linux")])
        # A guard on a binding also covers the instances it derives.
        for binding in (point, point_eq):
            self.assertEqual(
                [(c.key, c.value) for c in binding.cfgs],
                [("os", "macos"), ("arch", "aarch64")],
            )

    def test_zed_highlights_name_what_the_grammar_has(self) -> None:
        root = Path(__file__).parents[1]
        text = (root / "editors/zed/languages/volute/highlights.scm").read_text(
            encoding="utf-8"
        )
        language = tree_sitter.Language(tree_sitter_volute.language())
        query = tree_sitter.Query(language, text)
        tree = tree_sitter.Parser(language).parse(
            b"impl _ = Shape(Square) { area = lambda (it: f64) never => # spin\n"
            b' (s = include_str("a.wgsl"); it:area() + 1) };'
        )
        captures = tree_sitter.QueryCursor(query).captures(tree.root_node)
        spelled = {
            name: {(n.text or b"").decode() for n in nodes}
            for name, nodes in captures.items()
        }
        self.assertLessEqual({"impl", "include_str", "lambda"}, spelled["keyword"])
        self.assertLessEqual({"=", "+", "=>"}, spelled["operator"])
        self.assertEqual(spelled["comment"], {"# spin"})
        self.assertLessEqual({"f64", "never"}, spelled["type.builtin"])
        self.assertLessEqual({"Shape", "Square"}, spelled["type"])
        self.assertEqual(spelled["function.method"], {"area"})

    def test_invalid_syntax_has_location(self) -> None:
        for text in [
            # What the language no longer has.
            "struct A { x: i32 }",
            "f = lambda (x: i32) => let y = 1 in y;",
            "f = lambda (x: i32) => if x then 1 else 2;",
            "f = lambda (x: i32): i32 => x;",
            "x: i32 = 1;",
            "f = lambda (s: Shape) => Shape::Empty;",
            "f = lambda (s: Shape) => match s with | _ -> 1;",
            "f = lambda (x: i32) => x.f::<i32>();",
            "x = { a = 1 };",
            "x = 1",
            # What it never had.
            "f = lambda (x) => [1,,];",
            "f = lambda () => if (true) 1;",
            "x = y := 1;",
            "lambda = 1;",
            "impl = 1;",
        ]:
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                parse_text(text)
            self.assertEqual(raised.exception.loc.source.path, Path("test.volute"))
            self.assertEqual(raised.exception.id, "invalid-syntax")
        places = {
            "f = lambda () => (\n  x = 1\n  g(x)\n);\n": (2, "invalid syntax"),
            "f = lambda () =>\n  if (true || false) 1 else 2;": (2, "unexpected |"),
            "f = lambda () =>\n  g(1;": (2, "expected )"),
        }
        for text, (line, message) in places.items():
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                parse_text(text)
            self.assertEqual(raised.exception.loc.span.beg.line + 1, line)
            self.assertEqual(raised.exception.message, message)

    def test_file_reading_preserves_crlf_and_supplied_text(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.volute"
            path.write_bytes(b"f =\r\n  lambda () => 1;\r\n")
            file = ast_gen.lower_file(
                parser.parse(source.File(path, path.read_bytes().decode("utf-8")))
            )
            value = expect(file.bindings[0].value, ast.LambdaExpr).body
            self.assertEqual(value.loc.span.beg.line, 1)
            # Character column (0-based): `  lambda () => 1;` puts `1` at char 15.
            self.assertEqual(value.loc.span.beg.column, 15)
            self.assertEqual(file.loc.source.text.encode(), path.read_bytes())
            self.assertEqual(
                ast_gen.lower_file(parser.parse(source.File(path, ""))).bindings, ()
            )

    def test_cli_compile_writes_every_stage(self) -> None:
        path = Path(__file__).parents[1] / "examples/fibonacci.volute"
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out" / "fib.part"
            command = ["compile", str(path)]
            for bad_args in (
                command,
                [*command, "-o", str(output), "fibonacci"],
                [*command, "-o", str(output), "--target", "wasm32-unknown-unknown"],
                [*command, "-o", str(output), "--target", "x86_64--linux"],
                [*command, "-o", str(output), "--target", "x86_64-linux-windows"],
                [*command, "-o", str(output), "--arch", "x86_64"],
                [*command, "-o", str(output), "-O2"],
                [*command, "-o", str(output), "--emit", "ast"],
                ["build", str(path)],
                ["run", str(path)],
                [str(path)],
            ):
                with self.subTest(bad_args=bad_args):
                    self.assertEqual(run_cli(Path.cwd(), *bad_args).returncode, 2)
            result = run_cli(
                Path.cwd(),
                *command,
                "-o",
                str(output),
                "--target",
                "aarch64-apple-darwin",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            stage = output.with_name
            self.assertIn("File(", stage("fib.part.ast").read_text(encoding="utf-8"))
            self.assertIn(
                'target triple = "aarch64-apple-darwin"',
                stage("fib.part.ll").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "volute_runtime.h", stage("fib.part_ffi.c").read_text(encoding="utf-8")
            )
            self.assertIn("volute_run", stage("fib.part.h").read_text(encoding="utf-8"))

    def test_cli_resolves_packages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/math").mkdir(parents=True)
            (root / "app").mkdir()
            (root / "src/math/add.volute").write_text(
                "export { one }\none = lambda (x: i32) i32 => x + 1;\n",
                encoding="utf-8",
            )
            (root / "src/math.volute").write_text(
                "export { one, add }\nimport {\n  math.add { one }\n  math.add\n}\n",
                encoding="utf-8",
            )
            entry = root / "app/math.volute"
            entry.write_text(
                "import { math { one, add } }\n"
                "main = lambda () i32 => one(41) + add.one(0);\n"
                "other = lambda () i32 => 0;\n",
                encoding="utf-8",
            )
            compile_math = ("compile", "app/math.volute", "-o", "out/math")
            package = ("--dependency", "math", "--package", "math", "src")
            for extra in ((), ("--entry", "other")):
                result = run_cli(root, *compile_math, *extra, *package)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((root / "out/math.ll").is_file())
            # The entry imports from the packages it names, and from no other.
            undeclared = run_cli(root, *compile_math, "--package", "math", "src")
            self.assertEqual(undeclared.returncode, 1)
            self.assertIn("error[undeclared-dependency]", undeclared.stderr)
            # A package that is named is one that is given.
            for bad in (("--dependency", "math"), ("--package", "math")):
                usage = run_cli(root, *compile_math, *bad)
                self.assertEqual(usage.returncode, 2)
                self.assertIn("--package", usage.stderr)

    def test_example_and_cli(self) -> None:
        path = Path(__file__).parents[1] / "examples/fibonacci.volute"
        bindings = ast_gen.lower_file(
            parser.parse(source.File(path, path.read_bytes().decode("utf-8")))
        ).bindings
        self.assertEqual([b.name for b in bindings], ["main", "fibonacci", "print"])
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / "bad.volute"
            bad.write_text("f = lambda () => [;", encoding="utf-8")
            result = run_cli(
                Path.cwd(), "compile", str(bad), "-o", str(Path(directory) / "bad")
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn(str(bad), result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse((Path(directory) / "bad.ast").exists())

    def test_frontend_regressions(self) -> None:
        # Bare `_` is a hole; `_0` and `_foo` are valid identifiers.
        f = parse_text("f = lambda (_: i32, _0: i32) i32 => _0; _foo = 1;")
        lam = expect(f.bindings[0].value, ast.LambdaExpr)
        assert lam.round is not None
        self.assertIsNone(lam.round[0].name)
        self.assertEqual(lam.round[1].name, "_0")
        self.assertEqual(f.bindings[1].name, "_foo")

        # Empty `[]` square pack and empty `derive()` are syntax errors.
        for bad in ("f = lambda [] (x: i32) i32 => x;", "derive()\nA = struct {};"):
            with self.subTest(bad=bad), self.assertRaises(UserError) as raised:
                parse_text(bad)
            self.assertEqual(raised.exception.id, "invalid-syntax")

        # Duplicate `derive(Eq)` is rejected; `derive(Eq)` on a square-pack constructor
        # parses cleanly without crashing.
        with self.assertRaises(UserError) as raised:
            parse_text("derive(Eq)\nderive(Eq)\nA = struct {};")
        self.assertEqual(raised.exception.id, "duplicate-name")
        sq_derived = parse_text(
            "derive(Eq)\nBox = lambda [T: Type] => struct { value: T };"
        )
        self.assertEqual(len(sq_derived.bindings), 2)

        # `-0` stays a unary `-` so unsigned types reject it, and >4300-digit ints
        # raise `literal-out-of-range` cleanly instead of `ValueError`.
        neg_zero = parse_expr("-0")
        self.assertIsInstance(neg_zero, ast.UnaryExpr)
        with self.assertRaises(UserError) as raised:
            parse_expr("9" * 5000)
        self.assertEqual(raised.exception.id, "literal-out-of-range")

        # Character columns (not UTF-8 byte columns) after multi-byte text.
        utf_file = parse_text('s = "λΠ"; f = lambda (x: i32) i32 => x;')
        lam = expect(utf_file.bindings[1].value, ast.LambdaExpr)
        self.assertEqual(lam.loc.span.beg.column, 14)
        assert lam.round is not None
        self.assertEqual(lam.round[0].loc.span.beg.column, 22)

        # Missing active `cfg`-guarded import raises `missing-module` (not `KeyError`),
        # and CLI rejects empty output stems (`-o .` / `-o /`).
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entry = root / "app.volute"
            entry.write_text(
                "import {\n  cfg(os = linux) missing.mod { x }\n}\nmain = lambda () => ();\n",
                encoding="utf-8",
            )
            with self.assertRaises(UserError) as raised:
                Parser().parse_program(
                    entry,
                    ("missing",),
                    {"missing": Package(root / "src", ())},
                    vocab.build_config("x86_64-unknown-linux-gnu"),
                )
            self.assertEqual(raised.exception.id, "missing-module")

            ok_entry = root / "ok.volute"
            (root / "alt_src/m").mkdir(parents=True)
            (root / "alt_src/m/v.volute").write_text(
                "export { n }\nn = 7;\n", encoding="utf-8"
            )
            ok_entry.write_text(
                'import { m.v { n } }\nmain = lambda () {IO} => print(fmt("{}\\n", n));\n',
                encoding="utf-8",
            )
            bad_out = run_cli(root, "compile", str(ok_entry), "-o", ".")
            self.assertEqual(bad_out.returncode, 2)
            self.assertIn("output path", bad_out.stderr)
            good_out = run_cli(
                root,
                "compile",
                str(ok_entry),
                "-o",
                str(root / "out/ok"),
                "--dependency",
                "m",
                "--package",
                "m",
                str(root / "alt_src"),
            )
            self.assertEqual(good_out.returncode, 0, good_out.stderr)
            self.assertTrue((root / "out/ok.ll").exists())
            self.assertTrue((root / "out/ok.ast").exists())


#
# Test helpers
#


parser = Parser()


def parse_text(text: str) -> ast.File:
    return ast_gen.lower_file(parser.parse(source.File(Path("test.volute"), text)))


def parse_expr(text: str) -> ast.ExprNode:
    return parse_text(f"x = {text};").bindings[0].value


def name_of(node: object) -> str:
    return expect(node, ast.NameExpr).name


def expect[T](node: object, kind: type[T]) -> T:
    assert isinstance(node, kind), f"expected {kind.__name__}, got {node!r}"
    return node


def shape_of(node: ast.ExprNode) -> object:
    """An expression's operators and operands, without where they are."""
    match node:
        case ast.BinaryExpr(operator=operator, left=left, right=right):
            return (operator, shape_of(left), shape_of(right))
        case ast.UnaryExpr(operator=operator, operand=operand):
            return (operator, shape_of(operand))
        case ast.NameExpr(name=text):
            return text
        case ast.LiteralExpr(value=value):
            return value
        case _:
            raise AssertionError(f"no shape for {node!r}")


if __name__ == "__main__":
    unittest.main()
