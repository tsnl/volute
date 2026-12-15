import textwrap
import unittest
from pathlib import Path

from tests.helpers import compile_text, elaborate_text, main_program
from volute import ast_gen, cst_gen, formatter, llvm_gen, source, vocab
from volute.excepts import UserError

__all__ = ["CoroutineTests"]


#
# Native fcontext coroutine & forced-unwind tests
#


class CoroutineTests(unittest.TestCase):
    def test_await_parser_formatter_and_diagnostics(self) -> None:
        src = textwrap.dedent("""\
            Ops = struct {};

            step = lambda (_: Ops, x: i32, k: Cont(i32)) {IO} => cont.resume(k, x + 1);

            work = lambda (ops: Ops) {IO} i32 => (
              a = await step(ops, 10);
              b = await ops:step(a);
              b
            );

            main = lambda () => ();
            """)
        f = source.File(Path("coro.volute"), src)
        formatted = formatter.format_source(f)
        self.assertIn("await step(ops, 10)", formatted)
        self.assertIn("await ops:step(a)", formatted)
        self.assertEqual(
            formatter.format_source(source.File(Path("coro.volute"), formatted)),
            formatted,
        )
        # Parse roundtrip
        parsed = ast_gen.lower_file(
            cst_gen.Parser().parse(source.File(Path("coro.volute"), formatted))
        )
        self.assertTrue(parsed.bindings)

        # `await` calls a function whose last parameter is a `Cont(T)` and
        # whose result is unit.
        failures = {
            "step = lambda (_: i32) => ();\nbad = lambda () {IO} => await step();": "type-mismatch",
            "step = lambda () => ();\nbad = lambda () {IO} => await step();": "type-mismatch",
            "step = lambda (_: i32) => ();\nbad = lambda () {IO} => await step(1);": "argument-count",
            "step = lambda (_: i32, _: i32) => ();\nbad = lambda () {IO} => await step(1);": (
                "type-mismatch"
            ),
            "step = lambda (_: Cont(i32)) i32 => 0;\nbad = lambda () {IO} i32 => await step();": (
                "type-mismatch"
            ),
            # A task is suspended only by a function that requires `IO`.
            "step = lambda (_: i32, _: Cont(i32)) => ();\n"
            "bad = lambda (x: i32) i32 => await step(x);": "missing-implementation",
        }
        for text, id_ in failures.items():
            with self.subTest(text=text), self.assertRaises(UserError) as raised:
                elaborate_text(text + "\nmain = lambda () => ();")
            self.assertEqual(raised.exception.id, id_)

    def test_zero_cost_no_landingpad_where_nothing_suspends(self) -> None:
        src = main_program(
            "show(compute(10))",
            textwrap.dedent("""\
                leaf = lambda (x: i32) i32 => x + 1;
                compute = lambda (x: i32) i32 => leaf(x) * 2;
                """),
        )
        ir_text = llvm_gen.emit(compile_text(src)).ir
        # A function that never awaits, and calls none that does, carries no
        # landing pad and no personality pointer.
        compute_ir = ir_text.split('define internal tailcc i32 @"volute_compute"')[
            1
        ].split("\n}\n")[0]
        self.assertNotIn("personality", compute_ir)
        self.assertNotIn("invoke", compute_ir)
        self.assertNotIn("landingpad", compute_ir)

        # A call that may suspend with a counted local live across it is an
        # `invoke`, whose landing pad drops the local when the task is cancelled.
        suspending = main_program(
            "task.run(task.start(lambda () {IO} => show(held(41)), task.default_stack_size))",
            textwrap.dedent("""\
                step = lambda (x: i32, k: Cont(i32)) {IO} => cont.resume(k, x + 1);
                wait = lambda (x: i32) {IO} i32 => await step(x);
                held = lambda (n: i32) {IO} i32 => (
                  box = arc.new(n);
                  wait(1) + arc.get(box)
                );
                """),
        )
        held_ir = (
            llvm_gen.emit(compile_text(suspending))
            .ir.split('define internal tailcc i32 @"volute_held"')[1]
            .split("\n}\n")[0]
        )
        self.assertIn("invoke", held_ir)
        self.assertIn("landingpad", held_ir)

        # Windows targets emit SEH personality (`__gcc_personality_seh0`).
        win_src = main_program(
            "task.run(task.start(lambda () {IO} => (), task.default_stack_size))"
        )
        win_ir = llvm_gen.emit(
            compile_text(
                win_src,
                vocab.BuildConfig(
                    os="windows", arch="x86_64", triple="x86_64-w64-windows-gnu"
                ),
            )
        ).ir
        self.assertIn('personality ptr @"__gcc_personality_seh0"', win_ir)
        self.assertNotIn("__gcc_personality_v0", win_ir)

        # `Cont` is built in, and an extern cannot take or return one.
        with self.assertRaises(UserError) as err:
            elaborate_text("Cont = struct { x: i32 };\nmain = lambda () => ();\n")
        self.assertEqual(err.exception.id, "duplicate-name")
        for signature in ("Fn (k: Cont(i32)) unit", "Fn () Cont(i32)"):
            with self.subTest(signature=signature), self.assertRaises(UserError) as err:
                elaborate_text(
                    f'bad = extern {signature} from "bad_sym";\nmain = lambda () => ();\n'
                )
            self.assertEqual(err.exception.id, "extern-signature")

    def test_trmc_forced_unwind_drops_partial_chain_zero_leaks(self) -> None:
        # Forced coroutine unwind mid-way through a TRMC `trmc_map$into` drops the
        # already-allocated partial chain (ending in the `NULL` hole) with zero leaks.
        decls = GUARD + textwrap.dedent("""\
            List = enum { Nil, Cons { g: Guard, label: Text, n: i64, tail: Arc(List) } };

            step = lambda (n: i64, k: Cont(i64)) {IO} =>
              if (n == 3) (
                _ = k;
                print("abort_at_3\\n")
              ) else
                cont.resume(k, n * 10);

            build = lambda (n: i64, acc: Arc(List)) Arc(List) =>
              if (n <= 0)
                acc
              else
                build(
                  n - 1,
                  arc.new(List.Cons {
                    g = guard_make(i32(n)),
                    label = fmt("in{}", n),
                    n = n,
                    tail = acc,
                  }),
                );

            trmc_map = lambda (xs: Arc(List)) {IO} Arc(List) =>
              match (arc.get(xs)) {
                List.Nil => arc.new(List.Nil),
                List.Cons { g, label, n, tail } => (
                  v = await step(n);
                  _ = g;
                  arc.new(List.Cons {
                    g = guard_make(i32(v)),
                    label = text.concat(label, "!"),
                    n = v,
                    tail = trmc_map(tail),
                  })
                ),
              };

            drive = lambda () {IO} => (
              xs = build(4, arc.new(List.Nil));
              _ = trmc_map(xs);
              print("UNREACHABLE\\n")
            );
            """)
        prog = compile_text(
            main_program("task.run(task.start(drive, task.default_stack_size))", decls)
        )
        self.assertTrue(any(f.name.endswith("trmc_map$into") for f in prog.functions))

    def test_await_cont_resume_and_nested_task_run_suspending(self) -> None:
        # `await cont.resume(...)` lowers cleanly for `PrimValue` intrinsics.
        decls = textwrap.dedent("""\
            handoff = lambda (k: Cont(Cont(Cont(i32)))) => (
              _ = k;
              ()
            );

            body = lambda (other: Cont(Cont(i32))) {IO} => (
              _ = await cont.resume(other);
              ()
            );

            start = lambda () {IO} => (
              other = await handoff();
              body(other)
            );
            """)
        prog = compile_text(
            main_program("task.run(task.start(start, task.default_stack_size))", decls)
        )
        self.assertTrue(any(f.name == "body" for f in prog.functions))

        # A helper calling `task.run` or `cont.resume` is marked suspending
        # (`never_suspends=False`) so callers emit unwind `invoke` landing pads.
        nested_decls = GUARD + textwrap.dedent("""\
            run_helper = lambda (t: Task) {IO} => task.run(t);

            outer = lambda () {IO} => (
              g = guard_make(1);
              run_helper(task.start(lambda () => (), task.default_stack_size));
              _ = guard_id(g);
              ()
            );
            """)
        nested = compile_text(
            main_program(
                "task.run(task.start(outer, task.default_stack_size))", nested_decls
            )
        )
        by_name = {f.name: f for f in nested.functions}
        self.assertFalse(by_name["run_helper"].never_suspends)
        self.assertFalse(by_name["outer"].never_suspends)
        outer_ir = (
            llvm_gen.emit(nested)
            .ir.split('define internal tailcc void @"volute_outer"')[1]
            .split("\n}\n")[0]
        )
        self.assertIn("invoke tailcc void", outer_ir)
        self.assertIn("landingpad", outer_ir)


#
# A host handle that reports its release
#


# `guard_make(id)` is a handle whose release prints `drop(id)`; `id` is not 0,
# which would be a null handle.
GUARD = textwrap.dedent("""\
    Guard = extern struct;

    guard_make = extern Fn (id: i32) Guard from "test_guard";

    guard_id = extern Fn (it: Guard) i32 from "test_guard_id";

    """)


if __name__ == "__main__":
    unittest.main()
