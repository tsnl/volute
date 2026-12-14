"""Structured user-facing errors; presentation belongs to the CLI."""

from dataclasses import dataclass
from typing import Literal

from .source import Loc

__all__ = [
    "CompilerError",
    "DiagnosticId",
    "InternalError",
    "UserError",
]


#
# Public API
#


class CompilerError(Exception):
    """Base exception for all Volute compiler errors."""


@dataclass
class UserError(CompilerError):
    """A located error, identified by a stable ID that tests and tools match on."""

    loc: Loc
    id: DiagnosticId
    message: str


@dataclass
class InternalError(CompilerError):
    """An internal compiler invariant violation (bug in the compiler)."""

    message: str
    loc: Loc | None = None


#
# Diagnostic IDs
#


type DiagnosticId = Literal[
    "argument-count",
    "array-too-long",
    "bound-cycle",
    "cannot-infer",
    "comptime-cycle",
    "duplicate-name",
    "effect-in-pure",
    "extern-signature",
    "extern-struct-construction",
    "field-mismatch",
    "include-failed",
    "infinite-size",
    "intrinsic-outside-stdlib",
    "invalid-cfg",
    "invalid-conversion",
    "invalid-entry",
    "invalid-escape",
    "invalid-format",
    "invalid-syntax",
    "literal-out-of-range",
    "missing-annotation",
    "missing-case",
    "missing-field",
    "missing-implementation",
    "missing-module",
    "missing-symbol",
    "non-exhaustive-match",
    "not-a-struct",
    "not-an-enum",
    "not-comptime",
    "not-derivable",
    "orphan-impl",
    "overlapping-impls",
    "pattern-mismatch",
    "signature-mismatch",
    "specialization-limit",
    "type-mismatch",
    "unreachable-arm",
]
