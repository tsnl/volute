import textwrap
import unittest
from pathlib import Path

from tests.test_backend import compile_text, elaborate_text, main_program
from volute import formatter, llvm, parser, source, vocab
from volute.excepts import UserError

__all__ = ["CoroutineTests"]


#
# Native fcontext coroutine & forced-unwind tests
#


class CoroutineTests(unittest.TestCase):
    def test_await_parser_formatter_and_diagnostics(self) -> None:
        src = textwrap.dedent("""\
            struct Ops
              def step(x: Int32, k: Cont<Int32>) = k.resume(x + 1)

            struct Main
              def work(ops: Ops) -> Int32 =
                let a = await Ops::step(10) in
                let b = await ops.step(a) in
                b
              def main() = ()
            """)
        f = source.File(Path("coro.volute"), src)
        formatted = formatter.format_source(f)
        self.assertIn("await Ops::step(10)", formatted)
        self.assertIn("await ops.step(a)", formatted)
        self.assertEqual(
            formatter.format_source(source.File(Path("coro.volute"), formatted)),
            formatted,
        )
        # Parse roundtrip
        parsed = parser.Parser().parse(source.File(Path("coro.volute"), formatted))
        self.assertTrue(parsed.definitions)

        # `await` is rejected inside `noa`.
        with self.assertRaises(UserError) as err_noa:
            elaborate_text(
                textwrap.dedent("""\
                    struct Ops
                      def step(k: Cont<Int32>) = k.resume(1)
                    struct Main
                      def bad() noa -> Int32 = await Ops::step()
                      def main() = ()
                    """)
            )
        self.assertEqual(err_noa.exception.id, "noa-violation")

        # `await` callee must take `Cont<T>` as its last parameter and return `Unit`.
        with self.assertRaises(UserError) as err_param:
            elaborate_text(
                textwrap.dedent("""\
                    struct Ops
                      def step(x: Int32) = ()
                    struct Main
                      def bad() = await Ops::step(1)
                      def main() = ()
                    """)
            )
        self.assertEqual(err_param.exception.id, "type-mismatch")

        with self.assertRaises(UserError) as err_ret:
            elaborate_text(
                textwrap.dedent("""\
                    struct Ops
                      def step(k: Cont<Int32>) -> Int32 = 0
                    struct Main
                      def bad() -> Int32 = await Ops::step()
                      def main() = ()
                    """)
            )
        self.assertEqual(err_ret.exception.id, "type-mismatch")

        # Excess trait type arguments on `await Trait<...>::op(...)` are rejected.
        with self.assertRaises(UserError) as err_targs:
            elaborate_text(
                textwrap.dedent("""\
                    trait AsyncOp<T> =
                      def op(self, k: Cont<T>)
                    struct S
                    impl S: AsyncOp<Int32> =
                      def op(self, k: Cont<Int32>) = k.resume(1)
                    struct Main
                      def bad() -> Int32 = await AsyncOp<Int32, Int64>::op(S {})
                      def main() = ()
                    """)
            )
        self.assertEqual(err_targs.exception.id, "type-argument-count")

    def test_zero_cost_no_landingpad_for_noa_or_empty_live_rc(self) -> None:
        src = main_program(
            "show(Pure::compute(10))",
            textwrap.dedent("""\
                struct Pure
                  def leaf(x: Int32) noa -> Int32 = x + 1
                  def compute(x: Int32) noa -> Int32 = Pure::leaf(x) * 2
                """),
        )
        ir_text = llvm.emit(compile_text(src)).ir
        # Pure `noa` functions carry zero landing pads and zero personality pointers.
        compute_ir = ir_text.split(
            'define internal tailcc i32 @"volute_main_Pure_compute"'
        )[1].split("\n}\n")[0]
        self.assertNotIn("personality", compute_ir)
        self.assertNotIn("invoke", compute_ir)
        self.assertNotIn("landingpad", compute_ir)

        # Windows targets emit SEH personality (`__gcc_personality_seh0`).
        win_src = main_program(
            "Task::start(W {}, Task::default_stack_size()).run()",
            textwrap.dedent("""\
                struct W
                impl W: TaskFn =
                  def run(self) = ()
                """),
        )
        win_ir = llvm.emit(
            compile_text(
                win_src,
                vocab.BuildConfig(
                    os="windows", arch="x86_64", triple="x86_64-w64-windows-gnu"
                ),
            )
        ).ir
        self.assertIn('personality ptr @"__gcc_personality_seh0"', win_ir)
        self.assertNotIn("__gcc_personality_v0", win_ir)

        # Builtin `Cont` name, `extern def` with `Cont<T>`, and multi-impl 0-param `await`.
        with self.assertRaises(UserError) as err:
            elaborate_text("struct Cont { x: Int32 }\nstruct Main\n  def main() = ()\n")
        self.assertEqual(err.exception.id, "duplicate-name")

        with self.assertRaises(UserError) as err:
            elaborate_text(
                textwrap.dedent("""\
                    struct Ext
                      extern def bad(k: Cont<Int32>) from "bad_sym"
                    struct Main
                      def main() = ()
                    """)
            )
        self.assertEqual(err.exception.id, "extern-signature")

        with self.assertRaises(UserError) as err:
            elaborate_text(
                textwrap.dedent("""\
                    trait BadOp<T> =
                      def op(self) -> Unit
                    struct S
                    impl S: BadOp<Int32> =
                      def op(self) = ()
                    impl S: BadOp<Int64> =
                      def op(self) = ()
                    struct Main
                      def main() = await (S {}).op()
                    """)
            )
        self.assertEqual(err.exception.id, "type-mismatch")

    def test_trmc_forced_unwind_drops_partial_chain_zero_leaks(self) -> None:
        # Forced coroutine unwind mid-way through a TRMC `lmap$into` drops the
        # already-allocated partial chain (ending in the `NULL` hole) with zero leaks.
        decls = GUARD + textwrap.dedent("""\
            enum List
              | Nil
              | Cons { g: Guard, label: Text, n: Int64, tail: Arc<List> }

            struct Ops
              def step(n: Int64, k: Cont<Int64>) =
                if n == 3 then
                  let _ = k in
                  Print::print("abort_at_3\\n")
                else
                  k.resume(n * 10)

              def build(n: Int64, acc: Arc<List>) -> Arc<List> =
                if n <= 0 then acc
                else Ops::build(
                  n - 1,
                  Arc::new(List::Cons {
                    g = Guard::make(Int32(n)),
                    label = fmt("in{}", n),
                    n = n,
                    tail = acc,
                  }),
                )

              def trmc_map(xs: Arc<List>) -> Arc<List> =
                match xs.get() with
                  | List::Nil -> Arc::new(List::Nil)
                  | List::Cons { g, label, n, tail } ->
                    let v = await Ops::step(n) in
                    let _ = g in
                    Arc::new(List::Cons {
                      g = Guard::make(Int32(v)),
                      label = label.concat("!"),
                      n = v,
                      tail = Ops::trmc_map(tail),
                    })

            struct Driver
            impl Driver: TaskFn =
              def run(self) =
                let xs = Ops::build(4, Arc::new(List::Nil)) in
                let _ = Ops::trmc_map(xs) in
                Print::print("UNREACHABLE\\n")
            """)
        prog = compile_text(
            main_program(
                "Task::start(Driver {}, Task::default_stack_size()).run()",
                decls,
            )
        )
        self.assertTrue(any(f.name.endswith("trmc_map$into") for f in prog.functions))


#
# A host handle that reports its release
#


# `Guard::make(id)` is a handle whose release prints `drop(id)`; `id` is not 0,
# which would be a null handle.
GUARD = textwrap.dedent("""\
    struct extern Guard
      extern def make(id: Int32) -> Guard from "test_guard"
      extern def id(self) -> Int32 from "test_guard_id"

    """)


if __name__ == "__main__":
    unittest.main()
