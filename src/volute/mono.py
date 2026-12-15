"""Monomorphized IR datatypes (`mono.Program`): closed, first-order functions and types."""

from dataclasses import dataclass, field
from typing import Literal

from . import vocab
from .excepts import InternalError
from .source import Loc

__all__ = [
    "BOOL",
    "BYTES",
    "EXPRS",
    "INT32",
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
]


#
# Public API
#


@dataclass(frozen=True)
class Program:
    functions: tuple[Function, ...]
    externs: tuple[Extern, ...]
    config: vocab.BuildConfig


def cases_of(type_: DataType) -> tuple[CaseDecl, ...]:
    return tuple(type_.decl.cases)


def case_fields_of(type_: DataType, tag: int) -> tuple[FieldDecl, ...]:
    return type_.decl.cases[tag].fields


def closure_apply(type_: Type) -> Function:
    """The function that calls a function value of `type_`."""
    match type_:
        case BuiltinType(target=DataType(decl=DataDecl(apply=Function() as apply))):
            return apply
        case _:
            raise InternalError(f"{describe(type_)} is not a function")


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
