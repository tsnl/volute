"""Specialize Core into closed, first-order Mono (`core.Program -> mono.Program`).

A copy is a function specialized to its static arguments: the types and the
values that types mention. Copies are made on demand, starting from the entry,
and a copy is entered in the table before its body is written, so recursion
becomes a call to itself.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Literal

from . import core, core_nbe, vocab
from .core import Verdict
from .excepts import InternalError, UserError
from .mono import (
    BOOL,
    BYTES,
    INT32,
    NEVER,
    UNIT,
    USIZE,
    Array,
    ArrayType,
    Await,
    Binary,
    Build,
    BuiltinType,
    Call,
    CaseDecl,
    Const,
    Convert,
    DataDecl,
    DataType,
    Expr,
    Extern,
    Field,
    FieldDecl,
    Function,
    If,
    Intrinsic,
    Local,
    PrimitiveType,
    Program,
    Seq,
    Tag,
    Type,
    Unary,
    Var,
    closure_apply,
    describe,
)
from .source import Loc

__all__ = ["specialize"]


#
# Public API
#


def specialize(program: core.Program) -> Program:
    """Every copy that the entry reaches, each with its body written out."""
    specializer = Specializer(program.entry.loc)
    entry = core_nbe.force(core_nbe.definition_value(program.entry))
    assert isinstance(entry, core.LamValue)
    Body(specializer, program.entry.loc).located(
        lambda: specializer.copy(entry, (), (), export="main"), program.entry.loc
    )
    while specializer.unwritten:
        specializer.unwritten.pop()()
    for closure in specializer.closures.values():
        closure.apply.body = closure.dispatch()
    return Program(
        functions=tuple(specializer.functions),
        externs=tuple(specializer.externs.values()),
        config=program.config,
    )


@dataclass(frozen=True)
class Program:
    functions: tuple[Function, ...]
    externs: tuple[Extern, ...]
    config: vocab.BuildConfig


def cases_of(type_: DataType) -> tuple[CaseDecl, ...]:
    return tuple(type_.decl.cases)


def case_fields_of(type_: DataType, tag: int) -> tuple[FieldDecl, ...]:
    return type_.decl.cases[tag].fields


def describe(type_: Type) -> str:
    match type_:
        case PrimitiveType(name=name):
            return name
        case DataType(decl=decl):
            return decl.name
        case ArrayType(element=element, length=length):
            return f"Arr({describe(element)}, {length})"
        case BuiltinType(name=name, target=target):
            return f"{name}({describe(target)})"


#
# Types
#


@dataclass(frozen=True)
class PrimitiveType:
    name: vocab.PrimitiveType


@dataclass(frozen=True)
class FieldDecl:
    name: str
    type: Type


@dataclass(frozen=True)
class CaseDecl:
    name: str
    tag: int
    fields: tuple[FieldDecl, ...]


@dataclass(eq=False)
class DataDecl:
    """A struct (one case), an enum, a handle the host owns (no case), or
    the functions of one type that are passed as values (a case for each).
    The cases are written after the type is first named, since a type may
    hold itself through an `Arc`."""

    name: str
    kind: Literal["struct", "enum", "extern", "closure"]
    loc: Loc
    cases: list[CaseDecl] = field(default_factory=list)
    # For a closure: the function that calls a value of this type.
    apply: Function | None = None


@dataclass(frozen=True)
class DataType:
    decl: DataDecl


@dataclass(frozen=True)
class ArrayType:
    element: Type
    length: int


type BuiltinName = Literal["Arc", "Span", "Ptr", "Cont"]


@dataclass(frozen=True)
class BuiltinType:
    """`Arc(T)`, `Span(T)`, `Ptr(T)` or `Cont(T)`: a type the compiler lays out."""

    name: BuiltinName
    target: Type


type Type = PrimitiveType | DataType | ArrayType | BuiltinType

BOOL = PrimitiveType("bool")
INT32 = PrimitiveType("i32")
USIZE = PrimitiveType("usize")
UNIT = PrimitiveType("unit")
NEVER = PrimitiveType("never")
BYTES = BuiltinType("Span", PrimitiveType("u8"))


#
# Expressions
#


@dataclass(frozen=True)
class Const:
    value: bool | int | float | bytes | None
    type: PrimitiveType | BuiltinType


@dataclass(frozen=True)
class Local:
    id: int
    name: str
    type: Type


@dataclass(frozen=True)
class Var:
    local: Local
    init: Expr
    rest: Expr
    type: Type


@dataclass(frozen=True)
class Seq:
    first: Expr
    rest: Expr
    type: Type


@dataclass(frozen=True)
class If:
    condition: Expr
    then: Expr
    otherwise: Expr
    type: Type


@dataclass(frozen=True)
class Field:
    """Read field `index` of case `tag` (`tag=0` for structs) on `receiver`."""

    receiver: Expr
    tag: int
    index: int
    type: Type


@dataclass(frozen=True)
class Tag:
    """Read the discriminant tag of a multi-case data value."""

    subject: Expr
    type: Type = field(default=INT32, init=False)


@dataclass(frozen=True)
class Array:
    elements: tuple[Expr, ...]
    type: ArrayType


@dataclass(frozen=True)
class Build:
    """Construct a data value (`tag=0` for structs), its fields in order."""

    tag: int
    fields: tuple[tuple[int, Expr], ...]
    type: DataType


@dataclass(frozen=True)
class Convert:
    value: Expr
    type: PrimitiveType


@dataclass(frozen=True)
class Unary:
    operator: vocab.UnaryOperator
    operand: Expr
    type: Type


@dataclass(frozen=True)
class Binary:
    operator: vocab.BinaryOperator
    left: Expr
    right: Expr
    type: Type


@dataclass(frozen=True)
class Intrinsic:
    """An operation the compiler supplies, by the name the prelude binds.
    One that asks how a type is laid out says which type in `of`."""

    name: str
    arguments: tuple[Expr, ...]
    type: Type
    of: Type | None = None


@dataclass(frozen=True)
class Call:
    """A call of a copy or of an extern, by its name."""

    callee: str
    arguments: tuple[Expr, ...]
    type: Type


@dataclass(frozen=True)
class Await:
    """Suspend the running task and call `callee` with `arguments` and then
    the task's continuation, which is resumed with a value of `type`."""

    callee: str
    arguments: tuple[Expr, ...]
    type: Type


