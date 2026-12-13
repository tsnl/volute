"""Core terms and values, and the evaluator that every later pass runs.

`elaborator.py` reduces the syntax tree to these terms and checks them as it
goes. A type is a value like any other: `Box(i32)` is a call, evaluated here.
`evaluate` is normalization by evaluation: a call unfolds, a binding
substitutes, and an unknown is carried along as a neutral value. `unify`
compares two values and answers equal, different, or stuck on an unknown
that every copy of the function will know.
"""

import math
import struct
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from . import vocab
from .excepts import InternalError
from .source import Loc

__all__ = [
    "BOOL",
    "BYTES",
    "NEVER",
    "TYPE",
    "UNIT",
    "USIZE",
    "App",
    "Arm",
    "Await",
    "Case",
    "Data",
    "DataValue",
    "Def",
    "Definition",
    "Env",
    "FieldDecl",
    "If",
    "Incomplete",
    "Lam",
    "LamValue",
    "Let",
    "Lit",
    "Make",
    "MakeValue",
    "Match",
    "Meta",
    "MetaTerm",
    "MetaValue",
    "NApp",
    "NField",
    "NIf",
    "NMatch",
    "NVar",
    "Name",
    "Param",
    "Pi",
    "PiValue",
    "Prim",
    "PrimValue",
    "Primitive",
    "Program",
    "Project",
    "Same",
    "SameFailed",
    "StaticTrap",
    "Term",
    "Thunk",
    "Value",
    "Verdict",
    "With",
    "apply",
    "array_type",
    "binary_primitive",
    "bind",
    "builtin_type",
    "convert_primitive",
    "describe",
    "evaluate",
    "field_types",
    "force",
    "free_names",
    "fresh_variable",
    "function_type",
    "is_pending",
    "is_static_only",
    "key_of",
    "lookup",
    "open_params",
    "primitive_arity",
    "primitive_type",
    "quote",
    "scalar_name",
    "unary_primitive",
    "unify",
]


#
# Public API
#


@dataclass(frozen=True)
class Program:
    """A checked program: every binding of every module is a `Definition`,
    reached from `entry` through `Def` terms."""

    entry: Definition
    config: vocab.BuildConfig


def evaluate(term: Term, env: Env) -> Value:
    """The value of `term`, as far as `env` knows its names."""
    match term:
        case Var(name=name):
            return lookup(env, name)
        case Lit():
            return term
        case App(function=function, arguments=arguments):
            return apply(
                evaluate(function, env), tuple(evaluate(a, env) for a in arguments)
            )
        case Def(definition=definition):
            return definition_value(definition)
        case Prim(primitive=primitive):
            return PrimValue(primitive, ())
        case Lam():
            return LamValue(term, env)
        case Pi():
            return PiValue(term, env)
        case Data():
            return DataValue(term, env)
        case Make(type=type_, case=case, fields=fields):
            return MakeValue(
                evaluate(type_, env), case, tuple(evaluate(f, env) for f in fields)
            )
        case Project(receiver=receiver, index=index):
            return project(evaluate(receiver, env), index)
        case Let(name=name, value=value, body=body):
            return evaluate(body, bind(env, name, evaluate(value, env)))
        case If(condition=condition, consequence=consequence, alternative=alternative):
            test = force(evaluate(condition, env))
            if isinstance(test, Lit):
                return evaluate(consequence if test.value else alternative, env)
            return NIf(test, term, env)
        case Match(scrutinee=scrutinee, arms=arms):
            subject = force(evaluate(scrutinee, env))
            if isinstance(subject, MakeValue):
                arm = arms[subject.case]
                for name, value in zip(arm.names, subject.fields, strict=True):
                    env = bind(env, name, value)
                return evaluate(arm.body, env)
            return NMatch(subject, term, env)
        case Same(left=left, right=right, body=body):
            if unify(evaluate(left, env), evaluate(right, env)) is Verdict.DIFFERENT:
                raise SameFailed(term, env)
            return evaluate(body, env)
        case With(bindings=bindings, body=body):
            inner = env
            for name, value in bindings:
                inner = bind(inner, name, evaluate(value, env))
            return evaluate(body, inner)
        case Await():
            raise StaticTrap("a task cannot be suspended while compiling")
        case MetaTerm(meta=meta):
            if meta.term is None:
                return MetaValue(meta)
            return evaluate(meta.term, env)


def apply(function: Value, arguments: tuple[Value, ...]) -> Value:
    function = force(function)
    match function:
        case LamValue(node=node, env=env):
            for param, argument in zip(node.signature.params, arguments, strict=True):
                env = bind(env, param.name, argument)
            return evaluate(node.body, env)
        case PrimValue(primitive=primitive, arguments=before):
            return apply_primitive(primitive, (*before, *arguments))
        case _:
            return NApp(function, arguments)


def force(value: Value) -> Value:
    """`value`, or what its hole was solved to."""
    while isinstance(value, MetaValue) and value.meta.solution is not None:
        value = value.meta.solution
    return value


