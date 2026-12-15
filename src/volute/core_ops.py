"""Operator, comparison, indexing, and format-string elaboration for Core."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

from . import ast, vocab
from .core import (
    BOOL,
    NEVER,
    TYPE,
    TYPE_PRIMITIVES,
    App,
    DataValue,
    Def,
    Definition,
    If,
    LamValue,
    Let,
    Lit,
    Make,
    Name,
    Prim,
    Project,
    Term,
    Value,
    Var,
    Verdict,
)
from .core_demand import Binder, LetBinder, is_never, require_static, run_eval
from .core_nbe import apply, field_types, force, scalar_name
from .core_search import (
    Context,
    Expected,
    InstanceSearcher,
    is_numeric_literal_expr,
    likely,
    numeric_literal_matches,
)
from .excepts import InternalError
from .source import Loc

__all__ = ["OpElaborator"]


#
# Public API
#


class OpHost(Protocol):
    def prelude_definition(self, name: str) -> Definition: ...

    def type_of(self, definition: Definition, loc: Loc) -> Value: ...

    def value_of(self, definition: Definition, loc: Loc) -> Value: ...

    def check(self, expr: ast.ExprNode, expected: Value, ctx: Context) -> Term: ...

    def infer(
        self,
        expr: ast.ExprNode,
        ctx: Context,
        expected: Expected | None = None,
    ) -> tuple[Term, Value]: ...

    def literal(
        self, value: ast.LiteralValue, hint: Value | None, loc: Loc
    ) -> tuple[Term, Value]: ...


@dataclass
class OpElaborator:
    """Elaborates unary/binary operators, comparisons, indexing, and `fmt`."""

    host: OpHost
    search: InstanceSearcher
    binders: dict[Name, Binder]

    def _require_static(
        self,
        term: Term,
        loc: Loc,
        *,
        allow_runtime: frozenset[Name] = frozenset(),
    ) -> None:
        require_static(self.binders, term, loc, allow_runtime=allow_runtime)

    def unary(
        self, expr: ast.UnaryExpr, ctx: Context, hint: Expected | None
    ) -> tuple[Term, Value]:
        operator = expr.operator
        operand, type_ = self.host.infer(expr.operand, ctx, hint)
        if is_never(type_):
            return operand, NEVER
        class_name, field_name = vocab.UNARY_CLASSES[operator]
        return self.search.class_method(
            class_name, field_name, [(operand, type_)], ctx, expr.loc, hint
        )

    def binary(
        self, expr: ast.BinaryExpr, ctx: Context, hint: Expected | None
    ) -> tuple[Term, Value]:
        if expr.operator == "and" or expr.operator == "or":
            left = self.host.check(expr.left, BOOL, ctx)
            right = self.host.check(expr.right, BOOL, ctx)
            if expr.operator == "and":
                return If(left, right, Lit(False, "bool")), BOOL
            return If(left, Lit(True, "bool"), right), BOOL
        operator = expr.operator
        operand_hint = hint if operator in vocab.BINARY_CLASSES else None
        left, right = self.operands(expr, ctx, operand_hint)
        if isinstance(left, tuple) and is_never(left[1]):
            return left
        if isinstance(right, tuple) and is_never(right[1]):
            if not isinstance(left, tuple):
                left = self.host.infer(left, ctx, operand_hint)
            return Let(Name("_"), left[0], right[0]), NEVER
        if (
            isinstance(left, tuple)
            and isinstance(right, tuple)
            and operator == "|"
            and self.search.unify(left[1], TYPE, expr.loc) is Verdict.EQUAL
            and self.search.unify(right[1], TYPE, expr.loc) is Verdict.EQUAL
        ):
            self._require_static(left[0], expr.left.loc)
            self._require_static(right[0], expr.right.loc)
            return (
                App(
                    Prim(TYPE_PRIMITIVES["And"]),
                    (left[0], right[0]),
                    expr.loc,
                ),
                TYPE,
            )
        if operator in vocab.BINARY_CLASSES:
            class_name, field_name = vocab.BINARY_CLASSES[operator]
            return self.search.class_method(
                class_name, field_name, [left, right], ctx, expr.loc, operand_hint
            )
        return self.comparison(operator, left, right, ctx, expr.loc)

    def operands(
        self, expr: ast.BinaryExpr, ctx: Context, hint: Expected | None
    ) -> tuple[
        tuple[Term, Value] | ast.ExprNode,
        tuple[Term, Value] | ast.ExprNode,
    ]:
        """The two operands. A number beside an operand of a number type
        has that type; beside any other operand it stays syntax, for the
        typeclass instance to say."""
        left_number = is_numeric_literal_expr(expr.left)
        right_number = is_numeric_literal_expr(expr.right)
        if left_number == right_number:
            return self.host.infer(expr.left, ctx, hint), self.host.infer(
                expr.right, ctx, hint
            )
        typed_expr, number = (
            (expr.right, expr.left) if left_number else (expr.left, expr.right)
        )
        typed = self.host.infer(typed_expr, ctx, hint)
        scalar = scalar_name(typed[1])
        operand: tuple[Term, Value] | ast.ExprNode = number
        if scalar is not None and numeric_literal_matches(number, scalar):
            operand = self.host.infer(number, ctx, likely(typed[1]))
        elif scalar is not None:
            operand = self.host.infer(number, ctx)
        return (operand, typed) if left_number else (typed, operand)

    def comparison(
        self,
        operator: vocab.BinaryOperator,
        left: tuple[Term, Value] | ast.ExprNode,
        right: tuple[Term, Value] | ast.ExprNode,
        ctx: Context,
        loc: Loc,
    ) -> tuple[Term, Value]:
        """`==` is `Eq.eq` and `<` is `Ord.lt`; the other four are written
        with those, and run their operands once, left first."""
        if not isinstance(left, tuple):
            left = self.host.infer(left, ctx)
        if not isinstance(right, tuple):
            right = self.host.infer(right, ctx)
        a, b = Name("a"), Name("b")
        self.binders[a], self.binders[b] = LetBinder(left[0]), LetBinder(right[0])
        first: tuple[Term, Value] = (Var(a), left[1])
        second: tuple[Term, Value] = (Var(b), right[1])

        def equal() -> Term:
            return self.search.class_method("Eq", "eq", [first, second], ctx, loc)[0]

        def less(x: tuple[Term, Value], y: tuple[Term, Value]) -> Term:
            return self.search.class_method("Ord", "lt", [x, y], ctx, loc)[0]

        def less_or_equal(x: tuple[Term, Value], y: tuple[Term, Value]) -> Term:
            """Use `Ord`'s own `eq` field so `<=`/`>=` stay consistent with `<`."""
            ord_def = self.host.prelude_definition("Ord")
            maker = force(self.host.value_of(ord_def, loc))
            assert isinstance(maker, LamValue)
            goal = run_eval(lambda: apply(maker, (x[1],)), loc)
            assert isinstance(goal, DataValue)
            if self.search.unify(x[1], y[1], loc) is Verdict.DIFFERENT:
                raise self.search.no_instance(goal, 0, loc)
            ord_inst = self.search.find_instance(goal, ctx, loc)
            eq_idx = next(
                i for i, (d, _, _) in enumerate(field_types(goal, 0)) if d.text == "eq"
            )
            lt_idx = next(
                i for i, (d, _, _) in enumerate(field_types(goal, 0)) if d.text == "lt"
            )
            lt_call = App(Project(ord_inst, lt_idx), (x[0], y[0]), loc)
            eq_call = App(Project(Project(ord_inst, eq_idx), 0), (x[0], y[0]), loc)
            return If(lt_call, true, eq_call)

        true = Lit(True, "bool")
        match operator:
            case "==":
                test = equal()
            case "!=":
                test = self.search.class_method(
                    "Not", "not", [(equal(), BOOL)], ctx, loc
                )[0]
            case "<":
                test = less(first, second)
            case ">":
                test = less(second, first)
            case "<=":
                test = less_or_equal(first, second)
            case ">=":
                test = less_or_equal(second, first)
            case _:
                raise InternalError(f"no comparison {operator}", loc)
        return Let(a, left[0], Let(b, right[0], test)), BOOL

    def index(self, expr: ast.IndexExpr, ctx: Context) -> tuple[Term, Value]:
        receiver = self.host.infer(expr.receiver, ctx)
        key: tuple[Term, Value] | ast.ExprNode = expr.index
        if not is_numeric_literal_expr(expr.index):
            key = self.host.infer(expr.index, ctx)
        return self.search.class_method(
            "Index", "index", [receiver, key], ctx, expr.loc
        )

    def fmt(self, expr: ast.FmtExpr, ctx: Context) -> tuple[Term, Value]:
        """The format's pieces and each value's `Display.display`, joined."""
        parts = tuple(self.fmt_parts(expr, ctx))
        text = self.host.prelude_definition("Text")
        text_type = self.host.value_of(text, expr.loc)
        if not parts:
            return self.host.literal("", None, expr.loc)
        if len(parts) == 1:
            return parts[0], text_type
        length = Lit(len(parts), "usize")
        array = App(Prim(TYPE_PRIMITIVES["Arr"]), (Def(text), length))
        join = self.host.prelude_definition("text.join")
        _ = self.host.type_of(join, expr.loc)
        joined = App(Def(join), (length, Make(array, 0, parts)), expr.loc)
        return joined, text_type

    def fmt_parts(self, expr: ast.FmtExpr, ctx: Context) -> Iterator[Term]:
        for piece, argument in zip(expr.pieces, (*expr.arguments, None), strict=True):
            if piece:
                yield self.host.literal(piece, None, expr.loc)[0]
            if argument is not None:
                shown = self.host.infer(argument, ctx)
                yield self.search.class_method(
                    "Display", "display", [shown], ctx, argument.loc
                )[0]
