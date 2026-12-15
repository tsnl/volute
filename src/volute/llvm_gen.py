"""LLVM IR backend (`anf.Program -> LLVM IR + FFI C wrapper + C header`).

Emits opaque-pointer LLVM IR (`.ll`) with `tailcc` for internal Volute
functions, `musttail call tailcc` for guaranteed arbitrary-signature TCO and
constant-stack drops, stb-style Perceus `Arc(T)` / `Span(T)` / `VoluteHostRef`
layouts, COW `span.set`, and `ccc` + `<entry>_ffi.c` for C FFI.
"""

from . import anf
from .llvm import Unit
from .llvm_ffi import FfiEmitter
from .llvm_fn import emit_function
from .llvm_rc import RcEmitter
from .llvm_rt import Runtime

__all__ = ["emit"]


#
# Public API
#


def emit(program: anf.Program) -> Unit:
    """Emit LLVM IR, C FFI wrappers, and a public C header for `program`."""
    rt = Runtime(program)
    rc = RcEmitter(rt)
    ffi = FfiEmitter(rt, rc)
    rt.declare_functions()
    for ext in program.externs:
        ffi.emit_extern(ext)
    for fn in program.functions:
        emit_function(rt, rc, fn, rt.funcs[fn.name])
    main_fn = next((f for f in program.functions if f.export == "main"), None)
    if main_fn is not None:
        ffi.emit_runner(main_fn)
    return Unit(
        ir=str(rt.module),
        ffi=ffi.render_ffi(),
        header=ffi.render_header(main_fn),
    )