def quote(value: Value) -> Term:
    """A term that evaluates to `value` wherever its unknowns are in scope.
    A function or a type is its node and what it captured, so no binder is
    ever opened and a nominal type keeps the node that names it."""
    value = force(value)
    match value:
        case Lit():
            return value
        case PrimValue(primitive=primitive, arguments=arguments):
            if not arguments:
                return Prim(primitive)
            return App(Prim(primitive), tuple(quote(a) for a in arguments))
        case LamValue(node=node, env=env) | PiValue(node=node, env=env):
            return close(node, env)
        case DataValue(node=node, env=env):
            return close(node, env)
        case MakeValue(type=type_, case=case, fields=fields):
            return Make(quote(type_), case, tuple(quote(f) for f in fields))
        case NVar(name=name):
            return Var(name)
        case NApp(function=function, arguments=arguments):
            return App(quote(function), tuple(quote(a) for a in arguments))
        case NField(receiver=receiver, index=index):
            return Project(quote(receiver), index)
        case NIf(condition=condition, node=node, env=env):
            test = Name("$test")
            waiting = If(Var(test), node.consequence, node.alternative)
            return With(
                ((test, quote(condition)), *captures(waiting, env, (test,))), waiting
            )
        case NMatch(scrutinee=scrutinee, node=node, env=env):
            subject = Name("$subject")
            waiting = Match(Var(subject), node.arms)
            return With(
                ((subject, quote(scrutinee)), *captures(waiting, env, (subject,))),
                waiting,
            )
        case MetaValue(meta=meta):
            return MetaTerm(meta)


class Verdict(Enum):
    EQUAL = "equal"
    DIFFERENT = "different"
    STUCK = "stuck"


def unify(left: Value, right: Value, trail: list[Meta] | None = None) -> Verdict:
    """Whether two values are the same. A hole on either side is solved to
    the other when `trail` is given, which then lists it. `STUCK` means that
    the answer waits for a value that each copy of the function knows."""
    left, right = force(left), force(right)
    if left is right:
        return Verdict.EQUAL
    if isinstance(left, MetaValue):
        return solve(left.meta, right, trail)
    if isinstance(right, MetaValue):
        return solve(right.meta, left, trail)
    match left, right:
        case Lit(), Lit():
            same = left.type == right.type and same_literal(left.value, right.value)
            return Verdict.EQUAL if same else Verdict.DIFFERENT
        case PrimValue(), PrimValue():
            if left.primitive is not right.primitive or len(left.arguments) != len(
                right.arguments
            ):
                return Verdict.DIFFERENT
            return unify_all(left.arguments, right.arguments, trail)
        case DataValue(), DataValue():
            if left.node is not right.node:
                return Verdict.DIFFERENT
            return unify_captures(left.node, left.env, right.env, trail)
        case MakeValue(), MakeValue():
            if left.case != right.case or len(left.fields) != len(right.fields):
                return Verdict.DIFFERENT
            return unify_all(left.fields, right.fields, trail)
        case PiValue(), PiValue():
            return unify_function_types(left, right, trail)
        case LamValue(), LamValue() if left.node is right.node:
            if unify_captures(left.node, left.env, right.env, None) is Verdict.EQUAL:
                return Verdict.EQUAL
            return unify_functions(left, right, trail)
        case (LamValue(), _) | (_, LamValue()) if is_function(left) and is_function(
            right
        ):
            return unify_functions(left, right, trail)
        case NVar(), NVar() if left.name is right.name:
            return Verdict.EQUAL
        case NApp(), NApp():
            if len(left.arguments) == len(right.arguments):
                head = unify(left.function, right.function, trail)
                if head is Verdict.EQUAL:
                    spine = unify_all(left.arguments, right.arguments, trail)
                    if spine is Verdict.EQUAL:
                        return Verdict.EQUAL
        case NField(), NField() if left.index == right.index:
            if unify(left.receiver, right.receiver, trail) is Verdict.EQUAL:
                return Verdict.EQUAL
        case NIf(), NIf() if left.node is right.node:
            if (
                unify(left.condition, right.condition, trail) is Verdict.EQUAL
                and unify_captures(left.node, left.env, right.env, None)
                is Verdict.EQUAL
            ):
                return Verdict.EQUAL
        case NMatch(), NMatch() if left.node is right.node:
            if (
                unify(left.scrutinee, right.scrutinee, trail) is Verdict.EQUAL
                and unify_captures(left.node, left.env, right.env, None)
                is Verdict.EQUAL
            ):
                return Verdict.EQUAL
        case _:
            pass
    if isinstance(left, NApp) and isinstance(force(left.function), MetaValue):
        return solve_application(left, right, trail)
    if isinstance(right, NApp) and isinstance(force(right.function), MetaValue):
        return solve_application(right, left, trail)
    if is_pending(left) or is_pending(right):
        return Verdict.STUCK
    return Verdict.DIFFERENT


def is_pending(value: Value) -> bool:
    """Whether `value` waits for something a copy will know: a number or
    another run-time kind of value, as against a type, which never says more
    than its name."""
    value = force(value)
    match value:
        case NVar(pending=pending):
            return pending
        case NApp(function=function, arguments=arguments):
            head = force(function)
            if isinstance(head, PrimValue | LamValue):
                return any(is_pending(a) for a in arguments)
            return is_pending(head)
        case NField(receiver=receiver):
            return is_pending(receiver)
        case NIf(condition=condition):
            return is_pending(condition)
        case NMatch(scrutinee=scrutinee):
            return is_pending(scrutinee)
        case MetaValue():
            return True
        case _:
            return False


def is_static_only(type_: Value) -> bool:
    """Whether values of `type_` exist only while compiling: a type, a
    function that needs an argument known then, or something that holds one."""
    return static_only(type_, set())


