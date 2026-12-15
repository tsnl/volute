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
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from . import vocab
from .excepts import InternalError
from .source import Loc

__all__ = [
    "BOOL",
    "BYTES",
    "IO",
    "NEVER",
    "SCALARS",
    "TYPE",
    "TYPE_PRIMITIVES",
    "UNIT",
    "USIZE",
    "App",
    "Arm",
    "Await",
    "BinaryOperation",
    "Case",
    "Conversion",
    "Data",
    "DataValue",
    "Def",
    "Definition",
    "Env",
    "FieldDecl",
    "If",
    "Incomplete",
    "Join",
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
    "NSame",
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
    "Split",
    "StaticTrap",
    "Supplied",
    "Term",
    "Thunk",
    "TypeFormer",
    "UnaryOperation",
    "Value",
    "Var",
    "Verdict",
    "With",
    "and_type",
    "apply",
    "apply_primitive",
    "array_type",
    "binary_primitive",
    "bind",
    "bind_self",
    "builtin_type",
    "convert_primitive",
    "definition_value",
    "describe",
    "evaluate",
    "field_types",
    "force",
    "free_names",
    "function_type",
    "is_and",
    "is_io",
    "is_static_only",
    "is_type_former",
    "is_unit",
    "is_zero_context",
    "key_of",
    "lookup",
    "lookup_opt",
    "open_params",
    "primitive_name",
    "primitive_type",
    "project",
    "quote",
    "round_float",
    "scalar_name",
    "split_params",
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
        case Join(left_type=lt, right_type=rt, left=left, right=right):
            lv = force(evaluate(lt, env))
            rv = force(evaluate(rt, env))
            if is_unit(lv) and is_unit(rv):
                return Lit(None, "unit")
            if is_unit(lv):
                return evaluate(right, env)
            if is_unit(rv):
                return evaluate(left, env)
            return MakeValue(
                and_type(lv, rv), 0, (evaluate(left, env), evaluate(right, env))
            )
        case Split(left_type=lt, right_type=rt, receiver=receiver, side=side):
            lv = force(evaluate(lt, env))
            rv = force(evaluate(rt, env))
            if is_unit(lv) and is_unit(rv):
                return Lit(None, "unit")
            if is_unit(lv):
                return Lit(None, "unit") if side == 0 else evaluate(receiver, env)
            if is_unit(rv):
                return evaluate(receiver, env) if side == 0 else Lit(None, "unit")
            if (side == 0 and is_zero_context(lv)) or (
                side == 1 and is_zero_context(rv)
            ):
                return Lit(None, "unit")
            return project(evaluate(receiver, env), side)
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
            verdict = unify(evaluate(left, env), evaluate(right, env))
            if verdict is Verdict.DIFFERENT:
                raise SameFailed(term, env)
            if verdict is Verdict.STUCK:
                return NSame(term, env, evaluate(body, env))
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
            env = bind_self(node, env, function)
            for param, argument in zip(node.signature.params, arguments, strict=True):
                env = bind(env, param.name, argument)
            return evaluate(node.body, env)
        case PrimValue(primitive=primitive, arguments=before):
            return apply_primitive(primitive, (*before, *arguments))
        case _:
            return NApp(function, arguments)


def bind_self(node: Lam, env: Env, function: Value) -> Env:
    """`env` with the name `node`'s body calls it by bound to `function`."""
    if node.self_name is None:
        return env
    return bind(env, node.self_name, function)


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
        case NSame(node=node, env=env, body=body):
            waiting = Same(node.left, node.right, node.loc, quote(body))
            captured = captures(waiting, env, ())
            return With(captured, waiting) if captured else waiting
        case MetaValue(meta=meta):
            return MetaTerm(meta)


class Verdict(Enum):
    EQUAL = "equal"
    DIFFERENT = "different"
    STUCK = "stuck"


def unify(
    left: Value,
    right: Value,
    trail: list[Meta] | None = None,
    forbidden: frozenset[Name] = frozenset(),
) -> Verdict:
    """Whether two values are the same. A hole on either side is solved to
    the other when `trail` is given, which then lists it. `STUCK` means that
    the answer waits for a value that each copy of the function knows."""
    left, right = force(left), force(right)
    if isinstance(left, NSame):
        left = force(left.body)
    if isinstance(right, NSame):
        right = force(right.body)
    if left is right:
        return Verdict.EQUAL
    if isinstance(left, MetaValue):
        return solve(left.meta, right, trail, forbidden)
    if isinstance(right, MetaValue):
        return solve(right.meta, left, trail, forbidden)
    match left, right:
        case Lit(), Lit():
            same = left.type == right.type and same_literal(left.value, right.value)
            return Verdict.EQUAL if same else Verdict.DIFFERENT
        case PrimValue(), PrimValue():
            if left.primitive is not right.primitive or len(left.arguments) != len(
                right.arguments
            ):
                return Verdict.DIFFERENT
            return unify_all(left.arguments, right.arguments, trail, forbidden)
        case DataValue(), DataValue():
            if left.node is not right.node:
                return Verdict.DIFFERENT
            return unify_captures(left.node, left.env, right.env, trail, forbidden)
        case MakeValue(), MakeValue():
            if left.case != right.case or len(left.fields) != len(right.fields):
                return Verdict.DIFFERENT
            return unify_all(
                (left.type, *left.fields), (right.type, *right.fields), trail, forbidden
            )
        case PiValue(), PiValue():
            return unify_function_types(left, right, trail, forbidden)
        case LamValue(), LamValue() if left.node is right.node:
            if (
                unify_captures(left.node, left.env, right.env, None, forbidden)
                is Verdict.EQUAL
            ):
                return Verdict.EQUAL
            return unify_functions(left, right, trail, forbidden)
        case (LamValue(), _) | (_, LamValue()) if is_function(left) and is_function(
            right
        ):
            return unify_functions(left, right, trail, forbidden)
        case NVar(), NVar() if left.name is right.name:
            return Verdict.EQUAL
        case NApp(), NApp():
            if len(left.arguments) == len(right.arguments):
                head = unify(left.function, right.function, trail, forbidden)
                if head is Verdict.EQUAL:
                    spine = unify_all(left.arguments, right.arguments, trail, forbidden)
                    if spine is Verdict.EQUAL:
                        return Verdict.EQUAL
        case NField(), NField() if left.index == right.index:
            if unify(left.receiver, right.receiver, trail, forbidden) is Verdict.EQUAL:
                return Verdict.EQUAL
        case NIf(), NIf() if left.node is right.node:
            if (
                unify(left.condition, right.condition, trail, forbidden)
                is Verdict.EQUAL
                and unify_captures(left.node, left.env, right.env, None, forbidden)
                is Verdict.EQUAL
            ):
                return Verdict.EQUAL
        case NMatch(), NMatch() if left.node is right.node:
            if (
                unify(left.scrutinee, right.scrutinee, trail, forbidden)
                is Verdict.EQUAL
                and unify_captures(left.node, left.env, right.env, None, forbidden)
                is Verdict.EQUAL
            ):
                return Verdict.EQUAL
        case _:
            pass
    if isinstance(left, NApp) and isinstance(force(left.function), MetaValue):
        return solve_application(left, right, trail, forbidden)
    if isinstance(right, NApp) and isinstance(force(right.function), MetaValue):
        return solve_application(right, left, trail, forbidden)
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
            return is_pending(function) or any(is_pending(a) for a in arguments)
        case NField(receiver=receiver):
            return is_pending(receiver)
        case NIf(condition=condition):
            return is_pending(condition)
        case NMatch(scrutinee=scrutinee):
            return is_pending(scrutinee)
        case NSame(body=body):
            return is_pending(body)
        case MetaValue():
            return True
        case _:
            return False


def is_static_only(type_: Value) -> bool:
    """Whether values of `type_` exist only while compiling: a type, a
    function that needs an argument known then, or something that holds one."""
    return static_only(type_, [])


def key_of(value: Value) -> object:
    """What two closed values share exactly when they are the same value.
    Function types are keyed structurally (alpha-equivalently); nominal types
    by their node and captured values."""
    return key_of_at(value, 0, {})


def key_of_at(value: Value, depth: int, bound: Mapping[Name, int]) -> object:
    value = force(value)
    if isinstance(value, NSame):
        value = force(value.body)
    match value:
        case Lit(value=literal, type=type_):
            return (type_, type(literal), literal_key(literal))
        case PrimValue(primitive=primitive, arguments=arguments):
            return (primitive, *(key_of_at(a, depth, bound) for a in arguments))
        case PiValue(node=node, env=env):
            param_keys: list[object] = []
            inner = env
            next_bound = dict(bound)
            cur = depth
            for param in node.params:
                ptype = force(evaluate(param.type, inner))
                if param.is_impl and is_unit(ptype):
                    inner = bind(inner, param.name, Lit(None, "unit"))
                    continue
                param_keys.append(
                    (
                        param.is_square,
                        param.is_impl,
                        param.name.is_static,
                        key_of_at(ptype, cur, next_bound),
                    )
                )
                var = Name(param.name.text)
                next_bound[var] = cur
                inner = bind(inner, param.name, NVar(var))
                cur += 1
            res_key = key_of_at(evaluate(node.result, inner), cur, next_bound)
            return ("pi", node.has_round_pack, tuple(param_keys), res_key)
        case LamValue(node=node, env=env):
            return (
                node,
                *(
                    key_of_at(lookup(env, name), depth, bound)
                    for name in free_names(node)
                ),
            )
        case DataValue(node=node, env=env):
            return (
                node,
                *(
                    key_of_at(lookup(env, name), depth, bound)
                    for name in free_names(node)
                ),
            )
        case MakeValue(type=type_, case=case, fields=fields):
            return (
                key_of_at(type_, depth, bound),
                case,
                *(key_of_at(f, depth, bound) for f in fields),
            )
        case NVar(name=name) if name in bound:
            return ("bvar", bound[name])
        case _:
            raise InternalError(f"no key for {describe(value)}")


def describe(value: Value) -> str:
    """`value` as the program would write it."""
    value = force(value)
    match value:
        case Lit(value=literal):
            return describe_literal(literal)
        case PrimValue(primitive=primitive, arguments=arguments):
            name = primitive_name(primitive)
            if not arguments:
                return name
            if primitive is TYPE_PRIMITIVES["Phantom"] and len(arguments) == 2:
                return f"Phantom({describe(arguments[1])})"
            if primitive is TYPE_PRIMITIVES["And"] and len(arguments) == 2:
                return f"{describe(arguments[0])} | {describe(arguments[1])}"
            return f"{name}({', '.join(describe(a) for a in arguments)})"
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
        case NSame(body=body):
            return describe(body)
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
    found = lookup_opt(env, name)
    if found is None:
        raise InternalError(f"unbound name {name.text}")
    return found


def lookup_opt(env: Env, name: Name) -> Value | None:
    while env is not None:
        if env[0] is name:
            found = env[1]
            return thunk_value(found) if isinstance(found, Thunk) else found
        env = env[2]
    return None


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

# What a text literal holds: a `Span(u8)` that is never counted or freed.
type Bytes = Literal["bytes"]


@dataclass(frozen=True, eq=False, slots=True)
class Lit:
    """A scalar of the type named `type`, the unit value, or the bytes of a
    text. It is a term and its own value."""

    value: Literal_
    type: vocab.PrimitiveType | Bytes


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
    arguments a call never writes, then the round pack's, then an optional
    implicit context parameter (`is_impl=True`)."""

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
    # The name its body calls it by, when it calls itself from a block.
    self_name: Name | None = None


@dataclass(frozen=True, eq=False, slots=True)
class App:
    """A call."""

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
class Join:
    """Build a value of `And(left_type, right_type)`, collapsing `unit` halves."""

    left_type: Term
    right_type: Term
    left: Term
    right: Term


@dataclass(frozen=True, eq=False, slots=True)
class Split:
    """Project side `0` or `1` of `And(left_type, right_type)`, collapsing `unit` halves."""

    left_type: Term
    right_type: Term
    receiver: Term
    side: Literal[0, 1]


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
    loc: Loc | None = None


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
    | Join
    | Split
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

    __slots__ = ("solution", "term", "text", "type")

    def __init__(self, text: str, type_: Value | None = None) -> None:
        self.text = text
        self.type: Value | None = type_
        self.solution: Value | None = None
        self.term: Term | None = None

    def assign(self, value: Value, term: Term) -> None:
        self.solution = value
        self.term = term

    def clear(self) -> None:
        self.solution = None
        self.term = None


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
class TypeFormer:
    """A builtin type, or one that takes arguments: `i32`, `Arr`."""

    name: str


@dataclass(frozen=True, eq=False, slots=True)
class BinaryOperation:
    """`operator` on two scalars of the type `operand`, as one instruction."""

    operator: vocab.BinaryOperator
    operand: vocab.PrimitiveType


@dataclass(frozen=True, eq=False, slots=True)
class UnaryOperation:
    operator: vocab.UnaryOperator
    operand: vocab.PrimitiveType


@dataclass(frozen=True, eq=False, slots=True)
class Conversion:
    """A number of the type `source` as one of the type `target`."""

    source: vocab.PrimitiveType
    target: vocab.PrimitiveType


@dataclass(frozen=True, eq=False, slots=True)
class Supplied:
    """A function that the compiler supplies (an intrinsic) or the host
    does (an extern), under its link name. Its type is closed."""

    name: str
    is_intrinsic: bool
    signature: PiValue
    loc: Loc


# What the compiler or the host supplies.
type Primitive = TypeFormer | BinaryOperation | UnaryOperation | Conversion | Supplied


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
class NSame:
    """A stuck `Same` check carried forward so quoting does not drop it."""

    node: Same
    env: Env
    body: Value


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
    | NSame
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
    """The names `node` mentions (plus any maker parameters present in `env`),
    with terms for what `env` holds for them."""
    names: dict[Name, None] = dict.fromkeys(free_names(node))
    if isinstance(node, Data | Lam):
        maker = node.maker
        while maker is not None:
            for p in maker.signature.params:
                names.setdefault(p.name, None)
            maker = maker.maker
    captured: list[tuple[Name, Term]] = []
    for name in names:
        if name in bound:
            continue
        found = lookup_opt(env, name)
        if found is None:
            continue
        value = force(found)
        if isinstance(value, NVar) and value.name is name:
            continue
        captured.append((name, quote(value)))
    return tuple(captured)


def fresh_variable(name: Name, type_: Value) -> NVar:
    """A new unknown of `type_`, never the binder's own name: two instances
    of one function type would otherwise share an unknown."""
    return NVar(Name(name.text), pending=not is_type_former(type_))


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


def is_type_former(type_: Value) -> bool:
    """Whether a value of `type_` is a type, or a function that makes one."""
    type_ = force(type_)
    return isinstance(type_, PiValue) or (
        isinstance(type_, PrimValue) and type_.primitive is TYPE.primitive
    )


def field_types(data: DataValue, case: int) -> Iterator[tuple[FieldDecl, Value, Env]]:
    """Each field of a case with its type. A field's type may mention the
    fields before it, which stay unknown here."""
    env = data.env
    for decl in data.node.cases[case].fields:
        type_ = evaluate(decl.type, env)
        yield decl, type_, env
        # Whether the field's type is static-only is not asked here: that
        # question is answered by walking fields, this one among them.
        unknown = NVar(Name(decl.name.text), pending=not is_type_former(type_))
        env = bind(env, decl.name, unknown)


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
        case Lam(signature=signature, body=body, self_name=self_name):
            if self_name is not None:
                bound = bound | {self_name}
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
        case Join(left_type=lt, right_type=rt, left=left, right=right):
            collect_free(lt, bound, found)
            collect_free(rt, bound, found)
            collect_free(left, bound, found)
            collect_free(right, bound, found)
        case Split(left_type=lt, right_type=rt, receiver=receiver):
            collect_free(lt, bound, found)
            collect_free(rt, bound, found)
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


def solve(
    meta: Meta,
    value: Value,
    trail: list[Meta] | None,
    forbidden: frozenset[Name] = frozenset(),
) -> Verdict:
    if trail is None:
        return Verdict.STUCK
    if occurs_in(meta, value) or escapes_scope(value, forbidden):
        return Verdict.DIFFERENT
    if meta.type is not None and not value_fits_type(value, meta.type):
        return Verdict.DIFFERENT
    meta.assign(value, quote(value))
    trail.append(meta)
    return Verdict.EQUAL


def occurs_in(meta: Meta, value: Value) -> bool:
    """Whether `meta` appears anywhere inside `value`."""
    value = force(value)
    match value:
        case MetaValue(meta=other):
            return other is meta
        case PrimValue(arguments=arguments):
            return any(occurs_in(meta, a) for a in arguments)
        case MakeValue(type=type_, fields=fields):
            return occurs_in(meta, type_) or any(occurs_in(meta, f) for f in fields)
        case (
            DataValue(node=node, env=env)
            | LamValue(node=node, env=env)
            | PiValue(node=node, env=env)
        ):
            return any(
                occurs_in(meta, found)
                for name in free_names(node)
                if (found := lookup_opt(env, name)) is not None
            )
        case NApp(function=function, arguments=arguments):
            return occurs_in(meta, function) or any(
                occurs_in(meta, a) for a in arguments
            )
        case NField(receiver=receiver):
            return occurs_in(meta, receiver)
        case NIf(condition=condition, node=node, env=env):
            return occurs_in(meta, condition) or any(
                occurs_in(meta, found)
                for name in free_names(node)
                if (found := lookup_opt(env, name)) is not None
            )
        case NMatch(scrutinee=scrutinee, node=node, env=env):
            return occurs_in(meta, scrutinee) or any(
                occurs_in(meta, found)
                for name in free_names(node)
                if (found := lookup_opt(env, name)) is not None
            )
        case NSame(body=body):
            return occurs_in(meta, body)
        case _:
            return False


def escapes_scope(value: Value, forbidden: frozenset[Name]) -> bool:
    """Whether `value` mentions a binder unknown that does not exist outside."""
    if not forbidden:
        return False
    value = force(value)
    match value:
        case NVar(name=name):
            return name in forbidden
        case PrimValue(arguments=arguments):
            return any(escapes_scope(a, forbidden) for a in arguments)
        case MakeValue(type=type_, fields=fields):
            return escapes_scope(type_, forbidden) or any(
                escapes_scope(f, forbidden) for f in fields
            )
        case (
            DataValue(node=node, env=env)
            | LamValue(node=node, env=env)
            | PiValue(node=node, env=env)
        ):
            return any(
                escapes_scope(found, forbidden)
                for name in free_names(node)
                if (found := lookup_opt(env, name)) is not None
            )
        case NApp(function=function, arguments=arguments):
            return escapes_scope(function, forbidden) or any(
                escapes_scope(a, forbidden) for a in arguments
            )
        case NField(receiver=receiver):
            return escapes_scope(receiver, forbidden)
        case NIf(condition=condition, node=node, env=env):
            return escapes_scope(condition, forbidden) or any(
                escapes_scope(found, forbidden)
                for name in free_names(node)
                if (found := lookup_opt(env, name)) is not None
            )
        case NMatch(scrutinee=scrutinee, node=node, env=env):
            return escapes_scope(scrutinee, forbidden) or any(
                escapes_scope(found, forbidden)
                for name in free_names(node)
                if (found := lookup_opt(env, name)) is not None
            )
        case NSame(body=body):
            return escapes_scope(body, forbidden)
        case _:
            return False


def value_fits_type(value: Value, expected: Value) -> bool:
    """Conservative type compatibility check when solving a typed meta."""
    value, expected = force(value), force(expected)
    if isinstance(value, NVar | NApp | NField | NIf | NMatch | NSame | MetaValue):
        return True
    if isinstance(expected, NVar | NApp | NField | NIf | NMatch | NSame | MetaValue):
        return True
    match expected:
        case PrimValue(primitive=TypeFormer(name="Type"), arguments=()):
            if isinstance(value, DataValue | PiValue):
                return True
            return (
                isinstance(value, PrimValue)
                and isinstance(value.primitive, TypeFormer)
                and len(value.arguments) == primitive_arity(value.primitive)
            )
        case PiValue():
            if isinstance(value, LamValue):
                return (
                    unify(PiValue(value.node.signature, value.env), expected)
                    is not Verdict.DIFFERENT
                )
            if isinstance(value, PrimValue):
                rem = remaining_primitive_type(value.primitive, value.arguments)
                return rem is not None and unify(rem, expected) is not Verdict.DIFFERENT
            return False
        case PrimValue(primitive=TypeFormer(name=name), arguments=()) if (
            name in SCALARS or name == "unit"
        ):
            return isinstance(value, Lit) and value.type == name
        case DataValue() | PrimValue(primitive=TypeFormer(name="Arr" | "Phantom")):
            return (
                isinstance(value, MakeValue)
                and unify(value.type, expected) is not Verdict.DIFFERENT
            )
        case PrimValue(primitive=TypeFormer(name="Arc"), arguments=(target,)):
            return (
                isinstance(value, PrimValue)
                and isinstance(value.primitive, Supplied)
                and value.primitive.name == "arc_new"
                and len(value.arguments) == 2
                and unify(value.arguments[0], target) is not Verdict.DIFFERENT
            )
        case _:
            return True


def remaining_primitive_type(
    primitive: Primitive, before: tuple[Value, ...]
) -> PiValue | None:
    sig = force(primitive_type(primitive))
    if not isinstance(sig, PiValue) or len(before) >= len(sig.node.params):
        return None
    env = sig.env
    for param, arg in zip(sig.node.params, before, strict=False):
        env = bind(env, param.name, arg)
    return PiValue(
        Pi(sig.node.params[len(before) :], sig.node.result, sig.node.has_round_pack),
        env,
    )


def rollback_trail(trail: list[Meta], mark: int) -> None:
    while len(trail) > mark:
        trail.pop().clear()


def solve_application(
    application: NApp,
    value: Value,
    trail: list[Meta] | None,
    forbidden: frozenset[Name] = frozenset(),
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
        case DataValue(node=Data(maker=Lam() as lam), env=env) if len(
            lam.signature.params
        ) == count and all(
            lookup_opt(env, p.name) is not None for p in lam.signature.params
        ):
            maker = LamValue(lam, env)
            made = tuple(lookup(env, p.name) for p in lam.signature.params)
        case NApp(function=function, arguments=arguments) if len(arguments) == count:
            maker = function
            made = arguments
        case _:
            if trail is None or is_pending(value):
                return Verdict.STUCK
            return Verdict.DIFFERENT
    if trail is None:
        return Verdict.STUCK
    mark = len(trail)
    head_verdict = solve(head.meta, maker, trail, forbidden)
    if head_verdict is not Verdict.EQUAL:
        rollback_trail(trail, mark)
        return head_verdict
    args_verdict = unify_all(application.arguments, made, trail, forbidden)
    if args_verdict is Verdict.DIFFERENT:
        rollback_trail(trail, mark)
    return args_verdict


def unify_all(
    left: Iterable[Value],
    right: Iterable[Value],
    trail: list[Meta] | None,
    forbidden: frozenset[Name] = frozenset(),
) -> Verdict:
    verdict = Verdict.EQUAL
    for a, b in zip(left, right, strict=True):
        match unify(a, b, trail, forbidden):
            case Verdict.DIFFERENT:
                return Verdict.DIFFERENT
            case Verdict.STUCK:
                verdict = Verdict.STUCK
            case Verdict.EQUAL:
                pass
    return verdict


def unify_captures(
    node: Term,
    left: Env,
    right: Env,
    trail: list[Meta] | None,
    forbidden: frozenset[Name] = frozenset(),
) -> Verdict:
    if left is right:
        return Verdict.EQUAL
    names = free_names(node)
    return unify_all(
        (lookup(left, name) for name in names),
        (lookup(right, name) for name in names),
        trail,
        forbidden,
    )


def split_params(
    params: tuple[Param, ...],
) -> tuple[tuple[Param, ...], Param | None]:
    """Split a function's parameters into `(regular, context)`."""
    if params and params[-1].is_impl:
        return params[:-1], params[-1]
    return params, None


def unify_function_types(
    left: PiValue,
    right: PiValue,
    trail: list[Meta] | None,
    forbidden: frozenset[Name] = frozenset(),
) -> Verdict:
    a, b = left.node, right.node
    a_regular, a_impl = split_params(a.params)
    b_regular, b_impl = split_params(b.params)
    if (len(a_regular), a.has_round_pack) != (len(b_regular), b.has_round_pack):
        return Verdict.DIFFERENT
    verdict = Verdict.EQUAL
    left_env, right_env = left.env, right.env
    inner_forbidden = forbidden
    for p, q in zip(a_regular, b_regular, strict=True):
        if (p.is_square, p.is_impl, p.name.is_static) != (
            q.is_square,
            q.is_impl,
            q.name.is_static,
        ):
            return Verdict.DIFFERENT
        left_type = evaluate(p.type, left_env)
        match unify(left_type, evaluate(q.type, right_env), trail, inner_forbidden):
            case Verdict.DIFFERENT:
                return Verdict.DIFFERENT
            case Verdict.STUCK:
                verdict = Verdict.STUCK
            case Verdict.EQUAL:
                pass
        variable = fresh_variable(p.name, left_type)
        inner_forbidden = inner_forbidden | {variable.name}
        left_env = bind(left_env, p.name, variable)
        right_env = bind(right_env, q.name, variable)
    a_ctx = evaluate(a_impl.type, left_env) if a_impl is not None else UNIT
    b_ctx = evaluate(b_impl.type, right_env) if b_impl is not None else UNIT
    match unify(a_ctx, b_ctx, trail, inner_forbidden):
        case Verdict.DIFFERENT:
            return Verdict.DIFFERENT
        case Verdict.STUCK:
            verdict = Verdict.STUCK
        case Verdict.EQUAL:
            pass
    if a_impl is not None or b_impl is not None:
        ctx_param = a_impl if a_impl is not None else b_impl
        assert ctx_param is not None
        variable = fresh_variable(ctx_param.name, a_ctx)
        inner_forbidden = inner_forbidden | {variable.name}
        if a_impl is not None:
            left_env = bind(left_env, a_impl.name, variable)
        if b_impl is not None:
            right_env = bind(right_env, b_impl.name, variable)
    result = unify(
        evaluate(a.result, left_env),
        evaluate(b.result, right_env),
        trail,
        inner_forbidden,
    )
    if result is Verdict.EQUAL:
        return verdict
    return result


def unify_functions(
    left: Value,
    right: Value,
    trail: list[Meta] | None,
    forbidden: frozenset[Name] = frozenset(),
) -> Verdict:
    """Two functions are the same when they agree on unknown arguments."""
    left_sig = function_signature(left)
    right_sig = function_signature(right)
    signature = left_sig or right_sig
    if signature is None:
        return Verdict.DIFFERENT
    if (
        left_sig is not None
        and right_sig is not None
        and len(left_sig[0].params) != len(right_sig[0].params)
    ):
        return Verdict.DIFFERENT
    node, env = signature
    _, variables, _ = open_params(node.params, env)
    inner_forbidden = forbidden | frozenset(v.name for v in variables)
    return unify(
        apply(left, variables), apply(right, variables), trail, inner_forbidden
    )


def function_signature(value: Value) -> tuple[Pi, Env] | None:
    match value:
        case LamValue(node=node, env=env):
            return node.signature, env
        case PrimValue(primitive=primitive, arguments=before):
            rem = remaining_primitive_type(primitive, before)
            if rem is not None:
                return rem.node, rem.env
            return None
        case _:
            return None


def is_function(value: Value) -> bool:
    match value:
        case LamValue() | NVar() | NApp() | NField():
            return True
        case PrimValue(primitive=primitive, arguments=arguments):
            return len(arguments) < primitive_arity(primitive)
        case _:
            return False


def same_literal(left: Literal_, right: Literal_) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        return struct.pack("<d", left) == struct.pack("<d", right)
    return type(left) is type(right) and left == right


def literal_key(literal: Literal_) -> object:
    return struct.pack("<d", literal) if isinstance(literal, float) else literal


def static_only(type_: Value, active: list[tuple[Data, Env]]) -> bool:
    type_ = force(type_)
    match type_:
        case PrimValue(primitive=primitive, arguments=arguments):
            if primitive is TYPE.primitive:
                return True
            if primitive is TYPE_PRIMITIVES["Phantom"] or primitive is IO.primitive:
                return False
            if primitive is TYPE_PRIMITIVES["And"]:
                return any(static_only(a, active) for a in arguments)
            return any(static_only(a, active) for a in arguments[:1])
        case PiValue(node=node, env=env):
            if any(p.is_square or p.name.is_static for p in node.params):
                return True
            inner, _, types = open_params(node.params, env)
            return any(static_only(t, active) for t in types) or static_only(
                evaluate(node.result, inner), active
            )
        case DataValue(node=node, env=env):
            if len(active) >= 32 or any(
                n is node and unify_captures(node, e, env, None) is Verdict.EQUAL
                for n, e in active
            ):
                return False
            active.append((node, env))
            try:
                return any(
                    decl.name.is_static or static_only(field_type, active)
                    for case in range(len(node.cases))
                    for decl, field_type, _ in field_types(DataValue(node, env), case)
                )
            except Incomplete:
                # A type that holds one still being defined, as two that
                # hold each other do.
                return False
            finally:
                active.pop()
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
            describe(found) if (found := lookup_opt(env, p.name)) is not None else "_"
            for p in maker.signature.params
        )
        packs.append(f"({arguments})")
        maker = maker.maker
    return "".join(reversed(packs))