type Expr = (
    Const
    | Local
    | Var
    | Seq
    | If
    | Field
    | Tag
    | Array
    | Build
    | Convert
    | Unary
    | Binary
    | Intrinsic
    | Call
    | Await
)

EXPRS = (
    Const,
    Local,
    Var,
    Seq,
    If,
    Field,
    Tag,
    Array,
    Build,
    Convert,
    Unary,
    Binary,
    Intrinsic,
    Call,
    Await,
)


@dataclass(eq=False)
class Function:
    """A copy. Its parameters are locals 0 to n - 1."""

    name: str
    params: tuple[Local, ...]
    result: Type
    loc: Loc
    body: Expr | None = None
    export: str | None = None


@dataclass(frozen=True)
class Extern:
    name: str
    link_name: str
    loc: Loc
    params: tuple[Type, ...]
    result: Type


#
# Copies
#


# What a term is once a copy runs it: a value known while compiling, or an
# expression that the program runs.
type Residual = core.Value | Expr

# A run-time name that a function value captured, and its type.
type Captured = tuple[core.Name, Type]

# Per-leaf static/runtime/erased split of a function's `{...}` context parameter.
type ContextShape = (
    Literal["erased", "static", "runtime"] | tuple[ContextShape, ContextShape]
)


@dataclass(eq=False)
class Closure:
    """The functions of one type that are passed as values."""

    type: BuiltinType
    decl: DataDecl
    apply: Function
    # For each case: the copy it calls, with the case's fields and then the
    # arguments.
    targets: list[Function] = field(default_factory=list)

    def case_of(self, target: Function, captured: tuple[Captured, ...]) -> int:
        if target not in self.targets:
            fields = tuple(FieldDecl(name.text, type_) for name, type_ in captured)
            self.decl.cases.append(CaseDecl(target.name, len(self.targets), fields))
            self.targets.append(target)
        return self.targets.index(target)

    def dispatch(self) -> Expr:
        """The body of `apply`: a call of the copy that the value's case names."""
        closure, *arguments = self.apply.params
        enum = DataType(self.decl)
        payload = Local(len(self.apply.params), "$payload", enum)
        result = self.apply.result
        chain: Expr = Intrinsic("trap", (), NEVER)
        for tag in reversed(range(len(self.targets))):
            captured = tuple(
                Field(payload, tag, index, decl.type)
                for index, decl in enumerate(self.decl.cases[tag].fields)
            )
            call = Call(self.targets[tag].name, (*captured, *arguments), result)
            if tag == len(self.targets) - 1:
                chain = call
            else:
                test = Binary("==", Tag(payload), Const(tag, INT32), BOOL)
                chain = If(test, call, chain, result)
        return Var(payload, Intrinsic("arc_get", (closure,), enum), chain, result)