def key_of(value: Value) -> object:
    """What two closed values share exactly when they are the same value.
    A nominal type's is its node and the outer values that node mentions."""
    value = force(value)
    match value:
        case Lit(value=literal, type=type_):
            return (type_, type(literal), literal_key(literal))
        case PrimValue(primitive=primitive, arguments=arguments):
            return (primitive, *(key_of(a) for a in arguments))
        case LamValue(node=node, env=env) | PiValue(node=node, env=env):
            return (node, *(key_of(lookup(env, name)) for name in free_names(node)))
        case DataValue(node=node, env=env):
            return (node, *(key_of(lookup(env, name)) for name in free_names(node)))
        case MakeValue(type=type_, case=case, fields=fields):
            return (key_of(type_), case, *(key_of(f) for f in fields))
        case _:
            raise InternalError(f"no key for {describe(value)}")


def describe(value: Value) -> str:
    """`value` as the program would write it."""
    value = force(value)
    match value:
        case Lit(value=literal):
            return describe_literal(literal)
        case PrimValue(primitive=primitive, arguments=arguments):
            if not arguments:
                return primitive.name
            return f"{primitive.name}({', '.join(describe(a) for a in arguments)})"
        case DataValue(node=node, env=env):
            return node.name + describe_packs(node.maker, env)
        case LamValue(node=node, env=env):
            return node.name + describe_packs(node.maker, env)
        case PiValue(node=node, env=env):
            return describe_function_type(node, env)
        case MakeValue(type=type_, case=case, fields=fields):
            return describe_made(force(type_), case, fields)
        case NVar(name=name):
            return name.text
        case NApp(function=function, arguments=arguments):
            return describe_application(force(function), arguments)
        case NField(receiver=receiver, index=index):
            return f"{describe(receiver)}.{index}"
        case NIf(condition=condition):
            return f"if ({describe(condition)}) … else …"
        case NMatch(scrutinee=scrutinee):
            return f"match ({describe(scrutinee)}) {{ … }}"
        case MetaValue():
            return "_"


#
# Names and environments
#


class Name:
    """One binder. Two names are the same when they are the same object;
    the text is for messages. `is_static` says that a type mentions the
    binder, so every copy of its function knows its value."""

    __slots__ = ("is_static", "text")

    def __init__(self, text: str, *, is_static: bool = False) -> None:
        self.text = text
        self.is_static = is_static

    def __repr__(self) -> str:
        return f"Name({self.text})"


class Thunk:
    """A binding's value, worked out when a type first asks for it."""

    __slots__ = ("compute", "value")

    def __init__(self, compute: Callable[[], Value]) -> None:
        self.compute: Callable[[], Value] | None = compute
        self.value: Value | None = None


type Env = tuple[Name, Value | Thunk, Env] | None


def bind(env: Env, name: Name, value: Value | Thunk) -> Env:
    return (name, value, env)


def lookup(env: Env, name: Name) -> Value:
    while env is not None:
        if env[0] is name:
            found = env[1]
            return thunk_value(found) if isinstance(found, Thunk) else found
        env = env[2]
    raise InternalError(f"unbound name {name.text}")


def thunk_value(thunk: Thunk) -> Value:
    if thunk.value is None:
        compute = thunk.compute
        if compute is None:
            raise InternalError("a binding's value depends on itself")
        thunk.compute = None
        thunk.value = compute()
    return thunk.value


#
# Terms
#


@dataclass(frozen=True, eq=False, slots=True)
class Var:
    name: Name


@dataclass(frozen=True, eq=False, slots=True)
class Def:
    """A top-level binding, of any module."""

    definition: Definition


type Literal_ = int | float | bool | bytes | None


@dataclass(frozen=True, eq=False, slots=True)
class Lit:
    """A scalar of the type named `type`, the unit value, or the bytes of a
    text. It is a term and its own value."""

    value: Literal_
    type: str


@dataclass(frozen=True, eq=False, slots=True)
class Prim:
    primitive: Primitive


@dataclass(frozen=True, eq=False, slots=True)
class Param:
    name: Name
    type: Term
    is_square: bool = False
    is_impl: bool = False


@dataclass(frozen=True, eq=False, slots=True)
class Pi:
    """A function type over one list of parameters: the square pack's, whose
    arguments a call never writes, then the round pack's."""

    params: tuple[Param, ...]
    result: Term
    has_round_pack: bool = True


@dataclass(eq=False, slots=True)
class Lam:
    signature: Pi
    body: Term
    name: str
    loc: Loc | None = None
    # The function whose body this one directly is, as in a curried function.
    maker: Lam | None = None


@dataclass(frozen=True, eq=False, slots=True)
class App:
    function: Term
    arguments: tuple[Term, ...]
    loc: Loc | None = None


@dataclass(frozen=True, eq=False, slots=True)
class FieldDecl:
    text: str
    name: Name
    type: Term
    is_impl: bool = False


@dataclass(frozen=True, eq=False, slots=True)
class Case:
    name: str
    fields: tuple[FieldDecl, ...]


@dataclass(eq=False, slots=True)
class Data:
    """A struct (one case), an enum, or a handle the host owns (no case).
    The node is the type's identity, together with the outer values it
    mentions."""

    kind: Literal["struct", "enum", "extern"]
    cases: tuple[Case, ...]
    name: str
    module: str
    loc: Loc
    # The function whose body this type directly is: `Box` for `Box(i32)`.
    maker: Lam | None = None


@dataclass(frozen=True, eq=False, slots=True)
class Make:
    """A value of a struct, enum or array type: which case, then its fields."""

    type: Term
    case: int
    fields: tuple[Term, ...]


@dataclass(frozen=True, eq=False, slots=True)
class Project:
    """Field `index` of a struct."""

    receiver: Term
    index: int


