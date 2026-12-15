"""Compiled LLVM output unit (`llvm.Unit`)."""

from dataclasses import dataclass

__all__ = ["Unit"]


#
# Public API
#


@dataclass(frozen=True)
class Unit:
    """Emitted LLVM IR (`.ll`), C FFI wrappers (`_ffi.c`), and C header (`.h`)."""

    ir: str
    ffi: str
    header: str