@dataclass
class Specializer:
    # Where an error is reported when nothing nearer is known.
    origin: Loc
    copies: dict[object, Function] = field(default_factory=dict)
    functions: list[Function] = field(default_factory=list)
    unwritten: list[Callable[[], None]] = field(default_factory=list)
    data: dict[object, DataType] = field(default_factory=dict)
    closures: dict[tuple[tuple[Type, ...], Type], Closure] = field(default_factory=dict)
    externs: dict[object, Extern] = field(default_factory=dict)
    wrappers: dict[object, core.LamValue] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)

    def copy(
        self,
        function: core.LamValue,
        static: tuple[core.Value, ...],
        captured: tuple[Captured, ...],
        export: str | None = None,
        depths: dict[core.Lam, int] | None = None,
        ctx_shape: ContextShape | None = None,
    ) -> Function:
        """The copy of `function` for these static arguments. `captured`
        are the run-time names its body mentions, which the copy takes as
        its first parameters."""
        node = function.node
        names = {name for name, _ in captured}
        key = (
            node,
            captured,
            ctx_shape,
            *(
                capture_key(core_nbe.lookup(function.env, name), names)
                for name in core_nbe.free_names(node)
                if name not in names
            ),
            *(core_nbe.key_of(value) for value in static),
        )
        found = self.copies.get(key)
        if found is not None:
            return found
        next_depths = dict(depths) if depths is not None else {}
        next_depths[node] = next_depths.get(node, 0) + 1
        if next_depths[node] > SPECIALIZATION_LIMIT:
            raise UserError(
                node.loc or self.origin,
                "specialization-limit",
                f"more than {SPECIALIZATION_LIMIT} nested copies of {node.name}; does it"
                " call itself with a type or a static value that keeps growing?",
            )
        body = Body(self, node.loc or self.origin, depths=next_depths)
        env = function.env
        params: list[Local] = []
        for name, type_ in captured:
            params.append(body.bind(name, type_))
            env = core_nbe.bind(env, name, runtime(name))
        env = core_nbe.bind_self(node, env, core.LamValue(node, env))
        remaining = iter(static)
        named_static: list[core.Value] = []
        for param in node.signature.params:
            param_type = core_nbe.evaluate(param.type, env)
            if param.is_impl:
                shape = (
                    ctx_shape
                    if ctx_shape is not None
                    else default_context_shape(param_type)
                )
                value = self.bind_context_shape(
                    param.name,
                    param_type,
                    shape,
                    remaining,
                    named_static,
                    params,
                    body,
                )
                env = core_nbe.bind(env, param.name, value)
            elif is_static_param(param, param_type):
                value = next(remaining)
                named_static.append(value)
                env = core_nbe.bind(env, param.name, value)
            else:
                params.append(body.bind(param.name, self.type_of(param_type)))
                env = core_nbe.bind(env, param.name, runtime(param.name))
        result = self.type_of(core_nbe.evaluate(node.signature.result, env))
        described = ", ".join(core_nbe.describe(value) for value in named_static)
        if len(described) > 80:
            described = described[:77] + "..."
        name = self.unique(
            export or node.name + (f"({described})" if named_static else "")
        )
        made = Function(name, tuple(params), result, body.loc, export=export)
        self.copies[key] = made
        self.functions.append(made)

        def write() -> None:
            made.body = body.located(lambda: body.expr(node.body, env), body.loc)

        self.unwritten.append(write)
        return made

    def bind_context_shape(
        self,
        name: core.Name,
        type_: core.Value,
        shape: ContextShape,
        remaining: Iterator[core.Value],
        named_static: list[core.Value],
        params: list[Local],
        body: Body,
    ) -> core.Value:
        type_ = core_nbe.force(type_)
        match shape:
            case "erased":
                return core.Lit(None, "unit")
            case "static":
                value = next(remaining)
                named_static.append(value)
                return value
            case "runtime":
                params.append(body.bind(name, self.type_of(type_)))
                return runtime(name)
            case (left_shape, right_shape):
                assert isinstance(type_, core.PrimValue) and len(type_.arguments) == 2
                left_val = self.bind_context_shape(
                    core.Name(f"{name.text}_l"),
                    type_.arguments[0],
                    left_shape,
                    remaining,
                    named_static,
                    params,
                    body,
                )
                right_val = self.bind_context_shape(
                    core.Name(f"{name.text}_r"),
                    type_.arguments[1],
                    right_shape,
                    remaining,
                    named_static,
                    params,
                    body,
                )
                return core.MakeValue(type_, 0, (left_val, right_val))

    def await_wrapper(self, callee: Function, cont_index: int) -> Function:
        """Move `callee`'s continuation parameter last when a run-time context
        parameter follows it."""
        if cont_index == len(callee.params) - 1:
            return callee
        key = ("await", callee.name, cont_index)
        found = self.copies.get(key)
        if found is not None:
            return found
        before = callee.params[:cont_index]
        cont = callee.params[cont_index]
        after = callee.params[cont_index + 1 :]
        params = tuple(
            Local(i, p.name, p.type) for i, p in enumerate((*before, *after, cont))
        )
        n_before = len(before)
        call_args = (*params[:n_before], params[-1], *params[n_before:-1])
        made = Function(
            self.unique(f"await {callee.name}"),
            params,
            callee.result,
            callee.loc,
            body=Call(callee.name, call_args, callee.result),
        )
        self.copies[key] = made
        self.functions.append(made)
        return made

    def unique(self, name: str) -> str:
        candidate, count = name, 1
        while candidate in self.names:
            count += 1
            candidate = f"{name}#{count}"
        self.names.add(candidate)
        return candidate

    def type_of(self, type_: core.Value) -> Type:
        """The closed type of run-time values that `type_` is."""
        type_ = core_nbe.force(type_)
        match type_:
            case core.PrimValue(
                primitive=core.TypeFormer(name=name), arguments=arguments
            ):
                return self.builtin_type(name, arguments)
            case core.DataValue():
                return self.data_type(type_)
            case core.PiValue(node=node, env=env):
                inner, _, params = core_nbe.open_params(node.params, env)
                runtime_params = tuple(
                    self.type_of(pt)
                    for param, pt in zip(node.params, params, strict=True)
                    if not is_erased_impl(param, pt)
                )
                result = self.type_of(core_nbe.evaluate(node.result, inner))
                return self.closure(runtime_params, result).type
            case _:
                raise InternalError(f"{core_nbe.describe(type_)} is not a closed type")

    def builtin_type(self, name: str, arguments: tuple[core.Value, ...]) -> Type:
        match name, arguments:
            case "Arr", (element, core.Lit(value=int() as length)):
                return ArrayType(self.type_of(element), length)
            case "Arc" | "Span" | "Ptr" | "Cont", (target,):
                return BuiltinType(name, self.type_of(target))
            case "Phantom", (_, _):
                return UNIT
            case "IO", ():
                return UNIT
            case "And", (left, right):
                return self.and_type(left, right)
            case _, () if name in RUNTIME_TYPES:
                return PrimitiveType(RUNTIME_TYPES[name])
            case _:
                raise InternalError(f"{name} is not a type of run-time values")

    def and_type(self, left: core.Value, right: core.Value) -> DataType:
        left_type = self.type_of(left)
        right_type = self.type_of(right)
        key = ("And", left_type, right_type)
        found = self.data.get(key)
        if found is not None:
            return found
        decl = DataDecl(
            f"{describe(left_type)} | {describe(right_type)}", "struct", self.origin
        )
        decl.cases.append(
            CaseDecl(
                decl.name,
                0,
                (FieldDecl("left", left_type), FieldDecl("right", right_type)),
            )
        )
        made = self.data[key] = DataType(decl)
        return made

    def data_type(self, data: core.DataValue) -> DataType:
        key = core_nbe.key_of(data)
        found = self.data.get(key)
        if found is not None:
            return found
        node = data.node
        decl = DataDecl(core_nbe.describe(data), node.kind, node.loc)
        made = self.data[key] = DataType(decl)
        for tag, case in enumerate(node.cases):
            fields = tuple(
                FieldDecl(field_decl.text, self.type_of(field_type))
                for field_decl, field_type, _ in core_nbe.field_types(data, tag)
            )
            decl.cases.append(CaseDecl(case.name, tag, fields))
        return made

    def closure(self, params: tuple[Type, ...], result: Type) -> Closure:
        found = self.closures.get((params, result))
        if found is not None:
            return found
        written = ", ".join(map(describe, params))
        decl = DataDecl(f"Fn ({written}) {describe(result)}", "closure", self.origin)
        type_ = BuiltinType("Arc", DataType(decl))
        locals_ = (
            Local(0, "$closure", type_),
            *(Local(i + 1, f"$a{i}", t) for i, t in enumerate(params)),
        )
        name = self.unique(f"apply {decl.name}")
        decl.apply = Function(name, locals_, result, self.origin)
        self.functions.append(decl.apply)
        made = self.closures[params, result] = Closure(type_, decl, decl.apply)
        return made

    def closure_value(
        self,
        function: core.LamValue,
        captured: tuple[Captured, ...],
        fields: tuple[Expr, ...],
        depths: dict[core.Lam, int] | None = None,
    ) -> Expr:
        """`function` as a run-time value: the case that names its copy,
        holding what it captured."""
        node = function.node
        params: list[Type] = []
        env = function.env
        for param in node.signature.params:
            param_type = core_nbe.evaluate(param.type, env)
            if is_erased_impl(param, param_type):
                env = core_nbe.bind(env, param.name, core.Lit(None, "unit"))
                continue
            if is_static_param(param, param_type):
                raise UserError(
                    node.loc or self.origin,
                    "not-comptime",
                    f"{node.name} needs {param.name.text} while compiling, so it"
                    " cannot be passed around as a value while the program runs",
                )
            params.append(self.type_of(param_type))
            env = core_nbe.bind(env, param.name, runtime(param.name))
        result = self.type_of(core_nbe.evaluate(node.signature.result, env))
        closure = self.closure(tuple(params), result)
        tag = closure.case_of(
            self.copy(function, (), captured, depths=depths), captured
        )
        built = Build(tag, tuple(enumerate(fields)), DataType(closure.decl))
        return Intrinsic("arc_new", (built,), closure.type)

    def extern(
        self, supplied: core.Supplied, params: tuple[Type, ...], result: Type
    ) -> Extern:
        key = (supplied.name, params, result)
        found = self.externs.get(key)
        if found is None:
            name = self.unique(supplied.name)
            found = Extern(name, supplied.name, supplied.loc, params, result)
            self.externs[key] = found
        return found

    def wrapper(
        self, primitive: core.Primitive, before: tuple[core.Value, ...]
    ) -> core.LamValue:
        """A function that calls `primitive` with the arguments it has and
        then its own, to pass it as a value."""
        key = (primitive, *map(core_nbe.key_of, before))
        found = self.wrappers.get(key)
        if found is None:
            signature = core_nbe.force(core_nbe.primitive_type(primitive))
            assert isinstance(signature, core.PiValue)
            env = signature.env
            for param, value in zip(signature.node.params, before, strict=False):
                env = core_nbe.bind(env, param.name, value)
            rest = signature.node.params[len(before) :]
            names = tuple(
                core.Name(p.name.text, is_static=p.name.is_static) for p in rest
            )
            params: list[core.Param] = []
            for param, name in zip(rest, names, strict=True):
                type_ = core_nbe.evaluate(param.type, env)
                params.append(
                    core.Param(
                        name, core_nbe.quote(type_), param.is_square, param.is_impl
                    )
                )
                env = core_nbe.bind(env, param.name, core.NVar(name))
            call = core.App(
                core.Prim(primitive),
                (*map(core_nbe.quote, before), *(core.Var(name) for name in names)),
            )
            result = core_nbe.quote(core_nbe.evaluate(signature.node.result, env))
            name = core_nbe.primitive_name(primitive)
            node = core.Lam(core.Pi(tuple(params), result), call, name)
            found = self.wrappers[key] = core.LamValue(node, None)
        return found