@dataclass(frozen=True, eq=False, slots=True)
class Arm:
    names: tuple[Name, ...]
    body: Term


@dataclass(frozen=True, eq=False, slots=True)
class Match:
    """One arm for each case of the scrutinee's enum, binding that case's fields."""

    scrutinee: Term
    arms: tuple[Arm, ...]


@dataclass(frozen=True, eq=False, slots=True)
class If:
    condition: Term
    consequence: Term
    alternative: Term


@dataclass(frozen=True, eq=False, slots=True)
class Let:
    name: Name
    value: Term
    body: Term


@dataclass(frozen=True, eq=False, slots=True)
class Await:
    """Suspend the running task and call `function` with `arguments` and
    then the task's continuation."""

    function: Term
    arguments: tuple[Term, ...]


@dataclass(frozen=True, eq=False, slots=True)
class Same:
    """A comparison of two types that was stuck where the function was
    checked. Each copy asks it again, with its own values."""

    left: Term
    right: Term
    loc: Loc
    body: Term


@dataclass(frozen=True, eq=False, slots=True)
class With:
    """`body` with `bindings` in scope: what a function or type captured."""

    bindings: tuple[tuple[Name, Term], ...]
    body: Term


@dataclass(frozen=True, eq=False, slots=True)
class MetaTerm:
    """An argument the elaborator inferred. It stands for `meta.term`."""

    meta: Meta


type Term = (
    Var
    | Def
    | Lit
    | Prim
    | Lam
    | Pi
    | App
    | Data
    | Make
    | Project
    | Match
    | If
    | Let
    | Await
    | Same
    | With
    | MetaTerm
)


class Meta:
    """A hole for an argument that is not yet inferred."""

    __slots__ = ("solution", "term", "text")

    def __init__(self, text: str) -> None:
        self.text = text
        self.solution: Value | None = None
        self.term: Term | None = None


@dataclass(eq=False, slots=True)
class Definition:
    """A top-level binding. `type` is known once its header is checked, and
    `term` once all of it is; the value is worked out on first use."""

    name: str
    module: str
    loc: Loc
    type: Value | None = None
    term: Term | None = None
    value: Value | None = None


@dataclass(frozen=True, eq=False, slots=True)
class Primitive:
    """Something the compiler or the host supplies: a type, an operator, an
    intrinsic or an extern function."""

    name: str
    kind: Literal["type", "binary", "unary", "convert", "intrinsic", "extern"]
    # The scalar type an operator works on; for a conversion, its source.
    operand: str = ""
    # A conversion's target.
    target: str = ""
    # An intrinsic's or extern's function type, which is closed.
    signature: Value | None = None
    loc: Loc | None = None


#
# Values
#


@dataclass(frozen=True, eq=False, slots=True)
class PrimValue:
    """A builtin type and its arguments, or a builtin function not yet applied."""

    primitive: Primitive
    arguments: tuple[Value, ...]


@dataclass(frozen=True, eq=False, slots=True)
class LamValue:
    node: Lam
    env: Env


@dataclass(frozen=True, eq=False, slots=True)
class PiValue:
    node: Pi
    env: Env


@dataclass(frozen=True, eq=False, slots=True)
class DataValue:
    node: Data
    env: Env


@dataclass(frozen=True, eq=False, slots=True)
class MakeValue:
    type: Value
    case: int
    fields: tuple[Value, ...]


@dataclass(frozen=True, eq=False, slots=True)
class NVar:
    """An unknown. A pending one is a value that every copy will know; any
    other is a type or the like, equal only to itself."""

    name: Name
    pending: bool = False


@dataclass(frozen=True, eq=False, slots=True)
class NApp:
    """A call that was not made: of an unknown, or of a builtin on an unknown."""

    function: Value
    arguments: tuple[Value, ...]


@dataclass(frozen=True, eq=False, slots=True)
class NField:
    receiver: Value
    index: int


@dataclass(frozen=True, eq=False, slots=True)
class NIf:
    condition: Value
    node: If
    env: Env


@dataclass(frozen=True, eq=False, slots=True)
class NMatch:
    scrutinee: Value
    node: Match
    env: Env


@dataclass(frozen=True, eq=False, slots=True)
class MetaValue:
    meta: Meta


type Value = (
    Lit
    | PrimValue
    | LamValue
    | PiValue
    | DataValue
    | MakeValue
    | NVar
    | NApp
    | NField
    | NIf
    | NMatch
    | MetaValue
)


#
# Errors that an evaluation meets; whoever asked for it says where
#


@dataclass
class Incomplete(Exception):
    """A binding whose value was asked for while it was being checked."""

    definition: Definition


@dataclass
class StaticTrap(Exception):
    """An operation that would abort the program, met while compiling."""

    message: str


@dataclass
class SameFailed(Exception):
    """A comparison that was stuck where its function was checked, and is
    false for these values."""

    node: Same
    env: Env


#
# Evaluation helpers
#


def definition_value(definition: Definition) -> Value:
    if definition.value is None:
        if definition.term is None:
            raise Incomplete(definition)
        definition.value = evaluate(definition.term, None)
    return definition.value


def project(receiver: Value, index: int) -> Value:
    receiver = force(receiver)
    if isinstance(receiver, MakeValue):
        return receiver.fields[index]
    return NField(receiver, index)


def close(node: Lam | Pi | Data, env: Env) -> Term:
    captured = captures(node, env, ())
    return With(captured, node) if captured else node