def describe_function_type(node: Pi, env: Env) -> str:
    inner, variables, types = open_params(node.params, env)
    square: list[str] = []
    round_: list[str] = []
    curly: list[str] = []
    for param, variable, type_ in zip(node.params, variables, types, strict=True):
        if param.is_impl:
            if not is_unit(type_):
                curly.append(describe(type_))
        elif param.is_square:
            square.append(f"{variable.name.text}: {describe(type_)}")
        else:
            round_.append(f"{variable.name.text}: {describe(type_)}")
    packs = (
        (f"[{', '.join(square)}] " if square else "")
        + (f"({', '.join(round_)}) " if node.has_round_pack else "")
        + (f"{{{', '.join(curly)}}} " if curly else "")
    )
    return f"Pi {packs}{describe(evaluate(node.result, inner))}"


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
    if isinstance(type_, PrimValue) and type_.primitive is TYPE_PRIMITIVES["Phantom"]:
        return "phantom"
    return f"[{', '.join(describe(f) for f in fields)}]"


def describe_application(function: Value, arguments: tuple[Value, ...]) -> str:
    written = [describe(a) for a in arguments]
    match function:
        case PrimValue(primitive=BinaryOperation(operator=operator)):
            return f"{written[0]} {operator} {written[1]}"
        case PrimValue(primitive=UnaryOperation(operator=operator)):
            return f"{operator}{written[0]}"
        case _:
            return f"{describe(function)}({', '.join(written)})"


