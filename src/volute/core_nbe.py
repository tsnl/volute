"""Normalization-by-evaluation (NbE) interpreter, unifier, and constant folder for Core.

`evaluate` runs a Core `Term` into a semantic `Value`, `quote` reads a `Value`
back into a `Term`, and `unify` compares two `Value`s while solving `Meta` holes.
"""

import math
import struct
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass

from . import vocab
from .core import (
    BYTES,
    INTRINSIC_BINARY,
    INTRINSIC_UNARY,
    IO,
    SCALARS,
    TYPE,
    TYPE_ARITY,
    TYPE_PRIMITIVES,
    UNIT,
    USIZE,
    App,
    Await,
    Conversion,
    Data,
    DataValue,
    Def,
    Definition,
    Env,
    FieldDecl,
    If,
    Incomplete,
    Join,
    Lam,
    LamValue,
    Let,
    Lit,
    Literal_,
    Make,
    MakeValue,
    Match,
    Meta,
    MetaTerm,
    MetaValue,
    Name,
    NApp,
    Neutral,
    NField,
    NIf,
    NMatch,
    NSame,
    NVar,
    Param,
    Pi,
    PiValue,
    Prim,
    Primitive,
    PrimValue,
    Project,
    Same,
    SameFailed,
    Split,
    StaticTrap,
    Supplied,
    Term,
    Thunk,
    TypeFormer,
    Value,
    Var,
    Verdict,
    With,
    array_type,
    builtin_type,
)
from .excepts import InternalError

__all__ = [
    "TYPE_QUESTIONS",
    "and_type",
    "apply",
    "apply_primitive",
    "bind",
    "bind_self",
    "convert_primitive",
    "definition_value",
    "describe",
    "evaluate",
    "field_types",
    "force",
    "free_names",
    "is_and",
    "is_io",
    "is_pending",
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
    "unify",
]