def captures(
    node: Term, env: Env, bound: tuple[Name, ...]
) -> tuple[tuple[Name, Term], ...]:
    """The names `node` mentions, with terms for what `env` holds for them.
    An unknown under its own name needs no binding."""
    captured: list[tuple[Name, Term]] = []
    for name in free_names(node):
        if name in bound:
            continue
        value = force(lookup(env, name))
        if isinstance(value, NVar) and value.name is name:
            continue
        captured.append((name, quote(value)))
    return tuple(captured)


def fresh_variable(name: Name, type_: Value) -> NVar:
    """A new unknown of `type_`, never the binder's own name: two instances
    of one function type would otherwise share an unknown."""
    return NVar(Name(name.text), pending=not is_static_only(type_))


def open_params(
    params: tuple[Param, ...], env: Env
) -> tuple[Env, tuple[NVar, ...], tuple[Value, ...]]:
    """`env` with each parameter bound to a new unknown; those unknowns, and
    the parameters' types."""
    variables: list[NVar] = []
    types: list[Value] = []
    for param in params:
        type_ = evaluate(param.type, env)
        variable = fresh_variable(param.name, type_)
        env = bind(env, param.name, variable)
        variables.append(variable)
        types.append(type_)
    return env, tuple(variables), tuple(types)


def field_types(data: DataValue, case: int) -> Iterator[tuple[FieldDecl, Value, Env]]:
    """Each field of a case with its type. A field's type may mention the
    fields before it, which stay unknown here."""
    env = data.env
    for decl in data.node.cases[case].fields:
        type_ = evaluate(decl.type, env)
        yield decl, type_, env
        env = bind(env, decl.name, fresh_variable(decl.name, type_))


#
# Free names
#


def free_names(term: Term) -> tuple[Name, ...]:
    """The names `term` mentions and does not bind, in the order met."""
    found: dict[Name, None] = {}
    collect_free(term, frozenset(), found)
    return tuple(found)


def collect_free(term: Term, bound: frozenset[Name], found: dict[Name, None]) -> None:
    match term:
        case Var(name=name):
            if name not in bound:
                found[name] = None
        case Def() | Lit() | Prim():
            pass
        case Lam(signature=signature, body=body):
            inner = collect_free_params(signature.params, bound, found)
            collect_free(signature.result, inner, found)
            collect_free(body, inner, found)
        case Pi(params=params, result=result):
            collect_free(result, collect_free_params(params, bound, found), found)
        case App(function=function, arguments=arguments):
            collect_free(function, bound, found)
            for argument in arguments:
                collect_free(argument, bound, found)
        case Data(cases=cases):
            for case in cases:
                inner = bound
                for decl in case.fields:
                    collect_free(decl.type, inner, found)
                    inner = inner | {decl.name}
        case Make(type=type_, fields=fields):
            collect_free(type_, bound, found)
            for item in fields:
                collect_free(item, bound, found)
        case Project(receiver=receiver):
            collect_free(receiver, bound, found)
        case Match(scrutinee=scrutinee, arms=arms):
            collect_free(scrutinee, bound, found)
            for arm in arms:
                collect_free(arm.body, bound | frozenset(arm.names), found)
        case If(condition=condition, consequence=consequence, alternative=alternative):
            for part in (condition, consequence, alternative):
                collect_free(part, bound, found)
        case Let(name=name, value=value, body=body):
            collect_free(value, bound, found)
            collect_free(body, bound | {name}, found)
        case Await(function=function, arguments=arguments):
            collect_free(function, bound, found)
            for argument in arguments:
                collect_free(argument, bound, found)
        case Same(left=left, right=right, body=body):
            for part in (left, right, body):
                collect_free(part, bound, found)
        case With(bindings=bindings, body=body):
            for _, value in bindings:
                collect_free(value, bound, found)
            collect_free(body, bound | frozenset(name for name, _ in bindings), found)
        case MetaTerm(meta=meta):
            if meta.term is not None:
                collect_free(meta.term, bound, found)


def collect_free_params(
    params: tuple[Param, ...], bound: frozenset[Name], found: dict[Name, None]
) -> frozenset[Name]:
    for param in params:
        collect_free(param.type, bound, found)
        bound = bound | {param.name}
    return bound


#
# Unification helpers
#


def solve(meta: Meta, value: Value, trail: list[Meta] | None) -> Verdict:
    if trail is None:
        return Verdict.STUCK
    meta.solution = value
    meta.term = quote(value)
    trail.append(meta)
    return Verdict.EQUAL


def solve_application(
    application: NApp, value: Value, trail: list[Meta] | None
) -> Verdict:
    """`?F(A)` against `Box(i32)`: `F` is the function that made the type,
    and their arguments are the same. This is how a type constructor is
    inferred."""
    head = force(application.function)
    assert isinstance(head, MetaValue)
    count = len(application.arguments)
    match value:
        case PrimValue(primitive=primitive, arguments=arguments) if (
            len(arguments) >= count
        ):
            split = len(arguments) - count
            maker: Value = PrimValue(primitive, arguments[:split])
            made = arguments[split:]
        case DataValue(node=Data(maker=Lam() as lam), env=env) if (
            len(lam.signature.params) == count
        ):
            maker = LamValue(lam, env)
            made = tuple(lookup(env, p.name) for p in lam.signature.params)
        case NApp(function=function, arguments=arguments) if len(arguments) == count:
            maker = function
            made = arguments
        case _:
            return Verdict.STUCK if trail is None else Verdict.DIFFERENT
    if solve(head.meta, maker, trail) is not Verdict.EQUAL:
        return Verdict.STUCK
    return unify_all(application.arguments, made, trail)


