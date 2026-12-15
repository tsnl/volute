"""Typed IR: one closed function for each copy (`core.Program -> tir.Program`).

A copy is a function specialized to its static arguments: the types and the
values that types mention. Copies are made on demand, starting from the
entry, and a copy is entered in the table before its body is written, so
recursion becomes a call to itself.

A copy's body is its core term run by `core.evaluate` wherever a value is
static, and written down as an expression wherever it is not. A call in
that second kind of position stays a call, to a copy. Nothing static is
left in what is written: every type here is closed and first order.

A function passed as a value is a case of an enum, one enum for each
function type, held in an `Arc`. The case's fields are what the function
captured, and calling the value is a match on the case.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from . import core, vocab
from .core import Verdict
from .excepts import InternalError, UserError
from .source import Loc

__all__ = [
    "BOOL",
    "BYTES",
    "NEVER",
    "UNIT",
    "USIZE",
    "Array",
    "ArrayType",
    "Await",
    "Binary",
    "Build",
    "BuiltinName",
    "BuiltinType",
    "Call",
    "CaseDecl",
    "Const",
    "Convert",
    "DataDecl",
    "DataType",
    "Expr",
    "Extern",
    "Field",
    "FieldDecl",
    "Function",
    "If",
    "Intrinsic",
    "Local",
    "PrimitiveType",
    "Program",
    "Seq",
    "Tag",
    "Type",
    "Unary",
    "Var",
    "case_fields_of",
    "cases_of",
    "closure_apply",
    "describe",
    "specialize",
]


#
# Public API
#


def specialize(program: core.Program) -> Program:
    """Every copy that the entry reaches, each with its body written out."""
    specializer = Specializer(program.entry.loc)
    entry = core.force(core.definition_value(program.entry))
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
    """An operation the compiler supplies, by the name the prelude binds."""

    name: str
    arguments: tuple[Expr, ...]
    type: Type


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
    ) -> Function:
        """The copy of `function` for these static arguments. `captured`
        are the run-time names its body mentions, which the copy takes as
        its first parameters."""
        node = function.node
        names = {name for name, _ in captured}
        key = (
            node,
            captured,
            *(
                core.key_of(core.lookup(function.env, name))
                for name in core.free_names(node)
                if name not in names
            ),
            *(core.key_of(value) for value in static),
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
            env = core.bind(env, name, runtime(name))
        remaining = iter(static)
        for param in node.signature.params:
            param_type = core.evaluate(param.type, env)
            if is_static_param(param, param_type):
                env = core.bind(env, param.name, next(remaining))
            else:
                params.append(body.bind(param.name, self.type_of(param_type)))
                env = core.bind(env, param.name, runtime(param.name))
        result = self.type_of(core.evaluate(node.signature.result, env))
        described = ", ".join(core.describe(value) for value in static)
        if len(described) > 80:
            described = described[:77] + "..."
        name = self.unique(export or node.name + (f"({described})" if static else ""))
        made = Function(name, tuple(params), result, body.loc, export=export)
        self.copies[key] = made
        self.functions.append(made)

        def write() -> None:
            made.body = body.located(lambda: body.expr(node.body, env), body.loc)

        self.unwritten.append(write)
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
        type_ = core.force(type_)
        match type_:
            case core.PrimValue(
                primitive=core.TypeFormer(name=name), arguments=arguments
            ):
                return self.builtin_type(name, arguments)
            case core.DataValue():
                return self.data_type(type_)
            case core.PiValue(node=node, env=env):
                inner, _, params = core.open_params(node.params, env)
                result = self.type_of(core.evaluate(node.result, inner))
                return self.closure(tuple(map(self.type_of, params)), result).type
            case _:
                raise InternalError(f"{core.describe(type_)} is not a closed type")

    def builtin_type(self, name: str, arguments: tuple[core.Value, ...]) -> Type:
        match name, arguments:
            case "Arr", (element, core.Lit(value=int() as length)):
                return ArrayType(self.type_of(element), length)
            case "Arc" | "Span" | "Ptr" | "Cont", (target,):
                return BuiltinType(name, self.type_of(target))
            case "Phantom", (_, _):
                return UNIT
            case _, () if name in RUNTIME_TYPES:
                return PrimitiveType(RUNTIME_TYPES[name])
            case _:
                raise InternalError(f"{name} is not a type of run-time values")

    def data_type(self, data: core.DataValue) -> DataType:
        key = core.key_of(data)
        found = self.data.get(key)
        if found is not None:
            return found
        node = data.node
        decl = DataDecl(core.describe(data), node.kind, node.loc)
        made = self.data[key] = DataType(decl)
        for tag, case in enumerate(node.cases):
            fields = tuple(
                FieldDecl(field_decl.text, self.type_of(field_type))
                for field_decl, field_type, _ in core.field_types(data, tag)
            )
            decl.cases.append(CaseDecl(case.name, tag, fields))
        return made

    def closure(self, params: tuple[Type, ...], result: Type) -> Closure:
        found = self.closures.get((params, result))
        if found is not None:
            return found
        written = ", ".join(map(describe, params))
        decl = DataDecl(f"Π ({written}) {describe(result)}", "closure", self.origin)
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
            param_type = core.evaluate(param.type, env)
            if is_static_param(param, param_type):
                raise UserError(
                    node.loc or self.origin,
                    "not-comptime",
                    f"{node.name} needs {param.name.text} while compiling, so it"
                    " cannot be passed around as a value while the program runs",
                )
            params.append(self.type_of(param_type))
            env = core.bind(env, param.name, runtime(param.name))
        result = self.type_of(core.evaluate(node.signature.result, env))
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
        key = (primitive, *map(core.key_of, before))
        found = self.wrappers.get(key)
        if found is None:
            signature = core.force(core.primitive_type(primitive))
            assert isinstance(signature, core.PiValue)
            env = signature.env
            for param, value in zip(signature.node.params, before, strict=False):
                env = core.bind(env, param.name, value)
            rest = signature.node.params[len(before) :]
            names = tuple(
                core.Name(p.name.text, is_static=p.name.is_static) for p in rest
            )
            params: list[core.Param] = []
            for param, name in zip(rest, names, strict=True):
                type_ = core.evaluate(param.type, env)
                params.append(
                    core.Param(name, core.quote(type_), param.is_square, param.is_impl)
                )
                env = core.bind(env, param.name, core.NVar(name))
            call = core.App(
                core.Prim(primitive),
                (*map(core.quote, before), *(core.Var(name) for name in names)),
            )
            result = core.quote(core.evaluate(signature.node.result, env))
            name = core.primitive_name(primitive)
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
                value = core.lookup(env, name)
                if isinstance(value, core.NVar) and value.name in self.locals:
                    return self.locals[value.name]
                return value
            case core.Lam():
                return self.function(term, env)
            case core.App(function=core.Lam() as lam, arguments=arguments, loc=loc):
                return self.located(
                    lambda: self.direct_call(lam, env, arguments),
                    loc or self.loc,
                )
            case core.App(function=function, arguments=arguments, loc=loc):
                return self.located(
                    lambda: self.call(self.residual(function, env), arguments, env),
                    loc or self.loc,
                )
            case core.Make(type=type_, case=case, fields=fields):
                made = core.force(core.evaluate(type_, env))
                if core.is_static_only(made):
                    return core.evaluate(term, env)
                items = tuple(self.expr(item, env) for item in fields)
                return self.made(made, case, items)
            case core.Project(receiver=receiver, index=index):
                subject = self.residual(receiver, env)
                if not isinstance(subject, EXPRS):
                    return core.project(subject, index)
                assert isinstance(subject.type, DataType)
                field_type = subject.type.decl.cases[0].fields[index].type
                return Field(subject, 0, index, field_type)
            case core.Let(name=name, value=value, body=body):
                return self.let(name, value, body, env)
            case core.If(
                condition=condition, consequence=consequence, alternative=alternative
            ):
                test = self.residual(condition, env)
                if not isinstance(test, EXPRS):
                    test = core.force(test)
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
                    inner = core.bind(inner, name, core.evaluate(value, env))
                return self.residual(body, inner)
            case core.MetaTerm(meta=meta):
                assert meta.term is not None
                return self.residual(meta.term, env)
            case core.Await(function=function, arguments=arguments):
                return self.await_(self.residual(function, env), arguments, env)
            case _:
                return self.located(lambda: core.evaluate(term, env), self.loc)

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
        left, right = core.evaluate(node.left, env), core.evaluate(node.right, env)
        if core.unify(left, right) is not Verdict.EQUAL:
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
        for name in core.free_names(term):
            local = self.runtime_local(env, name)
            if local is not None:
                captured.append((name, local.type))
                fields.append(local)
        return tuple(captured), tuple(fields)

    def runtime_local(self, env: core.Env, name: core.Name) -> Local | None:
        value = core.lookup(env, name)
        if isinstance(value, core.NVar) and value.name in self.locals:
            return self.locals[value.name]
        return None

    def direct_call(
        self, lam: core.Lam, env: core.Env, arguments: tuple[core.Term, ...]
    ) -> Residual:
        """An immediately-called local lambda can specialize directly with
        captured locals instead of allocating a closure."""
        function = core.LamValue(lam, env)
        captured, fields = self.captures_of(lam, env)
        operands_, result = self.arguments(lam.signature, env, (), arguments, env)
        static = tuple(o.value for o in operands_ if isinstance(o, Static))
        if not captured and runs_while_compiling(lam.signature, len(static), result):
            return core.apply(function, static)
        copy = self.specializer.copy(function, static, captured, depths=self.depths)
        passed = (
            *fields,
            *(self.lift(o) for o in operands_ if not isinstance(o, Static)),
        )
        return Call(copy.name, passed, copy.result)

    def made(self, type_: core.Value, case: int, items: tuple[Expr, ...]) -> Expr:
        if isinstance(type_, core.DataValue):
            data = self.specializer.data_type(type_)
            return Build(case, tuple(enumerate(items)), data)
        array = self.specializer.type_of(type_)
        assert isinstance(array, ArrayType)
        return Array(items, array)

    def lift(self, value: Residual) -> Expr:
        """A value known while compiling, as the expression that makes it."""
        if isinstance(value, EXPRS):
            return value
        value = core.force(value)
        match value:
            case core.Lit(value=None):
                return Const(None, UNIT)
            case core.Lit(value=bytes() as content):
                return Const(content, BYTES)
            case core.Lit(value=literal, type=type_) if type_ != core.BYTES:
                return Const(literal, PrimitiveType(type_))
            case core.MakeValue(type=type_, case=case, fields=fields):
                forced = core.force(type_)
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
            case core.LamValue():
                return self.specializer.closure_value(value, (), (), depths=self.depths)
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
                    f"{core.describe(value)} exists only while compiling, and the"
                    " program needs it while it runs",
                )

    def let(
        self, name: core.Name, value: core.Term, body: core.Term, env: core.Env
    ) -> Residual:
        """A binding that a type mentions is worked out here; any other
        runs in the program, unless what it binds is already known."""
        if name.is_static:
            bound: Residual = self.located(lambda: core.evaluate(value, env), self.loc)
        else:
            bound = self.residual(value, env)
        if not isinstance(bound, EXPRS):
            forced = core.force(bound)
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
                return self.residual(body, core.bind(env, name, bound))
        if name.text == "_":
            rest = self.expr(body, env)
            return Seq(bound, rest, rest.type)
        local = self.bind(name, bound.type)
        rest = self.expr(body, core.bind(env, name, runtime(name)))
        return Var(local, bound, rest, rest.type)

    def match(
        self, subject: Residual, arms: tuple[core.Arm, ...], env: core.Env
    ) -> Residual:
        """A match on a known value is its one arm; on any other, a test of
        the tag for each case, with the fields an arm uses read where it starts."""
        if not isinstance(subject, EXPRS):
            subject = core.force(subject)
            assert isinstance(subject, core.MakeValue)
            arm = arms[subject.case]
            for name, value in zip(arm.names, subject.fields, strict=True):
                env = core.bind(env, name, value)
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
        used = set(core.free_names(arm.body))
        read: list[tuple[Local, Expr]] = []
        for index, name in enumerate(arm.names):
            if name in used:
                local = self.bind(name, fields[index].type)
                read.append((local, Field(scrutinee, tag, index, local.type)))
                env = core.bind(env, name, runtime(name))
        body = self.expr(arm.body, env)
        for local, init in reversed(read):
            body = Var(local, init, body, body.type)
        return body

    def call(
        self, function: Residual, arguments: tuple[core.Term, ...], env: core.Env
    ) -> Residual:
        if isinstance(function, EXPRS):
            operands = tuple(self.expr(argument, env) for argument in arguments)
            apply = closure_apply(function.type)
            return Call(apply.name, (function, *operands), apply.result)
        function = core.force(function)
        match function:
            case core.LamValue(node=node, env=callee_env):
                operands_, result = self.arguments(
                    node.signature, callee_env, (), arguments, env
                )
                static = tuple(o.value for o in operands_ if isinstance(o, Static))
                if runs_while_compiling(node.signature, len(static), result):
                    return core.apply(function, static)
                copy = self.specializer.copy(function, static, (), depths=self.depths)
                passed = tuple(
                    self.lift(o) for o in operands_ if not isinstance(o, Static)
                )
                return Call(copy.name, passed, copy.result)
            case core.PrimValue(
                primitive=core.Supplied(name="trust", is_intrinsic=True)
            ):
                return self.trusted(arguments[-1], env)
            case core.PrimValue(primitive=primitive, arguments=before) if (
                not isinstance(primitive, core.TypeFormer)
            ):
                return self.primitive(primitive, before, arguments, env)
            case _:
                values = tuple(core.evaluate(a, env) for a in arguments)
                return core.apply(function, values)

    def trusted(self, action: core.Term, env: core.Env) -> Residual:
        """`trust(action)` is a call of `action`. One written there as a
        function is its body, with no function value made for it."""
        if isinstance(action, core.Lam):
            return self.residual(action.body, env)
        return self.call(self.residual(action, env), (), env)

    def arguments(
        self,
        signature: core.Pi,
        callee_env: core.Env,
        before: tuple[core.Value, ...],
        arguments: tuple[core.Term, ...],
        env: core.Env,
    ) -> tuple[list[Static | Residual], core.Value]:
        """A call's arguments in order, the static ones marked, and the
        type of its result. `before` are the arguments the function already
        has. An argument that an `await` leaves to the task has no term."""
        operands: list[Static | Residual] = []
        for param, value in zip(signature.params, before, strict=False):
            operands.append(Static(value))
            callee_env = core.bind(callee_env, param.name, value)
        params = signature.params[len(before) :]
        for param, argument in zip(params, arguments, strict=False):
            param_type = core.evaluate(param.type, callee_env)
            if is_static_param(param, param_type):
                value = core.evaluate(argument, env)
                operands.append(Static(value))
                callee_env = core.bind(callee_env, param.name, value)
            else:
                operands.append(self.residual(argument, env))
                callee_env = core.bind(callee_env, param.name, runtime(param.name))
        for param in params[len(arguments) :]:
            callee_env = core.bind(callee_env, param.name, runtime(param.name))
        return operands, core.evaluate(signature.result, callee_env)

    def primitive(
        self,
        primitive: core.Primitive,
        before: tuple[core.Value, ...],
        arguments: tuple[core.Term, ...],
        env: core.Env,
    ) -> Residual:
        """An operator, intrinsic or extern applied. What can be worked out
        from known operands is; a trap is left for the program to meet."""
        signature = core.force(core.primitive_type(primitive))
        assert isinstance(signature, core.PiValue)
        operands, result = self.arguments(
            signature.node, signature.env, before, arguments, env
        )
        known = [o.value if isinstance(o, Static) else o for o in operands]
        if not any(isinstance(operand, EXPRS) for operand in known):
            try:
                return core.apply_primitive(
                    primitive, tuple(o for o in known if not isinstance(o, EXPRS))
                )
            except core.StaticTrap:
                pass
        passed = tuple(self.lift(o) for o in operands if not isinstance(o, Static))
        type_ = self.specializer.type_of(result)
        match primitive:
            case core.BinaryOperation(operator=operator):
                return Binary(operator, passed[0], passed[1], type_)
            case core.UnaryOperation(operator=operator):
                return Unary(operator, passed[0], type_)
            case core.Conversion(target=target):
                return Convert(passed[0], PrimitiveType(target))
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
        """An intrinsic on run-time operands. The two that only a static
        length shapes are written out here."""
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

    def await_(
        self, function: Residual, arguments: tuple[core.Term, ...], env: core.Env
    ) -> Expr:
        if isinstance(function, EXPRS):
            callee = closure_apply(function.type)
            passed = (function, *(self.expr(argument, env) for argument in arguments))
        else:
            function = core.force(function)
            if isinstance(function, core.PrimValue) and not isinstance(
                function.primitive, core.TypeFormer
            ):
                function = self.specializer.wrapper(
                    function.primitive, function.arguments
                )
            assert isinstance(function, core.LamValue)
            operands, _ = self.arguments(
                function.node.signature, function.env, (), arguments, env
            )
            static = tuple(o.value for o in operands if isinstance(o, Static))
            callee = self.specializer.copy(function, static, (), depths=self.depths)
            passed = tuple(self.lift(o) for o in operands if not isinstance(o, Static))
        continuation = callee.params[-1].type
        assert isinstance(continuation, BuiltinType)
        return Await(callee.name, passed, continuation.target)


@dataclass(frozen=True)
class Static:
    """An argument for a parameter that the copy is specialized to."""

    value: core.Value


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


def closure_apply(type_: Type) -> Function:
    """The function that calls a function value of `type_`."""
    match type_:
        case BuiltinType(target=DataType(decl=DataDecl(apply=Function() as apply))):
            return apply
        case _:
            raise InternalError(f"{describe(type_)} is not a function")


def runtime(name: core.Name) -> core.NVar:
    """What a copy's environment holds for a name that only the running
    program knows: the name itself, whose local the body has."""
    return core.NVar(name, pending=True)


def is_static_param(param: core.Param, type_: core.Value) -> bool:
    return param.is_square or param.name.is_static or core.is_static_only(type_)


def runs_while_compiling(signature: core.Pi, static: int, result: core.Value) -> bool:
    """Whether a call with `static` static arguments is worked out here, as
    against being left as a call for the program to make: one of a function
    with only a square pack, which is a value for each choice of its
    arguments, or one whose result exists only while compiling."""
    return static == len(signature.params) and (
        not signature.has_round_pack or core.is_static_only(result)
    )


def joined(then: Expr, otherwise: Expr) -> Type:
    """The type of a branch: that of the arm that returns, if only one does."""
    return otherwise.type if then.type == NEVER else then.type


def same_failed(node: core.Same, env: core.Env) -> str:
    left = core.describe(core.evaluate(node.left, env))
    right = core.describe(core.evaluate(node.right, env))
    return f"expected {right}, found {left}, for the values this is used with"