#
# Builtin types and operators
#


def builtin_type(name: str) -> PrimValue:
    return PrimValue(TYPE_PRIMITIVES[name], ())


def array_type(element: Value, length: Value) -> PrimValue:
    return PrimValue(TYPE_PRIMITIVES["Arr"], (element, length))


def and_type(left: Value, right: Value) -> Value:
    """Combine two context types with rightward precedence, erasing `unit` (`Pure`)."""
    return apply_primitive(TYPE_PRIMITIVES["And"], (left, right))


def is_unit(value: Value) -> bool:
    value = force(value)
    return isinstance(value, PrimValue) and value.primitive is UNIT.primitive


def is_io(value: Value) -> bool:
    value = force(value)
    return isinstance(value, PrimValue) and value.primitive is IO.primitive


def is_and(value: Value) -> bool:
    value = force(value)
    return (
        isinstance(value, PrimValue)
        and value.primitive is TYPE_PRIMITIVES["And"]
        and len(value.arguments) == 2
    )


def is_zero_context(value: Value) -> bool:
    """Whether `value` is a zero-sized context type (`Pure`, `IO`, or combinations
    thereof) that needs no run-time storage or calling-convention argument."""
    value = force(value)
    if is_unit(value) or is_io(value):
        return True
    if isinstance(value, PrimValue) and value.primitive is TYPE_PRIMITIVES["And"]:
        return all(is_zero_context(a) for a in value.arguments)
    return False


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