def unify_all(
    left: Iterable[Value], right: Iterable[Value], trail: list[Meta] | None
) -> Verdict:
    verdict = Verdict.EQUAL
    for a, b in zip(left, right, strict=True):
        match unify(a, b, trail):
            case Verdict.DIFFERENT:
                return Verdict.DIFFERENT
            case Verdict.STUCK:
                verdict = Verdict.STUCK
            case Verdict.EQUAL:
                pass
    return verdict


def unify_captures(
    node: Term, left: Env, right: Env, trail: list[Meta] | None
) -> Verdict:
    if left is right:
        return Verdict.EQUAL
    names = free_names(node)
    return unify_all(
        (lookup(left, name) for name in names),
        (lookup(right, name) for name in names),
        trail,
    )


def unify_function_types(
    left: PiValue, right: PiValue, trail: list[Meta] | None
) -> Verdict:
    a, b = left.node, right.node
    if len(a.params) != len(b.params) or a.has_round_pack != b.has_round_pack:
        return Verdict.DIFFERENT
    verdict = Verdict.EQUAL
    left_env, right_env = left.env, right.env
    for p, q in zip(a.params, b.params, strict=True):
        if (p.is_square, p.is_impl, p.name.is_static) != (
            q.is_square,
            q.is_impl,
            q.name.is_static,
        ):
            return Verdict.DIFFERENT
        left_type = evaluate(p.type, left_env)
        match unify(left_type, evaluate(q.type, right_env), trail):
            case Verdict.DIFFERENT:
                return Verdict.DIFFERENT
            case Verdict.STUCK:
                verdict = Verdict.STUCK
            case Verdict.EQUAL:
                pass
        variable = fresh_variable(p.name, left_type)
        left_env = bind(left_env, p.name, variable)
        right_env = bind(right_env, q.name, variable)
    result = unify(evaluate(a.result, left_env), evaluate(b.result, right_env), trail)
    if result is Verdict.EQUAL:
        return verdict
    return result


def unify_functions(left: Value, right: Value, trail: list[Meta] | None) -> Verdict:
    """Two functions are the same when they agree on unknown arguments."""
    signature = function_signature(left) or function_signature(right)
    if signature is None:
        return Verdict.DIFFERENT
    node, env = signature
    _, variables, _ = open_params(node.params, env)
    return unify(apply(left, variables), apply(right, variables), trail)


def function_signature(value: Value) -> tuple[Pi, Env] | None:
    match value:
        case LamValue(node=node, env=env):
            return node.signature, env
        case PrimValue(primitive=Primitive(signature=PiValue(node=node, env=env))):
            return node, env
        case _:
            return None


def is_function(value: Value) -> bool:
    match value:
        case LamValue() | NVar() | NApp() | NField():
            return True
        case PrimValue(primitive=primitive, arguments=arguments):
            return primitive.kind != "type" or len(arguments) < type_arity(primitive)
        case _:
            return False


def same_literal(left: Literal_, right: Literal_) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        return struct.pack("<d", left) == struct.pack("<d", right)
    return type(left) is type(right) and left == right


def literal_key(literal: Literal_) -> object:
    return struct.pack("<d", literal) if isinstance(literal, float) else literal


def static_only(type_: Value, seen: set[object]) -> bool:
    type_ = force(type_)
    match type_:
        case PrimValue(primitive=primitive, arguments=arguments):
            if primitive is TYPE.primitive:
                return True
            return any(static_only(a, seen) for a in arguments[:1])
        case PiValue(node=node, env=env):
            if any(p.is_square or p.name.is_static for p in node.params):
                return True
            inner, _, types = open_params(node.params, env)
            return any(static_only(t, seen) for t in types) or static_only(
                evaluate(node.result, inner), seen
            )
        case DataValue(node=node, env=env):
            if node in seen:
                return False
            seen.add(node)
            return any(
                decl.name.is_static or static_only(field_type, seen)
                for case in range(len(node.cases))
                for decl, field_type, _ in field_types(DataValue(node, env), case)
            )
        case _:
            return False


#
# Describing values
#


def describe_literal(literal: Literal_) -> str:
    match literal:
        case None:
            return "()"
        case bool():
            return "true" if literal else "false"
        case bytes():
            return '"' + literal.decode("utf-8", "replace") + '"'
        case _:
            return str(literal)


def describe_packs(maker: Lam | None, env: Env) -> str:
    """The arguments that made a type, one pack for each function around it."""
    packs: list[str] = []
    while maker is not None:
        arguments = ", ".join(
            describe(lookup(env, p.name)) for p in maker.signature.params
        )
        packs.append(f"({arguments})")
        maker = maker.maker
    return "".join(reversed(packs))


def describe_function_type(node: Pi, env: Env) -> str:
    inner, variables, types = open_params(node.params, env)
    square: list[str] = []
    round_: list[str] = []
    for param, variable, type_ in zip(node.params, variables, types, strict=True):
        written = f"{variable.name.text}: {describe(type_)}"
        if param.is_impl:
            written = "impl " + written
        (square if param.is_square else round_).append(written)
    packs = (f"[{', '.join(square)}] " if square else "") + (
        f"({', '.join(round_)}) " if node.has_round_pack else ""
    )
    return f"Π {packs}{describe(evaluate(node.result, inner))}"


