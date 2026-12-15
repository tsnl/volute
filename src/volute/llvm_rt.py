"""LLVM module state, runtime/intrinsic declarations, constants, and Win64 tail plan."""

import struct
from collections.abc import Sequence
from dataclasses import dataclass, field

from llvmlite import ir

from . import anf
from .llvm_abi import (
    DATA_LAYOUTS,
    F32,
    I1,
    I8,
    I32,
    I64,
    NO_TAIL,
    PTR,
    VOID,
    VoluteFunction,
    agg_param_type,
    byte_gep,
    incompatible_extern,
    llvm_return,
    llvm_scalar,
    stack_padding,
    symbol_names,
    win64_tail_plan,
)
from .source import Loc

__all__ = ["Runtime"]


#
# Public API
#


@dataclass
class Runtime:
    """Owns the `ir.Module`, declared functions, runtime intrinsics, constants,
    and target tail-call metadata."""

    program: anf.Program
    module: ir.Module = field(init=False)
    names: dict[str, str] = field(init=False)
    funcs: dict[str, ir.Function] = field(default_factory=dict)
    extern_decls: dict[str, ir.Function] = field(default_factory=dict)
    constants: dict[tuple[bytes, int], ir.GlobalVariable] = field(default_factory=dict)
    aggregate_results: set[str] = field(default_factory=set)
    extern_names: set[str] = field(default_factory=set)
    never_callees: set[str] = field(default_factory=set)
    calm_callees: set[str] = field(default_factory=set)
    win64_slots: dict[str, int] = field(default_factory=dict)
    win64_pad: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.module = ir.Module(name="volute")
        self.module.triple = self.program.config.triple
        self.module.data_layout = DATA_LAYOUTS[
            (self.program.config.os, self.program.config.arch)
        ]
        self.names = symbol_names(self.program)
        if self.program.config.os == "windows" and self.program.config.arch == "x86_64":
            self.win64_slots, self.win64_pad = win64_tail_plan(self.program)
        for fn in self.program.functions:
            if fn.ret_slot is not None:
                self.aggregate_results.add(fn.name)
            if fn.returns_never:
                self.never_callees.add(fn.name)
            if fn.never_suspends:
                self.calm_callees.add(fn.name)
        for ext in self.program.externs:
            self.extern_names.add(ext.name)
            if ext.returns_aggregate:
                self.aggregate_results.add(ext.name)
            if ext.returns_never:
                self.never_callees.add(ext.name)

    def declare_functions(self) -> None:
        for fn in self.program.functions:
            params: list[ir.Type] = []
            if fn.ret_slot is not None:
                params.append(PTR)
            for pid in fn.param_locals:
                decl = fn.locals[pid]
                params.append(
                    llvm_scalar(decl.layout.scalar)
                    if decl.storage == "scalar"
                    else agg_param_type(decl.layout)
                )
            params.extend([I64] * self.win64_pad.get(fn.name, 0))
            ret = llvm_return(fn.result_scalar)
            if fn.export is None:
                params += stack_padding(params, self.program.config)
            ir_fn = VoluteFunction(
                self.module, ir.FunctionType(ret, params), self.names[fn.name]
            )
            ir_fn.attributes.add("uwtable")
            ir_fn.probe_stack = self.program.config.os != "windows"
            if fn.never_suspends:
                ir_fn.attributes.add("nounwind")
            if fn.returns_never:
                ir_fn.attributes.add("noreturn")
            if fn.export is None:
                ir_fn.linkage = "internal"
                ir_fn.calling_convention = "tailcc"
            elif fn.result_scalar == "i1":
                ir_fn.return_value.add_attribute("zeroext")
            self.funcs[fn.name] = ir_fn

        for ext in self.program.externs:
            params = [PTR] if ext.returns_aggregate else []
            for abi in ext.params:
                params.append(
                    llvm_scalar(abi.valtype)
                    if isinstance(abi, anf.ExternDirect)
                    else PTR
                )
            ret = (
                llvm_scalar(ext.result.valtype)
                if isinstance(ext.result, anf.ExternDirect)
                else PTR
                if isinstance(ext.result, anf.ExternRef | anf.ExternOptionRef)
                else VOID
            )
            ir_fn = ir.Function(
                self.module,
                ir.FunctionType(
                    ret, params + stack_padding(params, self.program.config)
                ),
                self.names[ext.name],
            )
            ir_fn.linkage = "internal"
            ir_fn.calling_convention = "tailcc"
            if ext.returns_never:
                ir_fn.attributes.add("noreturn")
            self.funcs[ext.name] = ir_fn

    def declare_external(
        self,
        name: str,
        ret: ir.Type,
        params: list[ir.Type],
        loc: Loc | None = None,
        *,
        param_attrs: Sequence[str | None] = (),
        nounwind: bool = False,
        noreturn: bool = False,
    ) -> ir.Function:
        ftype = ir.FunctionType(ret, params)
        if name in self.extern_decls:
            existing = self.extern_decls[name]
            if existing.ftype != ftype:
                raise incompatible_extern(name, loc)
            return existing
        fn = ir.Function(self.module, ftype, name)
        for arg, attr in zip(fn.args, param_attrs, strict=False):
            if attr is not None:
                arg.add_attribute(attr)
        if nounwind:
            fn.attributes.add("nounwind")
        if noreturn:
            fn.attributes.add("noreturn")
        self.extern_decls[name] = fn
        return fn

    def trap_fn(self) -> ir.Function:
        return self.declare_external("llvm.trap", VOID, [])

    def memcpy_fn(self) -> ir.Function:
        return self.declare_external("llvm.memcpy.p0.p0.i64", VOID, [PTR, PTR, I64, I1])

    def memmove_fn(self) -> ir.Function:
        return self.declare_external(
            "llvm.memmove.p0.p0.i64", VOID, [PTR, PTR, I64, I1]
        )

    def memset_fn(self) -> ir.Function:
        return self.declare_external("llvm.memset.p0.i64", VOID, [PTR, I8, I64, I1])

    def fptoint_sat_fn(
        self, signed: bool, dst_width: int, src_ty: ir.Type
    ) -> ir.Function:
        kind = "fptosi" if signed else "fptoui"
        src_name = "f32" if src_ty == F32 else "f64"
        return self.declare_external(
            f"llvm.{kind}.sat.i{dst_width}.{src_name}",
            ir.IntType(dst_width),
            [src_ty],
        )

    def volute_alloc_fn(self) -> ir.Function:
        return self.declare_external(
            "volute_alloc", PTR, [I64, I64, PTR], nounwind=True
        )

    def volute_free_fn(self) -> ir.Function:
        return self.declare_external("volute_free", VOID, [PTR], nounwind=True)

    def volute_release_host_ref_fn(self) -> ir.Function:
        return self.declare_external(
            "volute_release_host_ref", VOID, [PTR], nounwind=True
        )

    def personality_symbol(self) -> str:
        return (
            "__gcc_personality_seh0"
            if self.program.config.os == "windows"
            else "__gcc_personality_v0"
        )

    def personality_fn(self) -> ir.Function:
        name = self.personality_symbol()
        if name not in self.extern_decls:
            fn = ir.Function(self.module, ir.FunctionType(I32, [], var_arg=True), name)
            self.extern_decls[name] = fn
        return self.extern_decls[name]

    def volute_fiber_suspend_fn(self) -> ir.Function:
        return self.declare_external("volute_fiber_suspend", VOID, [PTR, PTR, PTR])

    def volute_task_start_fn(self) -> ir.Function:
        return self.declare_external(
            "volute_task_start",
            PTR,
            [PTR, I64, I64, I64, PTR, PTR],
            nounwind=True,
        )

    def volute_task_run_fn(self) -> ir.Function:
        return self.declare_external("volute_task_run", VOID, [PTR])

    def volute_cont_resume_fn(self) -> ir.Function:
        return self.declare_external("volute_cont_resume", VOID, [PTR, PTR, I64, PTR])

    def volute_cont_bind_fn(self) -> ir.Function:
        return self.declare_external(
            "volute_cont_bind",
            PTR,
            [PTR, PTR, I64, I64, PTR],
            nounwind=True,
        )

    def volute_cont_drop_fn(self) -> ir.Function:
        return self.declare_external("volute_cont_drop", VOID, [PTR], nounwind=True)

    def constant(self, data: bytes, align: int) -> ir.GlobalVariable:
        key = (data, align)
        if key not in self.constants:
            arr_ty = ir.ArrayType(I8, len(data))
            gv = ir.GlobalVariable(
                self.module, arr_ty, f"volute_const_{len(self.constants)}"
            )
            gv.linkage = "private"
            gv.global_constant = True
            gv.unnamed_addr = True
            gv.align = align
            gv.initializer = ir.Constant(arr_ty, bytearray(data))
            gv.type = PTR
            self.constants[key] = gv
        return self.constants[key]

    def c_string(self, text: str) -> ir.GlobalVariable:
        return self.constant(text.encode("utf-8") + b"\x00", 1)

    def const_arc(self, b: ir.IRBuilder, content: bytes, box_id: int) -> ir.Value:
        """Return pointer to a static immortal `Arc(T)` payload (`rc = -1` in rodata)."""
        desc = self.program.boxes[box_id]
        pad = b"\x00" * (desc.header - anf.PTR_SIZE)
        raw = pad + struct.pack("<q", -1) + content
        gv = self.constant(raw, desc.header)
        return byte_gep(b, gv, desc.header)

    def internal_fn(
        self,
        name: str,
        params: list[ir.Type],
        *,
        tailcc: bool = True,
        nounwind: bool = True,
    ) -> ir.Function:
        """A function the module keeps to itself, which returns nothing and can
        be unwound through."""
        fn = ir.Function(self.module, ir.FunctionType(VOID, params), name)
        fn.linkage = "internal"
        fn.attributes.add("uwtable")
        if nounwind:
            fn.attributes.add("nounwind")
        if tailcc:
            fn.calling_convention = "tailcc"
        return fn

    def pad_win64_args(self, callee: str, values: list[ir.Value]) -> None:
        pad = self.win64_pad.get(callee, 0)
        if pad:
            values.extend([I64(0)] * pad)

    def can_musttail(self, caller: str, callee: str) -> bool:
        if not self.win64_slots:
            return True
        return max(4, self.win64_slots[callee]) <= max(4, self.win64_slots[caller])

    def non_tail_marker(self, callee: str) -> bool | str:
        return NO_TAIL if self.win64_slots.get(callee, 0) > 4 else False
