"""LLVM module state, runtime/intrinsic declarations, constants, and Win64 tail plan."""

import struct
from collections.abc import Sequence
from dataclasses import dataclass, field

from llvmlite import ir

from . import anf
from .llvm_abi import (
    DATA_LAYOUTS,
    I8,
    I32,
    I64,
    LINKED,
    MUST_TAIL,
    PTR,
    VOID,
    Callee,
    VoluteFunction,
    byte_gep,
    emit_call,
    function_attributes,
    incompatible_extern,
    llvm_return,
    llvm_scalar,
    param_types,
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
    callees: dict[str, Callee] = field(init=False)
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
        self.callees = {
            callee.name: callee
            for callee in (*self.program.functions, *self.program.externs)
        }

    def declare_functions(self) -> None:
        for fn in self.program.functions:
            params = param_types(fn) + [I64] * self.win64_pad.get(fn.name, 0)
            ret = llvm_return(fn.result_scalar)
            if fn.export is None:
                params += stack_padding(params, self.program.config)
            ir_fn = self.define(ir.FunctionType(ret, params), self.names[fn.name])
            ir_fn.attributes.add("uwtable")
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
            params: list[ir.Type] = [PTR] if ext.returns_aggregate else []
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
                if isinstance(ext.result, anf.ExternRef)
                else VOID
            )
            ir_fn = self.define(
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

    def define(self, ftype: ir.FunctionType, name: str) -> VoluteFunction:
        """A function that the module defines, saying what the target asks."""
        fn = VoluteFunction(self.module, ftype, name)
        fn.target_attributes = function_attributes(self.program.config)
        return fn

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

    def linked(self, name: str) -> ir.Function:
        ret, params, nounwind = LINKED[name]
        return self.declare_external(name, ret, list(params), nounwind=nounwind)

    def fptoint_sat_fn(
        self, signed: bool, src: anf.ValType | None, dst: anf.ValType | None
    ) -> ir.Function:
        """LLVM's saturating conversion from the float `src` to the integer
        `dst`, whose names are the scalars' own."""
        kind = "fptosi" if signed else "fptoui"
        result, operand = llvm_scalar(dst), llvm_scalar(src)
        return self.declare_external(f"llvm.{kind}.sat.{dst}.{src}", result, [operand])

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

    def call(
        self, b: ir.IRBuilder, callee: str, values: list[ir.Value]
    ) -> ir.CallInstr:
        """A call of `callee` that its caller goes on after."""
        return emit_call(b, self.funcs[callee], values)

    def tail_call(
        self, b: ir.IRBuilder, caller: str, callee: str, values: list[ir.Value]
    ) -> ir.CallInstr:
        """A call of `callee` that is the last thing `caller` does: one in
        constant stack, but on Win64 where `callee` takes more of it."""
        fits = not self.win64_slots or (
            max(4, self.win64_slots[callee]) <= max(4, self.win64_slots[caller])
        )
        return emit_call(
            b, self.funcs[callee], values, tail=MUST_TAIL if fits else False
        )