def describe_made(type_: Value, case: int, fields: tuple[Value, ...]) -> str:
    if isinstance(type_, DataValue):
        shape = type_.node.cases[case]
        name = describe(type_)
        if type_.node.kind == "enum":
            name = f"{name}.{shape.name}"
            if not fields:
                return name
        written = ", ".join(
            f"{decl.text} = {describe(value)}"
            for decl, value in zip(shape.fields, fields, strict=True)
        )
        return f"{name} {{ {written} }}" if written else f"{name} {{}}"
    return f"[{', '.join(describe(f) for f in fields)}]"


def describe_application(function: Value, arguments: tuple[Value, ...]) -> str:
    written = [describe(a) for a in arguments]
    if isinstance(function, PrimValue):
        operator = function.primitive
        if operator.kind == "binary":
            return f"{written[0]} {operator.name} {written[1]}"
        if operator.kind == "unary":
            return f"{operator.name}{written[0]}"
        if operator.kind == "convert":
            return f"{operator.target}({written[0]})"
    return f"{describe(function)}({', '.join(written)})"


#
# Builtin types and operators
#


def builtin_type(name: str) -> PrimValue:
    return PrimValue(TYPE_PRIMITIVES[name], ())


def array_type(element: Value, length: Value) -> PrimValue:
    return PrimValue(TYPE_PRIMITIVES["Arr"], (element, length))


def function_type(params: tuple[Value, ...], result: Value) -> PiValue:
    """The closed type of a function from `params` to `result`."""
    names = tuple(Name(f"x{i}") for i in range(len(params)))
    return PiValue(
        Pi(
            tuple(
                Param(name, quote(type_))
                for name, type_ in zip(names, params, strict=True)
            ),
            quote(result),
        ),
        None,
    )


def scalar_name(type_: Value) -> str | None:
    """The name of `type_` when it is a number type or `bool`."""
    type_ = force(type_)
    if (
        isinstance(type_, PrimValue)
        and not type_.arguments
        and type_.primitive.name in SCALARS
    ):
        return type_.primitive.name
    return None


def binary_primitive(operator: vocab.BinaryOperator, operand: str) -> Primitive:
    return OPERATORS["binary", operator, operand]


def unary_primitive(operator: vocab.UnaryOperator, operand: str) -> Primitive:
    return OPERATORS["unary", operator, operand]


def convert_primitive(source: str, target: str) -> Primitive:
    return OPERATORS["convert", source, target]


def type_arity(primitive: Primitive) -> int:
    return TYPE_ARITY[primitive.name]


def primitive_arity(primitive: Primitive) -> int:
    match primitive.kind:
        case "type":
            return TYPE_ARITY[primitive.name]
        case "binary":
            return 2
        case "unary" | "convert":
            return 1
        case "intrinsic" | "extern":
            assert isinstance(primitive.signature, PiValue)
            return len(primitive.signature.node.params)


def primitive_type(primitive: Primitive) -> Value:
    """The type of a builtin: `Type` for a type, a function type otherwise."""
    match primitive.kind:
        case "type":
            return TYPE_FORMERS.get(primitive.name, TYPE)
        case "binary":
            operand = builtin_type(primitive.operand)
            result = vocab.binary_result(primitive.name, primitive.operand)
            assert result is not None
            return function_type((operand, operand), builtin_type(result))
        case "unary":
            operand = builtin_type(primitive.operand)
            return function_type((operand,), operand)
        case "convert":
            return function_type(
                (builtin_type(primitive.operand),), builtin_type(primitive.target)
            )
        case "intrinsic" | "extern":
            assert primitive.signature is not None
            return primitive.signature


TYPE_ARITY = {
    "Type": 0,
    **dict.fromkeys(vocab.NUMBERS, 0),
    "bool": 0,
    "unit": 0,
    "never": 0,
    "Arr": 2,
    "Arc": 1,
    "Span": 1,
    "Ptr": 1,
    "Cont": 1,
}

TYPE_PRIMITIVES = {name: Primitive(name, "type") for name in TYPE_ARITY}

SCALARS = frozenset((*vocab.NUMBERS, "bool"))

TYPE = builtin_type("Type")
BOOL = builtin_type("bool")
UNIT = builtin_type("unit")
NEVER = builtin_type("never")
USIZE = builtin_type("usize")


def type_former(*params: tuple[str, Value]) -> PiValue:
    """The type of a builtin type that takes arguments, all of them static."""
    return PiValue(
        Pi(
            tuple(
                Param(Name(text, is_static=True), quote(type_))
                for text, type_ in params
            ),
            quote(TYPE),
        ),
        None,
    )


TYPE_FORMERS = {
    "Arr": type_former(("T", TYPE), ("n", USIZE)),
    "Arc": type_former(("T", TYPE)),
    "Span": type_former(("T", TYPE)),
    "Ptr": type_former(("T", TYPE)),
    "Cont": type_former(("T", TYPE)),
}
# What a text literal holds: a `Span(u8)` that is never counted or freed.
BYTES = "bytes"


def make_operators() -> dict[tuple[str, str, str], Primitive]:
    operators: dict[tuple[str, str, str], Primitive] = {}
    for operand in SCALARS:
        for binary in vocab.BINARY_OPERATORS:
            if vocab.binary_result(binary, operand) is not None:
                operators["binary", binary, operand] = Primitive(
                    binary, "binary", operand
                )
        for unary in vocab.UNARY_OPERATORS:
            if vocab.unary_result(unary, operand) is not None:
                operators["unary", unary, operand] = Primitive(unary, "unary", operand)
    for source in vocab.NUMBERS:
        for target in vocab.NUMBERS:
            operators["convert", source, target] = Primitive(
                target, "convert", source, target
            )
    return operators


OPERATORS = make_operators()


