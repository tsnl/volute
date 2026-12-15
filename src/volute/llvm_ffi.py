"""Extern C FFI shims, host-ref wrappers, entry runner, `_ffi.c`, and C header emission."""

from dataclasses import dataclass, field

from llvmlite import ir

from . import anf
from .llvm_abi import (
    C_SCALAR_TYPES,
    HOST_REF_HEADER,
    HOST_REF_SIZE,
    I8,
    I64,
    NULL_PTR,
    PTR,
    VOID,
    alloca_opaque,
    byte_gep,
    c_abi_tag,
    c_param_attr,
    c_param_type,
    has_result_drop,
    incompatible_extern,
    memory_scalar,
    validate_link_name,
)
from .llvm_rc import RcEmitter
from .llvm_rt import Runtime

__all__ = ["FfiEmitter"]


#
# Public API
#


@dataclass
class FfiEmitter:
    """Emits extern C shims, `volute_run`, `<entry>_ffi.c`, and `<entry>.h`."""

    rt: Runtime
    rc: RcEmitter
    host_sigs: dict[str, tuple[str, tuple[str, ...]]] = field(default_factory=dict)
    ffi_by_sym: dict[str, str] = field(default_factory=dict)
    ffi_wrappers: list[str] = field(default_factory=list)

    def _register_host_sig(self, sym: str, ext: anf.ExternFunc) -> None:
        ref_result = isinstance(ext.result, anf.ExternRef | anf.ExternOptionRef)
        ret_tag = (
            "host_ref"
            if ref_result
            else c_abi_tag(ext.result)
            if isinstance(ext.result, anf.ExternDirect)
            else "void"
        )
        param_tags: list[str] = []
        if ext.returns_aggregate:
            param_tags.append("ptr")
        for abi in ext.params:
            param_tags.append(
                c_abi_tag(abi) if isinstance(abi, anf.ExternDirect) else "ptr"
            )
        sig = (ret_tag, tuple(param_tags))
        existing = self.host_sigs.get(sym)
        if existing is not None and existing != sig:
            raise incompatible_extern(sym, ext.loc)
        self.host_sigs[sym] = sig

    def emit_extern(self, ext: anf.ExternFunc) -> None:
        sym = validate_link_name(ext)
        self._register_host_sig(sym, ext)
        wrapper = self.rt.funcs[ext.name]
        b = ir.IRBuilder(wrapper.append_basic_block("entry"))
        ref_result = isinstance(ext.result, anf.ExternRef | anf.ExternOptionRef)
        out_arg: ir.Value | None = wrapper.args[0] if ext.returns_aggregate else None
        first = 1 if ext.returns_aggregate else 0
        raw_params = wrapper.args[first : first + len(ext.params)]

        # Allocate host-ref return buffer in entry block for clean SROA.
        tmp = (
            alloca_opaque(b, ir.ArrayType(I8, HOST_REF_SIZE), anf.PTR_SIZE, "host_ref")
            if ref_result
            else None
        )

        c_param_types: list[ir.Type] = []
        c_param_attrs: list[str | None] = []
        c_args: list[ir.Value] = []
        if out_arg is not None:
            c_param_types.append(PTR)
            c_param_attrs.append(None)
            c_args.append(out_arg)

        for abi, arg in zip(ext.params, raw_params, strict=True):
            if isinstance(abi, anf.ExternDirect):
                c_param_types.append(memory_scalar(abi.valtype))
                c_param_attrs.append(c_param_attr(abi.prim))
                c_args.append(b.zext(arg, I8) if abi.valtype == "i1" else arg)
            elif isinstance(abi, anf.ExternRef):
                # `arg` is the stb-style `ptr` pointing directly to `VoluteHostRef`.
                val = b.load(arg, typ=PTR, align=anf.PTR_SIZE)
                c_param_types.append(PTR)
                c_param_attrs.append(None)
                c_args.append(val)
            else:
                # `Option(ExternStruct)` is a nullable `ptr` (`null` = `None`, non-null = `VoluteHostRef *`).
                is_some = b.icmp_unsigned("!=", arg, NULL_PTR)
                some_bb = wrapper.append_basic_block("opt_some")
                merge_bb = wrapper.append_basic_block("opt_merge")
                entry_bb = b.block
                assert entry_bb is not None
                b.cbranch(is_some, some_bb, merge_bb)
                b.position_at_end(some_bb)
                val = b.load(arg, typ=PTR, align=anf.PTR_SIZE)
                b.branch(merge_bb)
                b.position_at_end(merge_bb)
                phi = b.phi(PTR, name="opt_ref")
                phi.add_incoming(NULL_PTR, entry_bb)
                phi.add_incoming(val, some_bb)
                c_param_types.append(PTR)
                c_param_attrs.append(None)
                c_args.append(phi)

        if ref_result:
            assert tmp is not None
            ffi_name = self._add_host_ref_ffi_wrapper(sym, ext.params)
            callee = self.rt.declare_external(
                ffi_name,
                VOID,
                [PTR, *c_param_types],
                ext.loc,
                param_attrs=[None, *c_param_attrs],
            )
            b.call(callee, [tmp, *c_args])
            host_val = b.load(tmp, typ=PTR, align=anf.PTR_SIZE)
            is_null = b.icmp_unsigned("==", host_val, NULL_PTR)
            if isinstance(ext.result, anf.ExternOptionRef):
                null_bb = wrapper.append_basic_block("ret_none")
                some_bb = wrapper.append_basic_block("ret_some")
                b.cbranch(is_null, null_bb, some_bb)
                b.position_at_end(null_bb)
                b.ret(NULL_PTR)
                b.position_at_end(some_bb)
                b.ret(self._alloc_host_ref(b, host_val, tmp))
                return
            trap_bb = wrapper.append_basic_block("null_trap")
            ok_bb = wrapper.append_basic_block("not_null")
            b.cbranch(is_null, trap_bb, ok_bb)
            b.position_at_end(trap_bb)
            b.call(self.rt.linked("llvm.trap"), [])
            b.unreachable()
            b.position_at_end(ok_bb)
            b.ret(self._alloc_host_ref(b, host_val, tmp))
            return

        c_ret = (
            memory_scalar(ext.result.valtype)
            if isinstance(ext.result, anf.ExternDirect)
            else VOID
        )
        callee = self.rt.declare_external(
            sym,
            c_ret,
            c_param_types,
            ext.loc,
            param_attrs=c_param_attrs,
            noreturn=ext.returns_never,
        )
        raw = b.call(callee, c_args)
        if ext.returns_never:
            b.call(self.rt.linked("llvm.trap"), [])
            b.unreachable()
            return
        if isinstance(ext.result, anf.ExternDirect):
            if ext.result.valtype == "i1":
                b.ret(b.icmp_unsigned("!=", raw, I8(0)))
            else:
                b.ret(raw)
        else:
            b.ret_void()

    def _alloc_host_ref(
        self, b: ir.IRBuilder, host_val: ir.Value, tmp: ir.Value
    ) -> ir.Value:
        base = b.call(
            self.rt.linked("volute_alloc"),
            [
                I64(HOST_REF_HEADER + HOST_REF_SIZE),
                I64(anf.PTR_SIZE),
                self.rt.c_string("host_ref"),
            ],
        )
        b.store(I64(1), base, align=anf.PTR_SIZE)
        ctrl = byte_gep(b, base, HOST_REF_HEADER)
        release_fn = b.load(byte_gep(b, tmp, anf.PTR_SIZE), typ=PTR, align=anf.PTR_SIZE)
        b.store(host_val, ctrl, align=anf.PTR_SIZE)
        b.store(release_fn, byte_gep(b, ctrl, anf.PTR_SIZE), align=anf.PTR_SIZE)
        return ctrl

    def _add_host_ref_ffi_wrapper(
        self, sym: str, params: tuple[anf.ExternAbi, ...]
    ) -> str:
        if sym in self.ffi_by_sym:
            return self.ffi_by_sym[sym]
        wrapper_name = f"volute_ffi_{len(self.ffi_wrappers)}"
        self.ffi_by_sym[sym] = wrapper_name
        c_params: list[str] = []
        c_args: list[str] = []
        for i, abi in enumerate(params):
            ty = c_param_type(abi) if isinstance(abi, anf.ExternDirect) else "void *"
            c_params.append(f"{ty} a{i}")
            c_args.append(f"a{i}")
        ext_sig = ", ".join(c_params) if c_params else "void"
        wrap_sig = ", ".join(["VoluteHostRef *out", *c_params])
        call_args = ", ".join(c_args)
        self.ffi_wrappers.append(
            f"extern VoluteHostRef {sym}({ext_sig});\n"
            f"void {wrapper_name}({wrap_sig});\n"
            f"void {wrapper_name}({wrap_sig}) {{\n"
            f"    *out = {sym}({call_args});\n"
            f"}}\n"
        )
        return wrapper_name

    def emit_runner(self, main_fn: anf.Function) -> None:
        runner = ir.Function(self.rt.module, ir.FunctionType(VOID, []), "volute_run")
        b = ir.IRBuilder(runner.append_basic_block("entry"))
        target = self.rt.funcs[main_fn.name]
        if main_fn.ret_slot is not None:
            layout = main_fn.locals[main_fn.ret_slot].layout
            result = alloca_opaque(
                b, ir.ArrayType(I8, max(layout.size, 1)), layout.align, "res"
            )
            b.call(target, [result])
        else:
            result = b.call(target, [])
        if main_fn.returns_never:
            b.unreachable()
            return
        if has_result_drop(main_fn):
            b.call(self._emit_result_drop(main_fn), [result])
        b.ret_void()

    def _emit_result_drop(self, main_fn: anf.Function) -> ir.Function:
        drop = ir.Function(
            self.rt.module,
            ir.FunctionType(VOID, [PTR]),
            f"{self.rt.names[main_fn.name]}_result_drop",
        )
        b = ir.IRBuilder(drop.append_basic_block("entry"))
        if main_fn.ret_slot is None:
            assert main_fn.result_rc is not None
            b.call(self.rc.scalar_drop_fn(main_fn.result_rc), drop.args, cconv="tailcc")
        elif main_fn.result_rc is not None:
            b.call(
                self.rc.rc_helper(main_fn.result_rc, False), drop.args, cconv="tailcc"
            )
        b.ret_void()
        return drop

    def render_ffi(self) -> str:
        parts = ['#include <stdbool.h>\n#include "volute_runtime.h"\n']
        parts.extend(self.ffi_wrappers)
        return "\n".join(parts)

    def render_header(self, main_fn: anf.Function | None) -> str:
        lines = [
            "#ifndef VOLUTE_MAIN_H",
            "#define VOLUTE_MAIN_H",
            "",
            "#include <stdbool.h>",
            "#include <stddef.h>",
            "#include <stdint.h>",
            "",
        ]
        if main_fn is not None:
            name = self.rt.names[main_fn.name]
            if main_fn.ret_slot is not None:
                layout = main_fn.locals[main_fn.ret_slot].layout
                lines.append(
                    f"typedef struct {{ _Alignas({layout.align}) unsigned char bytes[{max(layout.size, 1)}]; }} {name}_result;"
                )
                lines.append(f"void {name}({name}_result *out);")
                result = f"{name}_result *"
            else:
                result = C_SCALAR_TYPES[main_fn.result_scalar]
                lines.append(f"{result} {name}(void);")
            if has_result_drop(main_fn):
                lines.append(f"void {name}_result_drop({result} result);")
            lines.append("void volute_run(void);")
        lines.append("size_t volute_report_leaks(void);")
        lines.append("")
        lines.append("#endif")
        lines.append("")
        return "\n".join(lines)
