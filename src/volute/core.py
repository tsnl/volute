"""Core IR datatypes (`core.Program`, `Term`, `Value`, `Definition`)."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from . import vocab
from .excepts import DiagnosticId
from .source import Loc

__all__ = [
    "BOOL",
    "BYTES",
    "BYTE_SPAN",
    "INTRINSIC_BINARY",
    "INTRINSIC_UNARY",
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
    "Literal_",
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
    "Neutral",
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
    "Value",
    "Var",
    "Verdict",
    "With",
    "array_type",
    "builtin_type",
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


class Verdict(Enum):
    EQUAL = "equal"
    DIFFERENT = "different"
    STUCK = "stuck"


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
type Primitive = TypeFormer | Conversion | Supplied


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


# A value that waits for another: an unknown, or what is stuck on one.
Neutral = NVar | NApp | NField | NIf | NMatch | NSame | MetaValue

type Value = Lit | PrimValue | LamValue | PiValue | DataValue | MakeValue | Neutral


#
# Errors that an evaluation meets; whoever asked for it says where
#


@dataclass
class Incomplete(Exception):
    """A binding whose value was asked for while it was being checked."""

    definition: Definition


@dataclass
class StaticTrap(Exception):
    """An operation that would abort the program, met while compiling. Its
    `id` is the error it is where it is met: `not-comptime`, unless the
    program asks of a type what it lacks."""

    message: str
    id: DiagnosticId = "not-comptime"


@dataclass
class SameFailed(Exception):
    """A comparison that was stuck where its function was checked, and is
    false for these values."""

    node: Same
    env: Env


#
# Builtin types and intrinsic operator tables
#


def builtin_type(name: str) -> PrimValue:
    return PrimValue(TYPE_PRIMITIVES[name], ())


def array_type(element: Value, length: Value) -> PrimValue:
    return PrimValue(TYPE_PRIMITIVES["Arr"], (element, length))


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

# What `include_bytes` gives: a `Span(u8)`.
BYTE_SPAN = PrimValue(TYPE_PRIMITIVES["Span"], (builtin_type("u8"),))


INTRINSIC_BINARY: Mapping[str, vocab.BinaryOperator] = {
    "add": "+",
    "sub": "-",
    "mul": "*",
    "div": "/",
    "rem": "%",
    "bit_and": "&",
    "bit_or": "|",
    "bit_xor": "^",
    "shl": "<<",
    "shr": ">>",
    "eq": "==",
    "lt": "<",
}

INTRINSIC_UNARY: Mapping[str, vocab.UnaryOperator] = {
    "neg": "-",
    "not": "!",
    "bit_not": "~",
}