def apply_primitive(primitive: Primitive, arguments: tuple[Value, ...]) -> Value:
    """A builtin applied. With only its first arguments, as a generic
    intrinsic has once its square pack is inferred, it waits for the rest."""
    forced = tuple(force(a) for a in arguments)
    if len(forced) < primitive_arity(primitive):
        return PrimValue(primitive, forced)
    match primitive.kind:
        case "type":
            return PrimValue(primitive, forced)
        case "binary":
            left, right = forced
            if isinstance(left, Lit) and isinstance(right, Lit):
                return fold_binary(primitive, left, right)
        case "unary":
            (operand,) = forced
            if isinstance(operand, Lit):
                return fold_unary(primitive, operand)
        case "convert":
            (operand,) = forced
            if isinstance(operand, Lit):
                assert isinstance(operand.value, int | float)
                return Lit(
                    convert_number(operand.value, primitive.operand, primitive.target),
                    primitive.target,
                )
        case "intrinsic" | "extern":
            folded = fold_intrinsic(primitive, forced)
            if folded is not None:
                return folded
            if not any(is_neutral(a) for a in forced):
                raise StaticTrap(f"{primitive.name} cannot run while compiling")
    return NApp(PrimValue(primitive, ()), forced)


def is_neutral(value: Value) -> bool:
    return isinstance(value, NVar | NApp | NField | NIf | NMatch | MetaValue)


def fold_intrinsic(primitive: Primitive, arguments: tuple[Value, ...]) -> Value | None:
    """What an intrinsic gives when its arguments are known, for the few
    that can run while compiling."""
    match primitive.name, arguments:
        case "arc_new", (_, _):
            return PrimValue(primitive, arguments)
        case "arc_get", (
            _,
            PrimValue(primitive=Primitive(name="arc_new"), arguments=(_, held)),
        ):
            return held
        case "array_len", (_, length, _):
            return length
        case "array_index", (_, _, MakeValue(fields=items), Lit(value=int() as at)):
            if at >= len(items):
                raise StaticTrap(f"index {at} is past the end of {len(items)} items")
            return items[at]
        case _:
            return None


def fold_binary(primitive: Primitive, left: Lit, right: Lit) -> Lit:
    operator, operand = primitive.name, primitive.operand
    a, b = left.value, right.value
    assert isinstance(a, int | float) and isinstance(b, int | float)
    match operator:
        case "==":
            return Lit(a == b, "bool")
        case "!=":
            return Lit(a != b, "bool")
        case "<":
            return Lit(a < b, "bool")
        case "<=":
            return Lit(a <= b, "bool")
        case ">":
            return Lit(a > b, "bool")
        case ">=":
            return Lit(a >= b, "bool")
        case _:
            pass
    if operand in vocab.FLOATS:
        return Lit(round_float(float_arithmetic(operator, a, b), operand), operand)
    assert isinstance(a, int) and isinstance(b, int)
    return Lit(wrap_integer(integer_arithmetic(operator, a, b, operand), operand), operand)


def float_arithmetic(operator: str, a: float, b: float) -> float:
    match operator:
        case "+":
            return a + b
        case "-":
            return a - b
        case "*":
            return a * b
        case "/":
            if b == 0:
                if a == 0 or math.isnan(a):
                    return math.nan
                return math.copysign(math.inf, a) * math.copysign(1.0, b)
            return a / b
        case _:
            raise InternalError(f"no float operator {operator}")


def integer_arithmetic(operator: str, a: int, b: int, operand: str) -> int:
    bits = vocab.INT_BITS[operand]
    match operator:
        case "+":
            return a + b
        case "-":
            return a - b
        case "*":
            return a * b
        case "/" | "%":
            low, _ = vocab.limits(operand)
            if b == 0:
                raise StaticTrap("division by zero")
            if a == low and b == -1:
                raise StaticTrap(f"{a} / -1 does not fit {operand}")
            quotient = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
            return quotient if operator == "/" else a - quotient * b
        case "&":
            return a & b
        case "|":
            return a | b
        case "^":
            return a ^ b
        case "<<":
            return a << (b % bits)
        case ">>":
            return a >> (b % bits)
        case _:
            raise InternalError(f"no integer operator {operator}")


def fold_unary(primitive: Primitive, operand: Lit) -> Lit:
    value = operand.value
    match primitive.name:
        case "!":
            return Lit(not value, "bool")
        case "~":
            assert isinstance(value, int)
            return Lit(wrap_integer(~value, primitive.operand), primitive.operand)
        case _:
            assert isinstance(value, int | float)
            if primitive.operand in vocab.FLOATS:
                return Lit(-value, primitive.operand)
            return Lit(wrap_integer(-value, primitive.operand), primitive.operand)


def wrap_integer(value: int, type_: str) -> int:
    bits = vocab.INT_BITS[type_]
    value &= (1 << bits) - 1
    if type_ in vocab.SIGNED and value >= 1 << (bits - 1):
        value -= 1 << bits
    return value


def round_float(value: float, type_: str) -> float:
    if type_ == "f64":
        return value
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError:
        return math.copysign(math.inf, value)


def convert_number(value: int | float, source: str, target: str) -> int | float:
    """As the machine converts: an integer keeps its low bits, and a float
    becomes the nearest integer toward zero that fits."""
    if target in vocab.FLOATS:
        return round_float(float(value), target)
    if source in vocab.FLOATS:
        low, high = vocab.limits(target)
        if math.isnan(value):
            return 0
        if value <= low:
            return low
        if value >= high:
            return high
        return int(value)
    return wrap_integer(int(value), target)