@dataclass
class Body:
    """One copy's body as it is written: its run-time names and their locals."""

    specializer: Specializer
    loc: Loc
    depths: dict[core.Lam, int] = field(default_factory=dict)
    locals: dict[core.Name, Local] = field(default_factory=dict)
    count: int = 0

    def bind(self, name: core.Name, type_: Type) -> Local:
        local = self.locals[name] = self.local(name.text, type_)
        return local

    def local(self, text: str, type_: Type) -> Local:
        self.count += 1
        return Local(self.count - 1, text, type_)

    def expr(self, term: core.Term, env: core.Env) -> Expr:
        return self.lift(self.residual(term, env))

    def residual(self, term: core.Term, env: core.Env) -> Residual:
        match term:
            case core.Var(name=name):
                value = core_nbe.lookup(env, name)
                if isinstance(value, core.NVar) and value.name in self.locals:
                    return self.locals[value.name]
                return value
            case core.Lam():
                return self.function(term, env)
            case core.App(function=core.Lam() as lam, arguments=arguments, loc=loc):
                return self.located(
                    lambda: self.known_call(core.LamValue(lam, env), arguments, env),
                    loc or self.loc,
                )
            case core.App(function=function, arguments=arguments, loc=loc):
                return self.located(
                    lambda: self.call(self.residual(function, env), arguments, env),
                    loc or self.loc,
                )
            case core.Make(type=type_, case=case, fields=fields):
                made = core_nbe.force(core_nbe.evaluate(type_, env))
                if core_nbe.is_static_only(made):
                    return core_nbe.evaluate(term, env)
                items = tuple(self.expr(item, env) for item in fields)
                return self.made(made, case, items)
            case core.Project(receiver=receiver, index=index):
                subject = self.residual(receiver, env)
                if not isinstance(subject, Expr):
                    projected = core_nbe.project(subject, index)
                    if (
                        isinstance(projected, core.NVar)
                        and projected.name in self.locals
                    ):
                        return self.locals[projected.name]
                    return projected
                assert isinstance(subject.type, DataType)
                field_type = subject.type.decl.cases[0].fields[index].type
                return Field(subject, 0, index, field_type)
            case core.Join(left_type=lt, right_type=rt, left=left, right=right):
                lv = core_nbe.force(core_nbe.evaluate(lt, env))
                rv = core_nbe.force(core_nbe.evaluate(rt, env))
                if core_nbe.is_zero_context(lv) and core_nbe.is_zero_context(rv):
                    return core.Lit(None, "unit")
                if core_nbe.is_unit(lv):
                    return self.residual(right, env)
                if core_nbe.is_unit(rv):
                    return self.residual(left, env)
                made = core_nbe.and_type(lv, rv)
                if core_nbe.is_static_only(made):
                    return core_nbe.evaluate(term, env)
                left_res = self.residual(left, env)
                right_res = self.residual(right, env)
                if not isinstance(left_res, Expr) and not isinstance(right_res, Expr):
                    return core.MakeValue(made, 0, (left_res, right_res))
                return self.made(made, 0, (self.lift(left_res), self.lift(right_res)))
            case core.Split(left_type=lt, right_type=rt, receiver=receiver, side=side):
                lv = core_nbe.force(core_nbe.evaluate(lt, env))
                rv = core_nbe.force(core_nbe.evaluate(rt, env))
                if (side == 0 and core_nbe.is_zero_context(lv)) or (
                    side == 1 and core_nbe.is_zero_context(rv)
                ):
                    return core.Lit(None, "unit")
                if core_nbe.is_unit(lv):
                    return self.residual(receiver, env)
                if core_nbe.is_unit(rv):
                    return self.residual(receiver, env)
                subject = self.residual(receiver, env)
                if not isinstance(subject, Expr):
                    projected = core_nbe.project(subject, side)
                    if (
                        isinstance(projected, core.NVar)
                        and projected.name in self.locals
                    ):
                        return self.locals[projected.name]
                    return projected
                assert isinstance(subject.type, DataType)
                field_type = subject.type.decl.cases[0].fields[side].type
                return Field(subject, 0, side, field_type)
            case core.Let(name=name, value=value, body=body):
                return self.let(name, value, body, env)
            case core.If(
                condition=condition, consequence=consequence, alternative=alternative
            ):
                test = self.residual(condition, env)
                if not isinstance(test, Expr):
                    test = core_nbe.force(test)
                if isinstance(test, core.Lit):
                    return self.residual(
                        consequence if test.value else alternative, env
                    )
                then = self.expr(consequence, env)
                otherwise = self.expr(alternative, env)
                return If(self.lift(test), then, otherwise, joined(then, otherwise))
            case core.Match(scrutinee=scrutinee, arms=arms):
                return self.match(self.residual(scrutinee, env), arms, env)
            case core.Same(body=body):
                self.located(lambda: self.require_same(term, env), term.loc)
                return self.residual(body, env)
            case core.With(bindings=bindings, body=body):
                inner = env
                for name, value in bindings:
                    inner = core_nbe.bind(inner, name, core_nbe.evaluate(value, env))
                return self.residual(body, inner)
            case core.MetaTerm(meta=meta):
                assert meta.term is not None
                return self.residual(meta.term, env)
            case core.Await(function=function, arguments=arguments):
                return self.await_(self.residual(function, env), arguments, env)
            case _:
                return self.located(lambda: core_nbe.evaluate(term, env), self.loc)

    def located[T](self, compute: Callable[[], T], loc: Loc) -> T:
        """Run a step that may evaluate, and say where it was if that fails."""
        try:
            return compute()
        except core.StaticTrap as error:
            raise UserError(loc, "not-comptime", error.message) from None
        except core.SameFailed as error:
            raise UserError(
                error.node.loc, "type-mismatch", same_failed(error.node, error.env)
            ) from None
        except RecursionError:
            raise UserError(
                loc,
                "comptime-cycle",
                "this is worked out while compiling, and it does not end",
            ) from None

    def require_same(self, node: core.Same, env: core.Env) -> None:
        left, right = (
            core_nbe.evaluate(node.left, env),
            core_nbe.evaluate(node.right, env),
        )
        if core_nbe.unify(left, right) is not Verdict.EQUAL:
            raise UserError(node.loc, "type-mismatch", same_failed(node, env))

    def function(self, term: core.Lam, env: core.Env) -> Residual:
        """A function that mentions no run-time name is known here. Any
        other is a value made where the program reaches it, holding the
        run-time names it mentions."""
        function = core.LamValue(term, env)
        captured, fields = self.captures_of(term, env)
        if not captured:
            return function
        return self.specializer.closure_value(
            function, captured, fields, depths=self.depths
        )

    def captures_of(
        self, term: core.Lam, env: core.Env
    ) -> tuple[tuple[Captured, ...], tuple[Expr, ...]]:
        captured: list[Captured] = []
        fields: list[Expr] = []
        seen: set[core.Name] = set()
        for name in core_nbe.free_names(term):
            self.collect_runtime_locals(
                core_nbe.lookup(env, name), seen, captured, fields
            )
        return tuple(captured), tuple(fields)

    def collect_runtime_locals(
        self,
        value: core.Value,
        seen: set[core.Name],
        captured: list[Captured],
        fields: list[Expr],
    ) -> None:
        value = core_nbe.force(value)
        if isinstance(value, core.NVar) and value.name in self.locals:
            if value.name not in seen:
                seen.add(value.name)
                local = self.locals[value.name]
                captured.append((value.name, local.type))
                fields.append(local)
        elif isinstance(value, core.MakeValue):
            for item in value.fields:
                self.collect_runtime_locals(item, seen, captured, fields)

    def known_call(
        self,
        function: core.LamValue,
        arguments: tuple[core.Term, ...],
        env: core.Env,
    ) -> Residual:
        """A call of a function known here is a call of its copy, passed
        the run-time names it captured: no closure is made for it."""
        node, callee_env = function.node, function.env
        captured, fields = self.captures_of(node, callee_env)
        static, runtimes, raw, result, ctx_shape = self.arguments(
            node.signature, callee_env, (), arguments, env
        )
        if (
            not captured
            and raw is not None
            and runs_while_compiling(node.signature, raw, result)
        ):
            return core_nbe.apply(function, raw)
        copy = self.specializer.copy(
            function, static, captured, depths=self.depths, ctx_shape=ctx_shape
        )
        passed = (*fields, *runtimes)
        return Call(copy.name, passed, copy.result)

    def made(self, type_: core.Value, case: int, items: tuple[Expr, ...]) -> Expr:
        if isinstance(type_, core.DataValue):
            data = self.specializer.data_type(type_)
            return Build(case, tuple(enumerate(items)), data)
        if (
            isinstance(type_, core.PrimValue)
            and type_.primitive is core.TYPE_PRIMITIVES["And"]
        ):
            data = self.specializer.and_type(type_.arguments[0], type_.arguments[1])
            return Build(case, tuple(enumerate(items)), data)
        array = self.specializer.type_of(type_)
        assert isinstance(array, ArrayType)
        return Array(items, array)

    def lift(self, value: Residual) -> Expr:
        """A value known while compiling, as the expression that makes it."""
        if isinstance(value, Expr):
            return value
        value = core_nbe.force(value)
        match value:
            case core.NVar(name=name) if name in self.locals:
                return self.locals[name]
            case core.Lit(value=None):
                return Const(None, UNIT)
            case core.Lit(value=bytes() as content):
                return Const(content, BYTES)
            case core.Lit(value=literal, type=type_) if type_ != core.BYTES:
                return Const(literal, PrimitiveType(type_))
            case core.MakeValue(type=type_, case=case, fields=fields):
                forced = core_nbe.force(type_)
                if (
                    isinstance(forced, core.PrimValue)
                    and forced.primitive is core.TYPE_PRIMITIVES["Phantom"]
                ):
                    return Const(None, UNIT)
                items = tuple(self.lift(item) for item in fields)
                return self.made(forced, case, items)
            case core.PrimValue(
                primitive=core.Supplied(name="arc_new"), arguments=(target, held)
            ):
                boxed = BuiltinType("Arc", self.specializer.type_of(target))
                return Intrinsic("arc_new", (self.lift(held),), boxed)
            case core.LamValue(node=node, env=env):
                captured, fields = self.captures_of(node, env)
                return self.specializer.closure_value(
                    value, captured, fields, depths=self.depths
                )
            case core.PrimValue(primitive=primitive, arguments=before) if (
                not isinstance(primitive, core.TypeFormer)
            ):
                wrapped = self.specializer.wrapper(primitive, before)
                return self.specializer.closure_value(
                    wrapped, (), (), depths=self.depths
                )
            case _:
                raise UserError(
                    self.loc,
                    "not-comptime",
                    f"{core_nbe.describe(value)} exists only while compiling, and the"
                    " program needs it while it runs",
                )

    def let(
        self, name: core.Name, value: core.Term, body: core.Term, env: core.Env
    ) -> Residual:
        """A binding that a type mentions is worked out here; any other
        runs in the program, unless what it binds is already known."""
        if name.is_static:
            bound: Residual = self.located(
                lambda: core_nbe.evaluate(value, env), self.loc
            )
            if core_nbe.is_pending(bound):
                raise UserError(
                    self.loc,
                    "not-comptime",
                    f"{name.text} must be known while compiling",
                )
        else:
            bound = self.residual(value, env)
        if not isinstance(bound, Expr):
            forced = core_nbe.force(bound)
            # Share a non-static `arc_new` binding through one local so repeated
            # uses increment its refcount instead of re-allocating on every use.
            if (
                not name.is_static
                and name.text != "_"
                and isinstance(forced, core.PrimValue)
                and isinstance(forced.primitive, core.Supplied)
                and forced.primitive.name == "arc_new"
            ):
                bound = self.lift(forced)
            else:
                return self.residual(body, core_nbe.bind(env, name, bound))
        if name.text == "_":
            rest = self.expr(body, env)
            return Seq(bound, rest, rest.type)
        local = self.bind(name, bound.type)
        rest = self.expr(body, core_nbe.bind(env, name, runtime(name)))
        return Var(local, bound, rest, rest.type)

    def match(
        self, subject: Residual, arms: tuple[core.Arm, ...], env: core.Env
    ) -> Residual:
        """A match on a known value is its one arm; on any other, a test of
        the tag for each case, with the fields an arm uses read where it starts."""
        if not isinstance(subject, Expr):
            subject = core_nbe.force(subject)
            assert isinstance(subject, core.MakeValue)
            arm = arms[subject.case]
            for name, value in zip(arm.names, subject.fields, strict=True):
                env = core_nbe.bind(env, name, value)
            return self.residual(arm.body, env)
        assert isinstance(subject.type, DataType)
        held = subject if isinstance(subject, Local) else None
        scrutinee = held or self.local("$subject", subject.type)
        chain: Expr = Intrinsic("trap", (), NEVER)
        for tag in reversed(range(len(arms))):
            body = self.arm(scrutinee, tag, arms[tag], env)
            if tag == len(arms) - 1:
                chain = body
            else:
                test = Binary("==", Tag(scrutinee), Const(tag, INT32), BOOL)
                chain = If(test, body, chain, joined(body, chain))
        if held is None:
            return Var(scrutinee, subject, chain, chain.type)
        return chain

    def arm(self, scrutinee: Local, tag: int, arm: core.Arm, env: core.Env) -> Expr:
        assert isinstance(scrutinee.type, DataType)
        fields = scrutinee.type.decl.cases[tag].fields
        used = set(core_nbe.free_names(arm.body))
        read: list[tuple[Local, Expr]] = []
        for index, name in enumerate(arm.names):
            if name in used:
                local = self.bind(name, fields[index].type)
                read.append((local, Field(scrutinee, tag, index, local.type)))
                env = core_nbe.bind(env, name, runtime(name))
        body = self.expr(arm.body, env)
        for local, init in reversed(read):
            body = Var(local, init, body, body.type)
        return body

    def call(
        self, function: Residual, arguments: tuple[core.Term, ...], env: core.Env
    ) -> Residual:
        if isinstance(function, Expr):
            apply = closure_apply(function.type)
            passed_terms = (
                arguments[:-1] if len(arguments) == len(apply.params) else arguments
            )
            operands = tuple(self.expr(argument, env) for argument in passed_terms)
            return Call(apply.name, (function, *operands), apply.result)
        function = core_nbe.force(function)
        match function:
            case core.LamValue():
                return self.known_call(function, arguments, env)
            case core.PrimValue(
                primitive=core.Supplied(name="trust", is_intrinsic=True)
            ):
                return self.trusted(arguments, env)
            case core.PrimValue(primitive=primitive, arguments=before) if (
                not isinstance(primitive, core.TypeFormer)
            ):
                return self.primitive(primitive, before, arguments, env)
            case _:
                values = tuple(core_nbe.evaluate(a, env) for a in arguments)
                return core_nbe.apply(function, values)

    def trusted(self, arguments: tuple[core.Term, ...], env: core.Env) -> Residual:
        """`trust(action)` discharges `IO` and forwards `E`. One written there
        as a function is specialized directly with no closure made for it."""
        e_term, action, ctx_e = arguments[1], arguments[2], arguments[3]
        while isinstance(action, core.MetaTerm) and action.meta.term is not None:
            action = action.meta.term
        e_val = core_nbe.force(core_nbe.evaluate(e_term, env))
        if core_nbe.is_zero_context(e_val):
            arg: core.Term = core.Lit(None, "unit")
        else:
            arg = core.Join(
                e_term,
                core.Prim(core.TYPE_PRIMITIVES["IO"]),
                ctx_e,
                core.Lit(None, "unit"),
            )
        if isinstance(action, core.Lam):
            if core_nbe.is_zero_context(e_val):
                inner = env
                for param in action.signature.params:
                    inner = core_nbe.bind(inner, param.name, core.Lit(None, "unit"))
                return self.residual(action.body, inner)
            return self.known_call(core.LamValue(action, env), (arg,), env)
        return self.call(self.residual(action, env), (arg,), env)

    def arguments(
        self,
        signature: core.Pi,
        callee_env: core.Env,
        before: tuple[core.Value, ...],
        arguments: tuple[core.Term, ...],
        env: core.Env,
        skip_index: int | None = None,
    ) -> tuple[
        tuple[core.Value, ...],
        tuple[Expr, ...],
        tuple[core.Value, ...] | None,
        core.Value,
        ContextShape | None,
    ]:
        """Split a call's arguments into static values (for `copy`), run-time
        expressions, optional full static tuple (when every parameter is
        statically known), the result type, and the per-leaf context shape."""
        static: list[core.Value] = list(before)
        runtimes: list[Expr] = []
        raw: list[core.Value] | None = list(before)
        ctx_shape: ContextShape | None = None
        for param, value in zip(signature.params, before, strict=False):
            callee_env = core_nbe.bind(callee_env, param.name, value)
        params = signature.params[len(before) :]
        arg_iter = iter(arguments)
        for index, param in enumerate(params):
            if index == skip_index:
                raw = None
                callee_env = core_nbe.bind(callee_env, param.name, runtime(param.name))
                continue
            argument = next(arg_iter, None)
            if argument is None:
                callee_env = core_nbe.bind(callee_env, param.name, runtime(param.name))
                continue
            param_type = core_nbe.evaluate(param.type, callee_env)
            if param.is_impl:
                shape, cstat, crun, cval = self.split_context_arg(
                    param_type, argument, env
                )
                ctx_shape = shape
                static.extend(cstat)
                runtimes.extend(crun)
                if crun:
                    raw = None
                elif raw is not None:
                    raw.append(cval)
                callee_env = core_nbe.bind(callee_env, param.name, cval)
            elif is_static_param(param, param_type):
                value = core_nbe.evaluate(argument, env)
                static.append(value)
                if raw is not None:
                    raw.append(value)
                callee_env = core_nbe.bind(callee_env, param.name, value)
            else:
                res = self.residual(argument, env)
                if isinstance(res, Expr):
                    raw = None
                    runtimes.append(res)
                else:
                    if raw is not None:
                        raw.append(res)
                    runtimes.append(self.lift(res))
                callee_env = core_nbe.bind(callee_env, param.name, runtime(param.name))
        return (
            tuple(static),
            tuple(runtimes),
            tuple(raw) if raw is not None else None,
            core_nbe.evaluate(signature.result, callee_env),
            ctx_shape,
        )

    def split_context_arg(
        self, param_type: core.Value, term: core.Term, env: core.Env
    ) -> tuple[ContextShape, list[core.Value], list[Expr], core.Value]:
        """Split a `{...}` context argument per `And` leaf into erased, static,
        and run-time parts so static-only capabilities (like `Functor(F)`) can
        sit beside run-time handlers (like `Log`)."""
        while isinstance(term, core.MetaTerm) and term.meta.term is not None:
            term = term.meta.term
        param_type = core_nbe.force(param_type)
        if core_nbe.is_zero_context(param_type):
            return "erased", [], [], core.Lit(None, "unit")
        if core_nbe.is_and(param_type):
            assert isinstance(param_type, core.PrimValue)
            lt_val, rt_val = param_type.arguments
            if isinstance(term, core.Join):
                jlv = core_nbe.force(core_nbe.evaluate(term.left_type, env))
                jrv = core_nbe.force(core_nbe.evaluate(term.right_type, env))
                if core_nbe.is_unit(jlv):
                    return self.split_context_arg(param_type, term.right, env)
                if core_nbe.is_unit(jrv):
                    return self.split_context_arg(param_type, term.left, env)
                ls, lstat, lrun, lval = self.split_context_arg(lt_val, term.left, env)
                rs, rstat, rrun, rval = self.split_context_arg(rt_val, term.right, env)
                return (
                    (ls, rs),
                    [*lstat, *rstat],
                    [*lrun, *rrun],
                    core.MakeValue(param_type, 0, (lval, rval)),
                )
            res = self.residual(term, env)
            if isinstance(res, core.MakeValue) and len(res.fields) == 2:
                return self.split_context_value(param_type, res)
            if isinstance(res, Expr):
                if core_nbe.is_static_only(param_type):
                    raise UserError(
                        self.loc,
                        "not-comptime",
                        f"{core_nbe.describe(param_type)} must be known while compiling",
                    )
                return "runtime", [], [res], runtime(core.Name("$ctx"))
            return "static", [res], [], res
        res = self.residual(term, env)
        if isinstance(res, Expr):
            if core_nbe.is_static_only(param_type):
                raise UserError(
                    self.loc,
                    "not-comptime",
                    f"{core_nbe.describe(param_type)} must be known while compiling",
                )
            return "runtime", [], [res], runtime(core.Name("$ctx"))
        if isinstance(res, core.NVar) and res.name in self.locals:
            if core_nbe.is_static_only(param_type):
                raise UserError(
                    self.loc,
                    "not-comptime",
                    f"{core_nbe.describe(param_type)} must be known while compiling",
                )
            return "runtime", [], [self.locals[res.name]], res
        return "static", [res], [], res

    def split_context_value(
        self, param_type: core.Value, value: core.Value
    ) -> tuple[ContextShape, list[core.Value], list[Expr], core.Value]:
        param_type, value = core_nbe.force(param_type), core_nbe.force(value)
        if core_nbe.is_zero_context(param_type):
            return "erased", [], [], core.Lit(None, "unit")
        if (
            core_nbe.is_and(param_type)
            and isinstance(value, core.MakeValue)
            and len(value.fields) == 2
        ):
            assert isinstance(param_type, core.PrimValue)
            ls, lstat, lrun, lval = self.split_context_value(
                param_type.arguments[0], value.fields[0]
            )
            rs, rstat, rrun, rval = self.split_context_value(
                param_type.arguments[1], value.fields[1]
            )
            return (
                (ls, rs),
                [*lstat, *rstat],
                [*lrun, *rrun],
                core.MakeValue(param_type, 0, (lval, rval)),
            )
        if isinstance(value, core.NVar) and value.name in self.locals:
            if core_nbe.is_static_only(param_type):
                raise UserError(
                    self.loc,
                    "not-comptime",
                    f"{core_nbe.describe(param_type)} must be known while compiling",
                )
            return "runtime", [], [self.locals[value.name]], value
        return "static", [value], [], value

    def primitive(
        self,
        primitive: core.Primitive,
        before: tuple[core.Value, ...],
        arguments: tuple[core.Term, ...],
        env: core.Env,
    ) -> Residual:
        """An operator, intrinsic or extern applied. What can be worked out
        from known operands is; a trap is left for the program to meet."""
        signature = core_nbe.force(core_nbe.primitive_type(primitive))
        assert isinstance(signature, core.PiValue)
        _, passed, raw, result, _ = self.arguments(
            signature.node, signature.env, before, arguments, env
        )
        if raw is not None:
            try:
                return core_nbe.apply_primitive(primitive, raw)
            except core.StaticTrap:
                pass
        type_ = self.specializer.type_of(result)
        match primitive:
            case core.Conversion(target=target):
                return Convert(passed[0], PrimitiveType(target))
            case core.Supplied(name="size_of" | "offset_of" as name, is_intrinsic=True):
                return self.laid_out(name, raw, type_)
            case core.Supplied(name=name, is_intrinsic=True):
                return self.intrinsic(name, passed, type_)
            case core.Supplied():
                extern = self.specializer.extern(
                    primitive, tuple(operand.type for operand in passed), type_
                )
                return Call(extern.name, passed, type_)
            case core.TypeFormer(name=name):
                raise InternalError(f"{name} is a type, not a function")

    def intrinsic(self, name: str, operands: tuple[Expr, ...], type_: Type) -> Expr:
        """An intrinsic on run-time operands. Scalar operator intrinsics lower
        to `Binary`/`Unary`, and array length/fill use static lengths."""
        if (binary_op := core.INTRINSIC_BINARY.get(name)) is not None:
            left, right = operands
            return Binary(binary_op, left, right, type_)
        if (unary_op := core.INTRINSIC_UNARY.get(name)) is not None:
            (operand,) = operands
            return Unary(unary_op, operand, type_)
        match name, operands, type_:
            case "phantom", (), _:
                return Const(None, UNIT)
            case "array_len", (array,), _:
                assert isinstance(array.type, ArrayType)
                return Seq(array, Const(array.type.length, USIZE), USIZE)
            case "array_fill", (value,), ArrayType(length=length):
                if length > vocab.MAX_ARRAY_LENGTH:
                    raise UserError(
                        self.loc,
                        "array-too-long",
                        f"array length {length} exceeds maximum {vocab.MAX_ARRAY_LENGTH}",
                    )
                held = self.local("$fill", value.type)
                return Var(held, value, Array((held,) * length, type_), type_)
            case _:
                return Intrinsic(name, operands, type_)

    def laid_out(
        self, name: str, known: tuple[core.Value, ...] | None, type_: Type
    ) -> Expr:
        """How big a type is, or where its field at an index is: what the
        next pass, which lays types out, is left to say."""
        match tuple(core.force(value) for value in known or ()):
            case (asked,):
                return Intrinsic(name, (), type_, self.specializer.type_of(asked))
            case (asked, core.Lit(value=int() as index)):
                of = self.specializer.type_of(asked)
                return Intrinsic(name, (Const(index, USIZE),), type_, of)
            case _:
                raise UserError(
                    self.loc,
                    "not-comptime",
                    f"what {name} is asked must be known while compiling",
                )

    def await_(
        self, function: Residual, arguments: tuple[core.Term, ...], env: core.Env
    ) -> Expr:
        if isinstance(function, Expr):
            callee = closure_apply(function.type)
            passed_terms = (
                arguments[:-1]
                if len(arguments) == len(callee.params) - 1
                else arguments
            )
            passed = (
                function,
                *(self.expr(argument, env) for argument in passed_terms),
            )
        else:
            function = core_nbe.force(function)
            if isinstance(function, core.PrimValue) and not isinstance(
                function.primitive, core.TypeFormer
            ):
                function = self.specializer.wrapper(
                    function.primitive, function.arguments
                )
            assert isinstance(function, core.LamValue)
            cont_index = last_round_index(function.node.signature)
            static, passed, _, _, ctx_shape = self.arguments(
                function.node.signature,
                function.env,
                (),
                arguments,
                env,
                skip_index=cont_index,
            )
            callee = self.specializer.copy(
                function, static, (), depths=self.depths, ctx_shape=ctx_shape
            )
        target = self.specializer.await_wrapper(
            callee, last_cont_param_index(callee.params)
        )
        continuation = target.params[-1].type
        assert isinstance(continuation, BuiltinType)
        return Await(target.name, passed, continuation.target)


