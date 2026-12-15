"""Syntax tree nodes for Volute.

A file is a list of bindings, and everything else is an expression: a
function, a function type, a struct and an enum are all values. `parser.py`
desugars blocks, `x:f(a)` calls and `derive` while it builds this tree.
Formatting works directly from the Tree-sitter CST (`formatter.py`), so
nothing here carries comments or formatting metadata.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from . import vocab
from .source import Loc

__all__ = [
    "ArrayExpr",
    "AwaitExpr",
    "BinaryExpr",
    "BindPattern",
    "Binding",
    "CallExpr",
    "CaseDecl",
    "CfgPredicate",
    "ConstructionExpr",
    "DataPattern",
    "EnumExpr",
    "Export",
    "ExprNode",
    "ExternExpr",
    "ExternStructExpr",
    "FieldDecl",
    "FieldExpr",
    "FieldInit",
    "FieldPattern",
    "File",
    "FmtExpr",
    "IfExpr",
    "Import",
    "IncludeBytesExpr",
    "IncludeStrExpr",
    "IndexExpr",
    "LambdaExpr",
    "LetExpr",
    "LiteralExpr",
    "LiteralPattern",
    "LiteralValue",
    "MatchArm",
    "MatchExpr",
    "NameExpr",
    "Param",
    "PatternNode",
    "PiExpr",
    "Program",
    "StructExpr",
    "UnaryExpr",
    "WildcardPattern",
]


#
# Public API
#


@dataclass(frozen=True)
class Program:
    """An entire parsed, cfg-filtered project: prelude, entry module, and
    active transitive imports."""

    entry: str
    modules: Mapping[str, File]
    config: vocab.BuildConfig


#
# Source file
#


@dataclass(frozen=True, kw_only=True)
class File:
    loc: Loc
    export: Export | None = None
    imports: tuple[Import, ...] = ()
    bindings: tuple[Binding, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Export:
    loc: Loc
    names: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class CfgPredicate:
    loc: Loc
    key: str
    value: str


@dataclass(frozen=True, kw_only=True)
class Import:
    """The names brought in from a module, or the module itself under its
    last name when `names` is `None`."""

    loc: Loc
    module: str
    names: tuple[str, ...] | None = None
    cfgs: tuple[CfgPredicate, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Binding:
    """`name = value;`, or an instance: `impl name = value;`, `impl _ = value;`."""

    loc: Loc
    name: str | None
    value: ExprNode
    is_impl: bool = False
    cfgs: tuple[CfgPredicate, ...] = ()


#
# Expressions
#


type LiteralValue = bool | int | float | str | None


@dataclass(frozen=True, kw_only=True)
class LiteralExpr:
    loc: Loc
    value: LiteralValue


@dataclass(frozen=True, kw_only=True)
class NameExpr:
    loc: Loc
    name: str


@dataclass(frozen=True, kw_only=True)
class Param:
    """A parameter of a function or of a function type. Its name is `None`
    for `_` or an unnamed `{Type}` implicit, and its type is `None` where the
    function's expected type gives it."""

    loc: Loc
    name: str | None
    type: ExprNode | None = None


@dataclass(frozen=True, kw_only=True)
class LambdaExpr:
    """`lambda [square] (round) {curly} Result => body`. `curly` is `None` when no
    curly pack is written, so an expected `Pi` type may supply its context.
    `self_name` is the name the body calls it by: a function defined in a
    block, as `f (x: i32) i32 = ...;`, sees itself."""

    loc: Loc
    square: tuple[Param, ...] = ()
    round: tuple[Param, ...] | None = ()
    curly: tuple[Param, ...] | None = None
    result: ExprNode | None = None
    body: ExprNode
    self_name: str | None = None


@dataclass(frozen=True, kw_only=True)
class PiExpr:
    """`Pi [square] (round) {curly} Result`."""

    loc: Loc
    square: tuple[Param, ...] = ()
    round: tuple[Param, ...] | None = ()
    curly: tuple[Param, ...] = ()
    result: ExprNode


@dataclass(frozen=True, kw_only=True)
class CallExpr:
    loc: Loc
    function: ExprNode
    arguments: tuple[ExprNode, ...] = ()


@dataclass(frozen=True, kw_only=True)
class FieldExpr:
    loc: Loc
    receiver: ExprNode
    member: str


@dataclass(frozen=True, kw_only=True)
class IndexExpr:
    loc: Loc
    receiver: ExprNode
    index: ExprNode


