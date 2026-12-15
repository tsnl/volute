"""Static-demand checking, binder tracking, and compile-time predicates for Core."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .core import (
    IO,
    NEVER,
    TYPE_PRIMITIVES,
    App,
    Await,
    Data,
    DataValue,
    Def,
    Env,
    If,
    Incomplete,
    Join,
    Lam,
    Let,
    Lit,
    Make,
    Match,
    MetaTerm,
    Name,
    Param,
    Pi,
    PiValue,
    Prim,
    PrimValue,
    Project,
    Same,
    SameFailed,
    Split,
    StaticTrap,
    Supplied,
    Term,
    Value,
    Var,
    With,
)
from .core_nbe import (
    describe,
    evaluate,
    field_types,
    force,
    is_and,
    is_io,
    is_unit,
    primitive_name,
)
from .excepts import UserError
from .modules import Item
from .source import Loc

__all__ = [
    "ArmBinder",
    "Binder",
    "ContextBinder",
    "LetBinder",
    "ParamBinder",
    "contains_function",
    "context_leaves",
    "demand",
    "has_io",
    "is_continuation",
    "is_never",
    "require_static",
    "run_eval",
]


#
# Public API
#


@dataclass(frozen=True)
class ParamBinder:
    """A parameter. `owner` is the binding whose header it is in, if any."""

    owner: Item | None


@dataclass(frozen=True)
class ContextBinder:
    """A context parameter containing `IO`, whose `IO` leaf cannot be demanded static."""


@dataclass(frozen=True)
class LetBinder:
    value: Term


@dataclass(frozen=True)
class ArmBinder:
    scrutinee: Term


type Binder = ParamBinder | ContextBinder | LetBinder | ArmBinder


def require_static(
    binders: Mapping[Name, Binder],
    term: Term,
    loc: Loc,
    *,
    allow_runtime: frozenset[Name] = frozenset(),
) -> None:
    """Check that `term` can run at compile time and mark every free binder it
    depends on static."""
    step = first_step(term, runs_only_in_the_program)
    if step is not None:
        raise UserError(
            loc,
            "not-comptime",
            f"a type depends on this, so it is worked out while compiling,"
            f" where {step_text(step)} cannot run",
        )
    demand_term(binders, term, allow_runtime, loc)


def demand(binders: Mapping[Name, Binder], name: Name, loc: Loc) -> None:
    """Make `name` static: a type mentions it."""
    if name.is_static:
        return
    match binders.get(name):
        case ContextBinder():
            raise UserError(
                loc,
                "not-comptime",
                "a type depends on this, so it is worked out while compiling,"
                " where an effectful call cannot run",
            )
        case ParamBinder(owner=owner):
            if owner is not None and owner.observed:
                raise UserError(
                    loc,
                    "not-comptime",
                    f"a type mentions {name.text} here, which makes it"
                    f" static; {owner.definition.name} is used in its own"
                    " definition, so its first line must show that: by a"
                    " later parameter's type or the result type",
                )
            name.is_static = True
        case LetBinder(value=value):
            name.is_static = True
            require_static(binders, value, loc)
        case ArmBinder(scrutinee=scrutinee):
            name.is_static = True
            require_static(binders, scrutinee, loc)
        case None:
            pass


def run_eval[T](compute: Callable[[], T], loc: Loc) -> T:
    """Run an NbE action, turning evaluation traps into user errors at `loc`."""
    try:
        return compute()
    except Incomplete as error:
        raise UserError(
            loc,
            "comptime-cycle",
            f"the value of {error.definition.name} is needed here, inside"
            " its own definition",
        ) from None
    except StaticTrap as error:
        raise UserError(loc, "not-comptime", error.message) from None
    except SameFailed as error:
        raise UserError(
            error.node.loc, "type-mismatch", same_failed_message(error)
        ) from None
    except RecursionError:
        raise UserError(
            loc,
            "comptime-cycle",
            "this is worked out while compiling, and it does not end",
        ) from None


def context_leaves(value: Value) -> list[Value]:
    value = force(value)
    if is_unit(value):
        return []
    if is_and(value):
        assert isinstance(value, PrimValue)
        return [
            *context_leaves(value.arguments[0]),
            *context_leaves(value.arguments[1]),
        ]
    return [value]


def has_io(value: Value) -> bool:
    return any(is_io(leaf) for leaf in context_leaves(value))


def is_continuation(type_: Value) -> bool:
    type_ = force(type_)
    return isinstance(type_, PrimValue) and type_.primitive is TYPE_PRIMITIVES["Cont"]


def is_never(type_: Value) -> bool:
    type_ = force(type_)
    return type_ is NEVER or (
        isinstance(type_, PrimValue) and type_.primitive is NEVER.primitive
    )


def contains_function(
    type_: Value, active: list[tuple[Data, Env]] | None = None
) -> bool:
    """Whether `type_` is or holds a function type (so reading a data field
    of that type from a second-class context binding could leak a handler)."""
    type_ = force(type_)
    match type_:
        case PiValue():
            return True
        case PrimValue(arguments=arguments):
            return any(contains_function(a, active) for a in arguments)
        case DataValue(node=node, env=env):
            seen = active if active is not None else []
            if len(seen) >= 16 or any(n is node for n, _ in seen):
                return False
            seen.append((node, env))
            try:
                return any(
                    contains_function(field_type, seen)
                    for case in range(len(node.cases))
                    for _, field_type, _ in field_types(type_, case)
                )
            except Incomplete:
                return False
            finally:
                seen.pop()
        case _:
            return False


#
# Static-demand traversal
#


def demand_term(
    binders: Mapping[Name, Binder], term: Term, bound: frozenset[Name], loc: Loc
) -> None:
    """Demand every free name in `term` static, rejecting only the `IO`
    leaf of a mixed `{..., IO}` context rather than its pure peers."""
    match term:
        case Var(name=name):
            if name not in bound:
                demand(binders, name, loc)
        case Def() | Lit() | Prim():
            pass
        case Split(left_type=lt, right_type=rt, receiver=receiver, side=side):
            demand_term(binders, lt, bound, loc)
            demand_term(binders, rt, bound, loc)
            root = split_root_var(receiver)
            if root is not None and root in bound:
                return
            side_type = lt if side == 0 else rt
            if term_has_io(side_type):
                raise UserError(
                    loc,
                    "not-comptime",
                    "a type depends on this, so it is worked out while compiling,"
                    " where an effectful call cannot run",
                )
            if root is None or not isinstance(binders.get(root), ContextBinder):
                demand_term(binders, receiver, bound, loc)
        case Join(left_type=lt, right_type=rt, left=left, right=right):
            for part in (lt, rt, left, right):
                demand_term(binders, part, bound, loc)
        case Lam(signature=signature, body=body, self_name=self_name):
            if self_name is not None:
                bound = bound | {self_name}
            inner = demand_params(binders, signature.params, bound, loc)
            demand_term(binders, signature.result, inner, loc)
            demand_term(binders, body, inner, loc)
        case Pi(params=params, result=result):
            inner = demand_params(binders, params, bound, loc)
            demand_term(binders, result, inner, loc)
        case (
            App(function=function, arguments=arguments)
            | Await(function=function, arguments=arguments)
        ):
            demand_term(binders, function, bound, loc)
            for arg in arguments:
                demand_term(binders, arg, bound, loc)
        case Data(cases=cases):
            for case in cases:
                inner = bound
                for decl in case.fields:
                    demand_term(binders, decl.type, inner, loc)
                    inner = inner | {decl.name}
        case Make(type=type_, fields=fields):
            demand_term(binders, type_, bound, loc)
            for item in fields:
                demand_term(binders, item, bound, loc)
        case Project(receiver=receiver):
            demand_term(binders, receiver, bound, loc)
        case Match(scrutinee=scrutinee, arms=arms):
            demand_term(binders, scrutinee, bound, loc)
            for arm in arms:
                demand_term(binders, arm.body, bound | frozenset(arm.names), loc)
        case If(condition=condition, consequence=consequence, alternative=alternative):
            for part in (condition, consequence, alternative):
                demand_term(binders, part, bound, loc)
        case Let(name=name, value=value, body=body):
            demand_term(binders, value, bound, loc)
            demand_term(binders, body, bound | {name}, loc)
        case Same(left=left, right=right, body=body):
            for part in (left, right, body):
                demand_term(binders, part, bound, loc)
        case With(bindings=bindings, body=body):
            for _, value in bindings:
                demand_term(binders, value, bound, loc)
            demand_term(binders, body, bound | frozenset(n for n, _ in bindings), loc)
        case MetaTerm(meta=meta):
            if meta.term is not None:
                demand_term(binders, meta.term, bound, loc)


def demand_params(
    binders: Mapping[Name, Binder],
    params: tuple[Param, ...],
    bound: frozenset[Name],
    loc: Loc,
) -> frozenset[Name]:
    for param in params:
        demand_term(binders, param.type, bound, loc)
        bound = bound | {param.name}
    return bound


def term_has_io(term: Term) -> bool:
    match term:
        case Prim(primitive=prim):
            return prim is IO.primitive
        case App(function=Prim(primitive=prim), arguments=(left, right)) if (
            prim is TYPE_PRIMITIVES["And"]
        ):
            return term_has_io(left) or term_has_io(right)
        case MetaTerm(meta=meta) if meta.term is not None:
            return term_has_io(meta.term)
        case _:
            return False


def split_root_var(term: Term) -> Name | None:
    while isinstance(term, Split):
        term = term.receiver
    return term.name if isinstance(term, Var) else None


#
# Runtime step inspection
#


# A call or an `await`: what a term does when it is run.
type Step = App | Await


def first_step(term: Term, is_wanted: Callable[[Step], bool]) -> Step | None:
    """The first step that running `term` takes and `is_wanted` holds for.
    A function's body runs only when it is called."""
    match term:
        case App() | Await() if is_wanted(term):
            return term
        case (
            App(function=function, arguments=arguments)
            | Await(function=function, arguments=arguments)
        ):
            parts: tuple[Term, ...] = (function, *arguments)
        case Make(type=type_, fields=fields):
            parts = (type_, *fields)
        case Project(receiver=receiver) | Split(receiver=receiver):
            parts = (receiver,)
        case Join(left=left, right=right):
            parts = (left, right)
        case Match(scrutinee=scrutinee, arms=arms):
            parts = (scrutinee, *(arm.body for arm in arms))
        case If(condition=condition, consequence=consequence, alternative=alternative):
            parts = (condition, consequence, alternative)
        case Let(value=value, body=body):
            parts = (value, body)
        case Same(body=body):
            parts = (body,)
        case With(bindings=bindings, body=body):
            parts = (*(value for _, value in bindings), body)
        case MetaTerm(meta=meta) if meta.term is not None:
            parts = (meta.term,)
        case _:
            parts = ()
    return next(
        (found for p in parts if (found := first_step(p, is_wanted)) is not None),
        None,
    )


def runs_only_in_the_program(step: Step) -> bool:
    """Whether `step` cannot be taken while compiling: it suspends a task or
    calls what the host supplies."""
    return isinstance(step, Await) or is_extern(step.function)


def is_extern(function: Term) -> bool:
    """Whether `function` is an extern, or is bound to one."""
    if isinstance(function, Def):
        function = function.definition.term or function
    match function:
        case Prim(primitive=Supplied(is_intrinsic=False)):
            return True
        case _:
            return False


def step_text(step: Step) -> str:
    """`step` as an error names it: by the function it calls, where that
    has a name."""
    match step:
        case Await():
            return "`await`"
        case App(function=Def(definition=definition)):
            return definition.name
        case App(function=Var(name=name)):
            return name.text
        case App(function=Prim(primitive=primitive)):
            return primitive_name(primitive)
        case _:
            return "this call"


def same_failed_message(error: SameFailed) -> str:
    left = describe(evaluate(error.node.left, error.env))
    right = describe(evaluate(error.node.right, error.env))
    return f"expected {right}, found {left}, for the values this is used with"