def scalar_name(type_: Value) -> vocab.PrimitiveType | None:
    """The name of `type_` when it is a number type or `bool`."""
    type_ = force(type_)
    if (
        isinstance(type_, PrimValue)
        and isinstance(type_.primitive, TypeFormer)
        and not type_.arguments
    ):
        return SCALARS.get(type_.primitive.name)
    return None


def binary_primitive(
    operator: vocab.BinaryOperator, operand: vocab.PrimitiveType
) -> BinaryOperation:
    return BINARY_OPERATIONS[operator, operand]


def unary_primitive(
    operator: vocab.UnaryOperator, operand: vocab.PrimitiveType
) -> UnaryOperation:
    return UNARY_OPERATIONS[operator, operand]


def convert_primitive(
    source: vocab.PrimitiveType, target: vocab.PrimitiveType
) -> Conversion:
    return CONVERSIONS[source, target]


def primitive_name(primitive: Primitive) -> str:
    match primitive:
        case TypeFormer(name=name) | Supplied(name=name):
            return name
        case BinaryOperation(operator=operator) | UnaryOperation(operator=operator):
            return operator
        case Conversion(target=target):
            return target


def primitive_arity(primitive: Primitive) -> int:
    match primitive:
        case TypeFormer(name=name):
            return TYPE_ARITY[name]
        case BinaryOperation():
            return 2
        case UnaryOperation() | Conversion():
            return 1
        case Supplied(signature=signature):
            return len(signature.node.params)


