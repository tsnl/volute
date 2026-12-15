"""Pattern-match decision-tree compilation and exhaustiveness checking for Core."""

from dataclasses import dataclass, field, replace
from typing import Protocol

from . import ast
from .core import (
    BOOL,
    NEVER,
    UNIT,
    Arm,
    Case,
    DataValue,
    If,
    Let,
    Match,
    Name,
    NVar,
    Term,
    Value,
    Var,
    Verdict,
)
from .core_demand import ArmBinder, Binder, is_never, run_eval
from .core_nbe import bind, describe, evaluate, force, free_names, is_type_former, quote
from .core_search import Context, Expected, Local, require_distinct
from .excepts import InternalError, UserError
from .source import Loc

__all__ = ["compile_match"]


#
# Public API
#


class MatchHost(Protocol):
    """The elaborator callbacks that pattern compilation invokes."""

    binders: dict[Name, Binder]

    def bind_let(self, ctx: Context, local: Local, value: Term) -> Context: ...

    def check(self, expr: ast.ExprNode, expected: Value, ctx: Context) -> Term: ...

    def constructed(
        self, type_expr: ast.ExprNode, ctx: Context
    ) -> tuple[Term, DataValue, int]: ...

    def infer(
        self,
        expr: ast.ExprNode,
        ctx: Context,
        expected: Expected | None = None,
    ) -> tuple[Term, Value]: ...

    def unify(self, left: Value, right: Value, loc: Loc) -> Verdict: ...


def compile_match(
    host: MatchHost,
    expr: ast.MatchExpr,
    ctx: Context,
    expected: Expected | None,
) -> tuple[Term, Value]:
    """Compile a `match` into nested tests of one case or literal each,
    checking that the arms cover every value and that each can be reached."""
    return Matcher(host, expr, expected).compile(ctx)


#
# Decision-tree compiler
#


@dataclass
class Row:
    """An arm, at one point of the decision tree: the patterns it still
    tests, each against a name that holds part of the subject, and the
    names its patterns have bound."""

    tests: list[tuple[Name, ast.PatternNode]]
    bound: list[tuple[str, Name]]
    arm: int