#
# Helpers
#


SPECIALIZATION_LIMIT = 128

# The builtin types that hold a value while the program runs, by name.
RUNTIME_TYPES: dict[str, vocab.PrimitiveType] = {
    **core.SCALARS,
    "unit": "unit",
    "never": "never",
}


def runtime(name: core.Name) -> core.NVar:
    """What a copy's environment holds for a name that only the running
    program knows: the name itself, whose local the body has."""
    return core.NVar(name, pending=True)


def is_erased_impl(param: core.Param, type_: core.Value) -> bool:
    """Whether an implicit parameter (`Pure`, `IO`, etc.) carries no run-time data."""
    return param.is_impl and core_nbe.is_zero_context(type_)


def is_static_param(param: core.Param, type_: core.Value) -> bool:
    return (
        param.is_square
        or param.name.is_static
        or core_nbe.is_static_only(type_)
        or is_erased_impl(param, type_)
    )


def last_round_index(signature: core.Pi) -> int:
    for index in range(len(signature.params) - 1, -1, -1):
        param = signature.params[index]
        if not param.is_square and not param.is_impl:
            return index
    raise InternalError("await callee has no continuation parameter")


def default_context_shape(type_: core.Value) -> ContextShape:
    return "erased" if core_nbe.is_zero_context(type_) else "runtime"