def primitive_type(primitive: Primitive) -> Value:
    """The type of a builtin: `Type` for a type, a function type otherwise."""
    match primitive:
        case TypeFormer(name=name):
            return TYPE_FORMERS.get(name, TYPE)
        case BinaryOperation(operator=operator, operand=operand):
            result = vocab.binary_result(operator, operand)
            assert result is not None
            scalar = builtin_type(operand)
            return function_type((scalar, scalar), builtin_type(result))
        case UnaryOperation(operand=operand):
            return function_type((builtin_type(operand),), builtin_type(operand))
        case Conversion(source=source, target=target):
            return function_type((builtin_type(source),), builtin_type(target))
        case Supplied(signature=signature):
            return signature


TYPE_ARITY = {
    "Type": 0,
    **dict.fromkeys(vocab.NUMBERS, 0),
    "bool": 0,
    "unit": 0,
    "never": 0,
    "IO": 0,
    "Arr": 2,
    "Arc": 1,
    "Span": 1,
    "Ptr": 1,
    "Cont": 1,
    "Phantom": 2,
    "And": 2,
}

TYPE_PRIMITIVES = {name: TypeFormer(name) for name in TYPE_ARITY}

# The types an operator works on, by name.
SCALARS: dict[str, vocab.PrimitiveType] = {
    **{name: name for name in vocab.NUMBERS},
    "bool": "bool",
}