@dataclass(frozen=True, kw_only=True)
class ConstructionExpr:
    """A struct, or a case of an enum when `type` is `Enum.Case`."""

    loc: Loc
    type: ExprNode
    fields: tuple[FieldInit, ...] = ()


@dataclass(frozen=True, kw_only=True)
class FieldInit:
    loc: Loc
    name: str
    value: ExprNode


@dataclass(frozen=True, kw_only=True)
class StructExpr:
    loc: Loc
    fields: tuple[FieldDecl, ...] = ()


@dataclass(frozen=True, kw_only=True)
class EnumExpr:
    loc: Loc
    cases: tuple[CaseDecl, ...] = ()


@dataclass(frozen=True, kw_only=True)
class CaseDecl:
    loc: Loc
    name: str
    fields: tuple[FieldDecl, ...] = ()


@dataclass(frozen=True, kw_only=True)
class FieldDecl:
    loc: Loc
    name: str
    type: ExprNode
    is_impl: bool = False


@dataclass(frozen=True, kw_only=True)
class ExternStructExpr:
    loc: Loc


@dataclass(frozen=True, kw_only=True)
class ExternExpr:
    """A function supplied by the host, or by the compiler when `is_intrinsic`."""

    loc: Loc
    type: ExprNode
    link_name: str
    is_intrinsic: bool = False


@dataclass(frozen=True, kw_only=True)
class IfExpr:
    loc: Loc
    condition: ExprNode
    consequence: ExprNode
    alternative: ExprNode


@dataclass(frozen=True, kw_only=True)
class MatchExpr:
    loc: Loc
    subject: ExprNode
    arms: tuple[MatchArm, ...]


@dataclass(frozen=True, kw_only=True)
class MatchArm:
    loc: Loc
    pattern: PatternNode
    body: ExprNode


@dataclass(frozen=True, kw_only=True)
class LetExpr:
    """`name = value; body`. A `name` of `None` discards the value."""

    loc: Loc
    name: str | None
    value: ExprNode
    body: ExprNode
    is_impl: bool = False


@dataclass(frozen=True, kw_only=True)
class ArrayExpr:
    loc: Loc
    elements: tuple[ExprNode, ...] = ()


@dataclass(frozen=True, kw_only=True)
class UnaryExpr:
    loc: Loc
    operator: vocab.UnaryOperator
    operand: ExprNode


@dataclass(frozen=True, kw_only=True)
class BinaryExpr:
    loc: Loc
    operator: vocab.ExprBinaryOperator
    left: ExprNode
    right: ExprNode


@dataclass(frozen=True, kw_only=True)
class AwaitExpr:
    loc: Loc
    call: CallExpr


@dataclass(frozen=True, kw_only=True)
class FmtExpr:
    """`pieces` are the format's text around its holes, one more than `arguments`."""

    loc: Loc
    pieces: tuple[str, ...]
    arguments: tuple[ExprNode, ...] = ()


@dataclass(frozen=True, kw_only=True)
class IncludeStrExpr:
    loc: Loc
    path: str
    text: str | None = None


@dataclass(frozen=True, kw_only=True)
class IncludeBytesExpr:
    loc: Loc
    path: str
    data: bytes | None = None


type ExprNode = (
    LiteralExpr
    | NameExpr
    | LambdaExpr
    | PiExpr
    | CallExpr
    | FieldExpr
    | IndexExpr
    | ConstructionExpr
    | StructExpr
    | EnumExpr
    | ExternStructExpr
    | ExternExpr
    | IfExpr
    | MatchExpr
    | LetExpr
    | ArrayExpr
    | UnaryExpr
    | BinaryExpr
    | AwaitExpr
    | FmtExpr
    | IncludeStrExpr
    | IncludeBytesExpr
)


#
# Patterns
#


@dataclass(frozen=True, kw_only=True)
class WildcardPattern:
    loc: Loc


@dataclass(frozen=True, kw_only=True)
class BindPattern:
    loc: Loc
    name: str


@dataclass(frozen=True, kw_only=True)
class LiteralPattern:
    loc: Loc
    value: LiteralValue


@dataclass(frozen=True, kw_only=True)
class DataPattern:
    """A struct, or a case of an enum when `type` is `Enum.Case`. Without
    braces `fields` is `None`, which only a case may be."""

    loc: Loc
    type: ExprNode
    fields: tuple[FieldPattern, ...] | None = None


@dataclass(frozen=True, kw_only=True)
class FieldPattern:
    loc: Loc
    name: str
    pattern: PatternNode


type PatternNode = WildcardPattern | BindPattern | LiteralPattern | DataPattern