#
# Public API
#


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
        case (
            LamValue(node=node, env=env)
            | PiValue(node=node, env=env)
            | DataValue(node=node, env=env)
        ):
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
        case (NIf(condition=subject), NIf(condition=other)) | (
            NMatch(scrutinee=subject),
            NMatch(scrutinee=other),
        ) if left.node is right.node:
            if (
                unify(subject, other, trail, forbidden) is Verdict.EQUAL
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
        case (
            NField(receiver=subject)
            | NIf(condition=subject)
            | NMatch(scrutinee=subject)
            | NSame(body=subject)
        ):
            return is_pending(subject)
        case MetaValue():
            return True
        case _:
            return False


def is_static_only(type_: Value) -> bool:
    """Whether values of `type_` exist only while compiling: a type, a
    function that needs an argument known then, or something that holds one."""
    return static_only(type_, set(), 0)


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
        case LamValue(node=node, env=env) | DataValue(node=node, env=env):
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
        case DataValue(node=node, env=env) | LamValue(node=node, env=env):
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
        try:
            thunk.value = compute()
        except BaseException:
            # A value that failed is worked out again where it is next asked
            # for, so that it fails as it did, not as one that depends on
            # itself.
            thunk.compute = compute
            raise
    return thunk.value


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
    if isinstance(value, MetaValue):
        return value.meta is meta
    return any(occurs_in(meta, part) for part in parts(value))


def escapes_scope(value: Value, forbidden: frozenset[Name]) -> bool:
    """Whether `value` mentions a binder unknown that does not exist outside."""
    if not forbidden:
        return False
    value = force(value)
    if isinstance(value, NVar):
        return value.name in forbidden
    return any(escapes_scope(part, forbidden) for part in parts(value))


def parts(value: Value) -> Iterator[Value]:
    """The values that `value` holds, and those that it closes over."""
    match value:
        case PrimValue(arguments=arguments):
            yield from arguments
        case MakeValue(type=type_, fields=fields):
            yield type_
            yield from fields
        case (
            DataValue(node=node, env=env)
            | LamValue(node=node, env=env)
            | PiValue(node=node, env=env)
        ):
            yield from captured(node, env)
        case NApp(function=function, arguments=arguments):
            yield function
            yield from arguments
        case NField(receiver=receiver):
            yield receiver
        case (
            NIf(condition=subject, node=node, env=env)
            | NMatch(scrutinee=subject, node=node, env=env)
        ):
            yield subject
            yield from captured(node, env)
        case NSame(body=body):
            yield body
        case Lit() | NVar() | MetaValue():
            pass


def captured(node: Term, env: Env) -> Iterator[Value]:
    """What `env` holds for each name that `node` mentions."""
    for name in free_names(node):
        found = lookup_opt(env, name)
        if found is not None:
            yield found


def value_fits_type(value: Value, expected: Value) -> bool:
    """Conservative type compatibility check when solving a typed meta."""
    value, expected = force(value), force(expected)
    if isinstance(value, Neutral) or isinstance(expected, Neutral):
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


def static_only(type_: Value, seen: set[tuple[object, ...]], depth: int) -> bool:
    type_ = force(type_)
    match type_:
        case PrimValue(primitive=primitive, arguments=arguments):
            if primitive is TYPE.primitive:
                return True
            if primitive is TYPE_PRIMITIVES["Phantom"] or primitive is IO.primitive:
                return False
            if primitive is TYPE_PRIMITIVES["And"]:
                return any(static_only(a, seen, depth) for a in arguments)
            return any(static_only(a, seen, depth) for a in arguments[:1])
        case PiValue(node=node, env=env):
            if any(p.is_square or p.name.is_static for p in node.params):
                return True
            inner, _, types = open_params(node.params, env)
            return any(static_only(t, seen, depth) for t in types) or static_only(
                evaluate(node.result, inner), seen, depth
            )
        case DataValue(node=node, env=env):
            # The values themselves, not their ids: a value freed during the
            # walk gives its id to the next one made.
            key = (node, *map(force, captured(node, env)))
            if depth >= 32 or key in seen:
                return False
            seen.add(key)
            try:
                return any(
                    decl.name.is_static or static_only(field_type, seen, depth + 1)
                    for case in range(len(node.cases))
                    for decl, field_type, _ in field_types(DataValue(node, env), case)
                )
            except Incomplete:
                # A type that holds one still being defined, as two that
                # hold each other do.
                return False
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
            round_.append(
                describe(type_)
                if variable.name.text == "_"
                else f"{variable.name.text}: {describe(type_)}"
            )
    packs = (
        (f"[{', '.join(square)}] " if square else "")
        + (f"({', '.join(round_)}) " if node.has_round_pack else "")
        + (f"{{{', '.join(curly)}}} " if curly else "")
    )
    return f"Fn {packs}{describe(evaluate(node.result, inner))}"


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
        case PrimValue(primitive=Supplied(name=name, is_intrinsic=True)) if (
            operator := INTRINSIC_BINARY.get(name)
        ) is not None and len(written) >= 2:
            return f"{written[-2]} {operator} {written[-1]}"
        case PrimValue(primitive=Supplied(name=name, is_intrinsic=True)) if (
            operator := INTRINSIC_UNARY.get(name)
        ) is not None and len(written) >= 1:
            return f"{operator}{written[-1]}"
        case _:
            return f"{describe(function)}({', '.join(written)})"


#
# Builtin types and operators
#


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


def convert_primitive(
    source: vocab.PrimitiveType, target: vocab.PrimitiveType
) -> Conversion:
    return CONVERSIONS[source, target]


def primitive_name(primitive: Primitive) -> str:
    match primitive:
        case TypeFormer(name=name) | Supplied(name=name):
            return name
        case Conversion(target=target):
            return target


def primitive_arity(primitive: Primitive) -> int:
    match primitive:
        case TypeFormer(name=name):
            return TYPE_ARITY[name]
        case Conversion():
            return 1
        case Supplied(signature=signature):
            return len(signature.node.params)


def primitive_type(primitive: Primitive) -> Value:
    """The type of a builtin: `Type` for a type, a function type otherwise."""
    match primitive:
        case TypeFormer(name=name):
            return TYPE_FORMERS.get(name, TYPE)
        case Conversion(source=source, target=target):
            return function_type((builtin_type(source),), builtin_type(target))
        case Supplied(signature=signature):
            return signature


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
        case Conversion(source=source, target=target), (Lit(value=value),):
            assert isinstance(value, int | float)
            return Lit(convert_number(value, source, target), target)
        case Supplied(is_intrinsic=True), _:
            folded = fold_intrinsic(primitive, forced)
            if folded is not None:
                return folded
            if not any(is_neutral(a) for a in forced):
                raise StaticTrap(f"{primitive.name} cannot run while compiling")
        case Supplied(), _:
            if not any(is_neutral(a) for a in forced):
                raise StaticTrap(f"{primitive.name} cannot run while compiling")
        case _:
            pass
    return NApp(PrimValue(primitive, ()), forced)


def is_neutral(value: Value) -> bool:
    value = force(value)
    match value:
        case _ if isinstance(value, Neutral):
            return True
        case MakeValue(fields=fields):
            return any(is_neutral(f) for f in fields)
        case PrimValue(arguments=arguments):
            return any(is_neutral(a) for a in arguments)
        case _:
            return False


# The intrinsics that ask what a type is made of: only the compiler answers.
TYPE_QUESTIONS = frozenset(
    {
        "type_kind",
        "type_name",
        "type_count",
        "type_part",
        "type_part_name",
        "type_index_of",
    }
)


def fold_intrinsic(primitive: Supplied, arguments: tuple[Value, ...]) -> Value | None:
    """What an intrinsic gives when its arguments are known, for the few
    that can run while compiling."""
    name = primitive.name
    if (binary_op := INTRINSIC_BINARY.get(name)) is not None:
        match arguments:
            case (*_, Lit() as left, Lit() as right) if (
                left.type == right.type
                and (scalar := SCALARS.get(left.type)) is not None
                and vocab.binary_result(binary_op, scalar) is not None
            ):
                return fold_binary(binary_op, scalar, left, right)
            case _:
                return None
    if (unary_op := INTRINSIC_UNARY.get(name)) is not None:
        match arguments:
            case (*_, Lit() as operand) if (
                scalar := SCALARS.get(operand.type)
            ) is not None and vocab.unary_result(unary_op, scalar) is not None:
                return fold_unary(unary_op, scalar, operand)
            case _:
                return None
    match name, arguments:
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
        case "type_kind", (type_,) if (made := made_of(type_)) is not None:
            return Lit(made.kind, "usize")
        case "type_name", (type_,) if (made := made_of(type_)) is not None:
            return Lit(made.name.encode(), BYTES)
        case "type_count", (type_,) if (made := made_of(type_)) is not None:
            return Lit(made.count, "usize")
        case "type_part" | "type_part_name", (
            type_,
            Lit(value=int() as at),
        ) if (made := made_of(type_)) is not None:
            if at >= len(made.parts):
                raise StaticTrap(f"{describe(type_)} has no part {at}", "missing-field")
            name, part = made.parts[at]
            return part if primitive.name == "type_part" else Lit(name.encode(), BYTES)
        case "type_index_of", (
            type_,
            MakeValue(fields=(Lit(value=bytes() as wanted),)),
        ) if (made := made_of(type_)) is not None:
            fields = made.parts if made.kind == A_STRUCT else ()
            names = [name.encode() for name, _ in fields]
            if wanted not in names:
                raise StaticTrap(
                    f"{describe(type_)} has no field {wanted.decode('utf-8', 'replace')}",
                    "missing-field",
                )
            return Lit(names.index(wanted), "usize")
        case _:
            return None


@dataclass(frozen=True, slots=True)
class MadeOf:
    """What a type is made of, as `std.reflect` tells a program: the kind of
    type it is, the name of a number or a struct, the length of an array, and
    each part's name and type. An array has one part, which every element is."""

    kind: int
    name: str = ""
    parts: tuple[tuple[str, Value], ...] = ()
    length: int = 0

    @property
    def count(self) -> int:
        return self.length if self.kind == AN_ARRAY else len(self.parts)


# The kinds of type that `std.reflect` tells apart.
A_NUMBER, AN_ARRAY, A_STRUCT, ANOTHER = range(4)


def made_of(type_: Value) -> MadeOf | None:
    """What a type is made of, or nothing while it is not yet known."""
    match force(type_):
        case PrimValue(primitive=TypeFormer(name=name), arguments=()) if (
            name in SCALARS
        ):
            return MadeOf(A_NUMBER, name)
        case PrimValue(primitive=TypeFormer(name="Arr"), arguments=(element, length)):
            match force(length):
                case Lit(value=int() as count):
                    return MadeOf(AN_ARRAY, parts=(("", element),), length=count)
                case _:
                    return None
        case DataValue(node=Data(kind="struct", name=name)) as data:
            parts = tuple((decl.text, part) for decl, part, _ in field_types(data, 0))
            return MadeOf(A_STRUCT, name, parts)
        case forced if is_neutral(forced):
            return None
        case _:
            return MadeOf(ANOTHER)


def fold_binary(
    operator: vocab.BinaryOperator,
    operand: vocab.PrimitiveType,
    left: Lit,
    right: Lit,
) -> Lit:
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


def fold_unary(
    operator: vocab.UnaryOperator, type_: vocab.PrimitiveType, operand: Lit
) -> Lit:
    value = operand.value
    match operator, value:
        case "!", bool():
            return Lit(not value, "bool")
        case "~", int():
            return Lit(wrap_integer(-value - 1, type_), type_)
        case "-", float():
            return Lit(-value, type_)
        case "-", int():
            return Lit(wrap_integer(-value, type_), type_)
        case _:
            raise InternalError(f"no {operator} of {describe(operand)}")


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