def capture_key(value: core.Value, captured: set[core.Name]) -> object:
    """`core.key_of(value)` while treating captured run-time locals inside a
    mixed static/run-time context `MakeValue` as placeholders."""
    value = core_nbe.force(value)
    if isinstance(value, core.NVar) and value.name in captured:
        return ("captured", value.name)
    if isinstance(value, core.MakeValue):
        return (
            core_nbe.key_of(value.type),
            value.case,
            *(capture_key(item, captured) for item in value.fields),
        )
    return core_nbe.key_of(value)


def last_cont_param_index(params: tuple[Local, ...]) -> int:
    for index in range(len(params) - 1, -1, -1):
        param_type = params[index].type
        if isinstance(param_type, BuiltinType) and param_type.name == "Cont":
            return index
    raise InternalError("await callee has no continuation parameter")


def runs_while_compiling(
    signature: core.Pi, raw: tuple[core.Value, ...], result: core.Value
) -> bool:
    """Whether a call with `raw` static arguments is worked out here, as
    against being left as a call for the program to make: one of a function
    with only a square pack, which is a value for each choice of its
    arguments, or one whose result exists only while compiling."""
    return len(raw) == len(signature.params) and (
        not signature.has_round_pack or core_nbe.is_static_only(result)
    )


def joined(then: Expr, otherwise: Expr) -> Type:
    """The type of a branch: that of the arm that returns, if only one does."""
    return otherwise.type if then.type == NEVER else then.type


def same_failed(node: core.Same, env: core.Env) -> str:
    left = core_nbe.describe(core_nbe.evaluate(node.left, env))
    right = core_nbe.describe(core_nbe.evaluate(node.right, env))
    return f"expected {right}, found {left}, for the values this is used with"