@dataclass
class Matcher:
    """Compile a `match` into nested tests of one case or literal each,
    checking that the arms cover every value and that each can be reached."""

    host: MatchHost
    expr: ast.MatchExpr
    # The type the match is expected to have. Where it must have it, each
    # arm is held to that type on its own.
    expected: Expected | None
    types: dict[Name, Value] = field(default_factory=dict)
    named: dict[int, tuple[DataValue, int]] = field(default_factory=dict)
    result: Value | None = None
    reached: set[int] = field(default_factory=set)

    def compile(self, ctx: Context) -> tuple[Term, Value]:
        subject, subject_type = self.host.infer(self.expr.subject, ctx)
        name = Name("$subject")
        self.types[name] = subject_type
        inner = self.host.bind_let(
            ctx, Local(occurrence_text(name), name, subject_type), subject
        )
        rows = [
            Row([(name, arm.pattern)], [], index)
            for index, arm in enumerate(self.expr.arms)
        ]
        forced_subject = force(subject_type)
        if (
            not rows
            and isinstance(forced_subject, DataValue)
            and forced_subject.node.kind == "enum"
            and not forced_subject.node.cases
        ):
            tree: Term = Match(Var(name), ())
        else:
            tree = self.rows(rows, inner, "some value")
        for index, arm in enumerate(self.expr.arms):
            if index not in self.reached:
                raise UserError(
                    arm.loc,
                    "unreachable-arm",
                    "no value reaches this arm: the arms before it take them all",
                )
        if self.expected is not None and self.expected.is_required:
            # What an arm's pattern binds is gone after the match, so no
            # square argument around it may have been inferred to hold one.
            bound = set(self.types) - {name}
            if bound & set(free_names(quote(self.expected.type))):
                raise UserError(
                    self.expr.loc,
                    "type-mismatch",
                    "the type of this match depends on a value one of its"
                    " patterns binds",
                )
            return Let(name, subject, tree), self.expected.type
        return Let(name, subject, tree), self.result or NEVER

    def rows(self, rows: list[Row], ctx: Context, uncovered: str) -> Term:
        if not rows:
            raise UserError(
                self.expr.loc,
                "non-exhaustive-match",
                f"this match has no arm for {uncovered}",
            )
        rows = [self.without_bindings(row) for row in rows]
        first = rows[0]
        if not first.tests:
            return self.arm(first, ctx)
        occurrence, pattern = first.tests[0]
        subject_type = force(self.types[occurrence])
        match pattern:
            case ast.LiteralPattern(value=None):
                if (
                    self.host.unify(subject_type, UNIT, pattern.loc)
                    is not Verdict.EQUAL
                ):
                    raise UserError(
                        pattern.loc,
                        "pattern-mismatch",
                        f"this pattern is of unit, and the value is a"
                        f" {describe(subject_type)}",
                    )
                return self.rows(
                    [self.without_test(row, occurrence) for row in rows], ctx, uncovered
                )
            case ast.LiteralPattern(value=bool()):
                if (
                    self.host.unify(subject_type, BOOL, pattern.loc)
                    is not Verdict.EQUAL
                ):
                    raise UserError(
                        pattern.loc,
                        "pattern-mismatch",
                        f"this pattern is of bool, and the value is a"
                        f" {describe(subject_type)}",
                    )
                return If(
                    Var(occurrence),
                    self.rows(self.literal_rows(rows, occurrence, True), ctx, "true"),
                    self.rows(self.literal_rows(rows, occurrence, False), ctx, "false"),
                )
            case ast.LiteralPattern(value=value):
                test = self.host.check(
                    ast.BinaryExpr(
                        loc=pattern.loc,
                        operator="==",
                        left=ast.NameExpr(
                            loc=pattern.loc, name=occurrence_text(occurrence)
                        ),
                        right=ast.LiteralExpr(loc=pattern.loc, value=value),
                    ),
                    BOOL,
                    ctx,
                )
                return If(
                    test,
                    self.rows(
                        self.literal_rows(rows, occurrence, value), ctx, uncovered
                    ),
                    self.rows(
                        self.literal_rows(rows, occurrence, Other(value)),
                        ctx,
                        "every other value",
                    ),
                )
            case ast.DataPattern():
                if not isinstance(subject_type, DataValue):
                    raise UserError(
                        pattern.loc,
                        "pattern-mismatch",
                        f"this pattern is of a struct or enum, and the value is"
                        f" a {describe(subject_type)}",
                    )
                return self.cases(rows, occurrence, subject_type, ctx)
            case _:
                raise InternalError("a binding pattern was left in a row", pattern.loc)

    def cases(
        self, rows: list[Row], occurrence: Name, data: DataValue, ctx: Context
    ) -> Term:
        """One arm for each case of `data`, binding its fields to new names."""
        scrutinee = Var(occurrence)
        arms = tuple(
            self.case_arm(case, shape, rows, scrutinee, occurrence, data, ctx)
            for case, shape in enumerate(data.node.cases)
        )
        return Match(scrutinee, arms)

    def case_arm(
        self,
        case: int,
        shape: Case,
        rows: list[Row],
        scrutinee: Var,
        occurrence: Name,
        data: DataValue,
        ctx: Context,
    ) -> Arm:
        inner = ctx
        names: list[Name] = []
        field_env = data.env
        for decl in shape.fields:
            field_type = run_eval(
                lambda decl=decl, field_env=field_env: evaluate(decl.type, field_env),
                self.expr.loc,
            )
            name = Name(decl.text, is_static=decl.name.is_static)
            self.types[name] = field_type
            self.host.binders[name] = ArmBinder(scrutinee)
            variable = NVar(name, pending=not is_type_former(field_type))
            field_env = bind(field_env, decl.name, variable)
            inner = inner.bind(Local(occurrence_text(name), name, field_type), variable)
            names.append(name)
        kept = [
            found
            for row in rows
            if (found := self.case_row(row, occurrence, data, case, names, ctx))
            is not None
        ]
        uncovered = (
            f"{describe(data)}.{shape.name}"
            if data.node.kind == "enum"
            else describe(data)
        )
        return Arm(tuple(names), self.rows(kept, inner, uncovered))

    def case_row(
        self,
        row: Row,
        occurrence: Name,
        data: DataValue,
        case: int,
        names: list[Name],
        ctx: Context,
    ) -> Row | None:
        """`row` as it stands once `occurrence` is known to be `case`."""
        tests: list[tuple[Name, ast.PatternNode]] = []
        for tested, pattern in row.tests:
            if tested is not occurrence:
                tests.append((tested, pattern))
                continue
            if not isinstance(pattern, ast.DataPattern):
                raise UserError(
                    pattern.loc,
                    "pattern-mismatch",
                    f"the value is a {describe(data)}, which this pattern is not of",
                )
            if self.pattern_case(pattern, data, ctx) != case:
                return None
            shape = data.node.cases[case]
            position = {decl.text: index for index, decl in enumerate(shape.fields)}
            require_distinct(
                ((fp.name, fp.loc) for fp in pattern.fields or ()), "field"
            )
            for field_pattern in pattern.fields or ():
                if field_pattern.name not in position:
                    raise UserError(
                        field_pattern.loc,
                        "field-mismatch",
                        f"{shape.name} has no field {field_pattern.name}",
                    )
                tests.append(
                    (names[position[field_pattern.name]], field_pattern.pattern)
                )
        return Row(tests, list(row.bound), row.arm)

    def pattern_case(
        self, pattern: ast.DataPattern, data: DataValue, ctx: Context
    ) -> int:
        """Which case of `data` the pattern names, having checked that it
        names `data` at all."""
        if id(pattern) not in self.named:
            _, named, case = self.host.constructed(pattern.type, ctx)
            self.named[id(pattern)] = named, case
        named, case = self.named[id(pattern)]
        if self.host.unify(named, data, pattern.loc) is not Verdict.EQUAL:
            raise UserError(
                pattern.loc,
                "pattern-mismatch",
                f"this pattern is of {describe(named)}, and the value is a"
                f" {describe(data)}",
            )
        return case

    def literal_rows(
        self, rows: list[Row], occurrence: Name, value: object
    ) -> list[Row]:
        """The rows that still stand once `occurrence` is known to be
        `value`, or to be none of the values tried when it is an `Other`."""
        return [
            kept
            for row in rows
            if (kept := self.literal_row(row, occurrence, value)) is not None
        ]

    def literal_row(self, row: Row, occurrence: Name, value: object) -> Row | None:
        tests: list[tuple[Name, ast.PatternNode]] = []
        for tested, pattern in row.tests:
            if tested is not occurrence:
                tests.append((tested, pattern))
            elif not isinstance(pattern, ast.LiteralPattern):
                raise UserError(
                    pattern.loc,
                    "pattern-mismatch",
                    "this pattern is not of the value's type",
                )
            elif isinstance(value, Other):
                if same_pattern_value(pattern.value, value.value):
                    return None
                tests.append((tested, pattern))
            elif not same_pattern_value(pattern.value, value):
                return None
        return Row(tests, list(row.bound), row.arm)

    def without_bindings(self, row: Row) -> Row:
        """A name binds what it meets, and `_` meets anything: neither tests."""
        tests: list[tuple[Name, ast.PatternNode]] = []
        bound = list(row.bound)
        for occurrence, pattern in row.tests:
            match pattern:
                case ast.WildcardPattern():
                    pass
                case ast.BindPattern(name=text):
                    if any(text == seen for seen, _ in bound):
                        raise UserError(
                            pattern.loc,
                            "duplicate-name",
                            f"this pattern binds {text} twice",
                        )
                    bound.append((text, occurrence))
                case _:
                    tests.append((occurrence, pattern))
        return Row(tests, bound, row.arm)

    def without_test(self, row: Row, occurrence: Name) -> Row:
        return Row(
            [test for test in row.tests if test[0] is not occurrence],
            row.bound,
            row.arm,
        )

    def arm(self, row: Row, ctx: Context) -> Term:
        self.reached.add(row.arm)
        for text, occurrence in row.bound:
            ctx = replace(
                ctx,
                scope=(Local(text, occurrence, self.types[occurrence]), ctx.scope),
            )
        body = self.expr.arms[row.arm].body
        if self.expected is not None and self.expected.is_required:
            return self.host.check(body, self.expected.type, ctx)
        if self.result is None or is_never(self.result):
            term, type_ = self.host.infer(body, ctx, self.expected)
            escaping = {occurrence for _, occurrence in row.bound}
            if escaping & set(free_names(quote(type_))):
                raise UserError(
                    body.loc,
                    "type-mismatch",
                    "the type of this arm depends on a value its pattern binds",
                )
            self.result = type_
            return term
        return self.host.check(body, self.result, ctx)


@dataclass(frozen=True)
class Other:
    """Any value but `value`."""

    value: object


def occurrence_text(name: Name) -> str:
    """A name no program can write, for a part of a match's subject."""
    return f"${id(name)}"


def same_pattern_value(left: object, right: object) -> bool:
    return type(left) is type(right) and left == right