TYPE = builtin_type("Type")
BOOL = builtin_type("bool")
UNIT = builtin_type("unit")
NEVER = builtin_type("never")
IO = builtin_type("IO")
USIZE = builtin_type("usize")
BYTES: Bytes = "bytes"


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


def phantom_former() -> PiValue:
    a = Name("A", is_static=True)
    return PiValue(
        Pi(
            (
                Param(a, quote(TYPE), is_square=True),
                Param(Name("value", is_static=True), Var(a)),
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
    "Phantom": phantom_former(),
    "And": type_former(("L", TYPE), ("R", TYPE)),
}

BINARY_OPERATIONS = {
    (operator, operand): BinaryOperation(operator, operand)
    for operand in SCALARS.values()
    for operator in vocab.BINARY_OPERATORS
    if vocab.binary_result(operator, operand) is not None
}

UNARY_OPERATIONS = {
    (operator, operand): UnaryOperation(operator, operand)
    for operand in SCALARS.values()
    for operator in vocab.UNARY_OPERATORS
    if vocab.unary_result(operator, operand) is not None
}

CONVERSIONS = {
    (source, target): Conversion(source, target)
    for source in vocab.NUMBERS
    for target in vocab.NUMBERS
}


def apply_primitive(primitive: Primitive, arguments: tuple[Value, ...]) -> Value:
    """A builtin applied. With only its first arguments, as a generic
    intrinsic has once its square pack is inferred, it waits for the rest."""
    forced = tuple(force(a) for a in arguments)
    if len(forced) < primitive_arity(primitive):
        return PrimValue(primitive, forced)
    match primitive, forced:
        case TypeFormer(name="And"), (left, right):
            if is_unit(left):
                return right
            if is_unit(right):
                return left
            return PrimValue(primitive, (left, right))
        case TypeFormer(), _:
            return PrimValue(primitive, forced)
        case BinaryOperation(), (Lit() as left, Lit() as right):
            return fold_binary(primitive, left, right)
        case UnaryOperation(), (Lit() as operand,):
            return fold_unary(primitive, operand)
        case Conversion(source=source, target=target), (Lit(value=value),):
            assert isinstance(value, int | float)
            return Lit(convert_number(value, source, target), target)
        case Supplied(), _:
            folded = fold_intrinsic(primitive, forced)
            if folded is not None:
                return folded
            if not any(is_neutral(a) for a in forced):
                raise StaticTrap(f"{primitive.name} cannot run while compiling")
        case _:
            pass
    return NApp(PrimValue(primitive, ()), forced)


def is_neutral(value: Value) -> bool:
    value = force(value)
    match value:
        case NVar() | NApp() | NField() | NIf() | NMatch() | NSame() | MetaValue():
            return True
        case MakeValue(fields=fields):
            return any(is_neutral(f) for f in fields)
        case PrimValue(arguments=arguments):
            return any(is_neutral(a) for a in arguments)
        case _:
            return False


def fold_intrinsic(primitive: Supplied, arguments: tuple[Value, ...]) -> Value | None:
    """What an intrinsic gives when its arguments are known, for the few
    that can run while compiling."""
    match primitive.name, arguments:
        case "phantom", (a_type, value):
            return MakeValue(
                PrimValue(TYPE_PRIMITIVES["Phantom"], (a_type, value)), 0, ()
            )
        case "arc_new", (_, _):
            return PrimValue(primitive, arguments)
        case "arc_get", (
            _,
            PrimValue(primitive=Supplied(name="arc_new"), arguments=(_, held)),
        ):
            return held
        case "array_len", (_, length, _):
            return length
        case "array_fill", (element, Lit(value=int() as count) as length, value):
            if count > vocab.MAX_ARRAY_LENGTH:
                raise StaticTrap(
                    f"array length {count} exceeds maximum {vocab.MAX_ARRAY_LENGTH}"
                )
            return MakeValue(array_type(element, length), 0, (value,) * count)
        case "array_index", (_, _, MakeValue(fields=items), Lit(value=int() as at)):
            if at >= len(items):
                raise StaticTrap(f"index {at} is past the end of {len(items)} items")
            return items[at]
        case _:
            return None


def fold_binary(primitive: BinaryOperation, left: Lit, right: Lit) -> Lit:
    operator, operand = primitive.operator, primitive.operand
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
    return Lit(
        wrap_integer(integer_arithmetic(operator, a, b, operand), operand), operand
    )


def float_arithmetic(operator: vocab.BinaryOperator, a: float, b: float) -> float:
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


def integer_arithmetic(
    operator: vocab.BinaryOperator, a: int, b: int, operand: vocab.PrimitiveType
) -> int:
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


def fold_unary(primitive: UnaryOperation, operand: Lit) -> Lit:
    value, type_ = operand.value, primitive.operand
    match primitive.operator, value:
        case "!", bool():
            return Lit(not value, "bool")
        case "~", int():
            return Lit(wrap_integer(-value - 1, type_), type_)
        case "-", float():
            return Lit(-value, type_)
        case "-", int():
            return Lit(wrap_integer(-value, type_), type_)
        case _:
            raise InternalError(f"no {primitive.operator} of {describe(operand)}")


def wrap_integer(value: int, type_: vocab.PrimitiveType) -> int:
    bits = vocab.INT_BITS[type_]
    value &= (1 << bits) - 1
    if type_ in vocab.SIGNED and value >= 1 << (bits - 1):
        value -= 1 << bits
    return value


def round_float(value: float, type_: vocab.PrimitiveType) -> float:
    if type_ == "f64":
        return value
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError:
        return math.copysign(math.inf, value)


def convert_number(
    value: int | float, source: vocab.PrimitiveType, target: vocab.PrimitiveType
) -> int | float:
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
