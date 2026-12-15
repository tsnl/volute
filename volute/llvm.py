"""LLVM IR backend (`mir.Program -> LLVM IR + FFI C wrapper + C header`).

Emits opaque-pointer LLVM IR (`.ll`) with `tailcc` for internal Volute
functions, `musttail call tailcc` for guaranteed arbitrary-signature TCO and
constant-stack drops, stb-style Perceus `Arc(T)` / `Span(T)` / `VoluteHostRef`
layouts, COW `span.set`, and `ccc` + `<entry>_ffi.c` for C FFI.
"""

import re
import struct
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from llvmlite import ir

from . import mir, vocab
from .excepts import InternalError, UserError
from .source import Loc

__all__ = ["Unit", "emit"]


#
# Public API
#


@dataclass(frozen=True)
class Unit:
    """Emitted LLVM IR (`.ll`), C FFI wrappers (`_ffi.c`), and C header (`.h`)."""

    ir: str
    ffi: str
    header: str


def emit(program: mir.Program) -> Unit:
    """Emit LLVM IR, C FFI wrappers, and a public C header for `program`."""
    return Emitter(program).emit()


#
# LLVM primitive types and tables
#


I1 = ir.IntType(1)
I8 = ir.IntType(8)
I16 = ir.IntType(16)
I32 = ir.IntType(32)
I64 = ir.IntType(64)
I128 = ir.IntType(128)
F32 = ir.FloatType()
F64 = ir.DoubleType()
VOID = ir.VoidType()
PTR = ir.PointerType()
NULL_PTR = ir.Constant(PTR, None)

SCALAR_LAYOUT: Mapping[mir.ValType, tuple[ir.Type, int]] = {
    "i1": (I1, 1),
    "i8": (I8, 1),
    "i16": (I16, 2),
    "i32": (I32, 4),
    "i64": (I64, 8),
    "f32": (F32, 4),
    "f64": (F64, 8),
    "ptr": (PTR, mir.PTR_SIZE),
}

MEM_TYPES: Mapping[vocab.PrimitiveType, tuple[ir.Type, int]] = {
    "bool": (I8, 1),
    "i8": (I8, 1),
    "u8": (I8, 1),
    "i16": (I16, 2),
    "u16": (I16, 2),
    "i32": (I32, 4),
    "u32": (I32, 4),
    "i64": (I64, 8),
    "u64": (I64, 8),
    "usize": (I64, 8),
    "f32": (F32, 4),
    "f64": (F64, 8),
}

C_SCALAR_TYPES: Mapping[mir.ValType | None, str] = {
    None: "void",
    "i1": "bool",
    "i8": "uint8_t",
    "i16": "uint16_t",
    "i32": "uint32_t",
    "i64": "uint64_t",
    "f32": "float",
    "f64": "double",
    "ptr": "void *",
}

C_PRIM_TYPES: Mapping[vocab.PrimitiveType, str] = {
    "bool": "bool",
    "i8": "int8_t",
    "u8": "uint8_t",
    "i16": "int16_t",
    "u16": "uint16_t",
    "i32": "int32_t",
    "u32": "uint32_t",
    "i64": "int64_t",
    "u64": "uint64_t",
    "usize": "size_t",
    "f32": "float",
    "f64": "double",
}

DATA_LAYOUTS: Mapping[tuple[vocab.Os, vocab.Arch], str] = {
    (
        "linux",
        "x86_64",
    ): "e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128",
    ("linux", "aarch64"): "e-m:e-i8:8:32-i16:16:32-i64:64-i128:128-n32:64-S128",
    ("macos", "aarch64"): "e-m:o-i64:64-i128:128-n32:64-S128",
    (
        "windows",
        "x86_64",
    ): "e-m:w-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128",
    ("windows", "aarch64"): "e-m:w-p:64:64-i32:32-i64:64-i128:128-n32:64-S128",
}

C_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

C_KEYWORDS: frozenset[str] = frozenset(
    (
        "auto",
        "break",
        "case",
        "char",
        "const",
        "continue",
        "default",
        "do",
        "double",
        "else",
        "enum",
        "extern",
        "float",
        "for",
        "goto",
        "if",
        "inline",
        "int",
        "long",
        "register",
        "restrict",
        "return",
        "short",
        "signed",
        "sizeof",
        "static",
        "struct",
        "switch",
        "typedef",
        "union",
        "unsigned",
        "void",
        "volatile",
        "while",
        "_Alignas",
        "_Alignof",
        "_Atomic",
        "_Bool",
        "_Complex",
        "_Generic",
        "_Imaginary",
        "_Noreturn",
        "_Static_assert",
        "_Thread_local",
    )
)

RESERVED_LINK_NAMES: frozenset[str] = frozenset(
    (
        "main",
        "volute_main",
        "volute_main_result_drop",
        "volute_run",
        "volute_alloc",
        "volute_free",
        "volute_release_host_ref",
        "volute_report_leaks",
        "volute_fiber_suspend",
        "volute_task_start",
        "volute_task_run",
        "volute_cont_resume",
        "volute_cont_bind",
        "volute_cont_drop",
        "VoluteHostRef",
        "VoluteSpan",
        "__gcc_personality_v0",
        "__gcc_personality_seh0",
    )
)

RESERVED_LINK_PREFIXES: tuple[str, ...] = (
    "volute_ffi_",
    "volute_const_",
    "volute_retain_",
    "volute_drop_",
    "volute_ext_",
    "volute_c_drop_",
    "volute_task_entry_",
    "volute_await_thunk_",
)

HOST_REF_SIZE = mir.PTR_SIZE * 2
HOST_REF_HEADER = mir.PTR_SIZE
LP_TY = ir.LiteralStructType([PTR, I32])

# LLVM refuses a `musttail` call it cannot make in constant stack, where a
# `tail` call quietly becomes an ordinary one.
MUST_TAIL = "musttail"
NO_TAIL = "notail"


class VoluteFunction(ir.Function):
    """`ir.Function` subclass emitting stack-probe and personality attributes."""

    personality: str | None = None
    probe_stack: bool = False

    def descr_prototype(self, buf: list[str]) -> None:
        super().descr_prototype(buf)
        if not self.blocks:
            return
        extra = ""
        if self.probe_stack:
            extra += ' "probe-stack"="inline-asm"'
        if self.personality:
            extra += f' personality ptr @"{self.personality}"'
        if extra:
            buf[-1] = buf[-1].rstrip("\n") + extra + "\n"


#
# Module emission
#


@dataclass
class Emitter:
    program: mir.Program
    module: ir.Module = field(init=False)
    names: dict[str, str] = field(init=False)
    funcs: dict[str, ir.Function] = field(default_factory=dict)
    extern_decls: dict[str, ir.Function] = field(default_factory=dict)
    host_sigs: dict[str, tuple[str, tuple[str, ...]]] = field(default_factory=dict)
    ffi_by_sym: dict[str, str] = field(default_factory=dict)
    constants: dict[tuple[bytes, int], ir.GlobalVariable] = field(default_factory=dict)
    rc_helpers: dict[tuple[mir.RcPlan, bool], ir.Function] = field(default_factory=dict)
    arc_drop_fns: dict[int, ir.Function] = field(default_factory=dict)
    span_drop_fns: dict[int, ir.Function] = field(default_factory=dict)
    reuse_drop_fns: dict[int, ir.Function] = field(default_factory=dict)
    host_ref_drop_fn: ir.Function | None = None
    cont_drop_fn: ir.Function | None = None
    c_drop_thunks: dict[mir.RcPlan, ir.Function] = field(default_factory=dict)
    task_entry_thunks: dict[tuple[str, mir.Layout], ir.Function] = field(
        default_factory=dict
    )
    await_thunks: dict[tuple[str, tuple[mir.Layout, ...]], ir.Function] = field(
        default_factory=dict
    )
    ffi_wrappers: list[str] = field(default_factory=list)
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

    def emit(self) -> Unit:
        self._declare_functions()
        for ext in self.program.externs:
            self._emit_extern(ext)
        for fn in self.program.functions:
            FunctionEmitter(self, fn, self.funcs[fn.name]).emit()
        main_fn = next((f for f in self.program.functions if f.export == "main"), None)
        if main_fn is not None:
            self._emit_runner(main_fn)
        return Unit(
            ir=str(self.module),
            ffi=self._render_ffi(),
            header=self._render_header(main_fn),
        )

    def _declare_functions(self) -> None:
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
                    if isinstance(abi, mir.ExternDirect)
                    else PTR
                )
            ret = (
                llvm_scalar(ext.result.valtype)
                if isinstance(ext.result, mir.ExternDirect)
                else PTR
                if isinstance(ext.result, mir.ExternRef | mir.ExternOptionRef)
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
        pad = b"\x00" * (desc.header - mir.PTR_SIZE)
        raw = pad + struct.pack("<q", -1) + content
        gv = self.constant(raw, desc.header)
        return byte_gep(b, gv, desc.header)

    #
    # Perceus retain and static constant-stack drop helpers
    #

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

    def scalar_drop_fn(self, plan: mir.RcPlan) -> ir.Function:
        """The function that drops what a pointer counted by `plan` refers to."""
        match plan:
            case mir.RcArc(box_id=bid):
                return self.drop_arc_fn(bid)
            case mir.RcHostRef():
                return self.drop_host_ref_fn()
            case mir.RcCont():
                return self.drop_cont_fn()
            case mir.RcReuse(box_id=bid):
                return self.drop_reuse_fn(bid)
            case _:
                raise AssertionError(f"unexpected scalar RcPlan {plan!r}")

    def drop_arc_fn(self, box_id: int) -> ir.Function:
        if box_id in self.arc_drop_fns:
            return self.arc_drop_fns[box_id]
        desc = self.program.boxes[box_id]
        fn = self.internal_fn(f"volute_drop_arc_{box_id}", [PTR])
        self.arc_drop_fns[box_id] = fn

        b = ir.IRBuilder(fn.append_basic_block("entry"))
        payload_ptr = fn.args[0]
        check_bb = fn.append_basic_block("check")
        done_bb = fn.append_basic_block("done")
        b.cbranch(b.icmp_unsigned("!=", payload_ptr, NULL_PTR), check_bb, done_bb)

        b.position_at_end(check_bb)
        rc_ptr = byte_gep(b, payload_ptr, -mir.PTR_SIZE)
        rc = b.load_atomic(rc_ptr, "monotonic", mir.PTR_SIZE, typ=I64)
        free_bb = fn.append_basic_block("free")
        not_one_bb = fn.append_basic_block("not_one")
        dec_bb = fn.append_basic_block("dec")
        b.cbranch(b.icmp_unsigned("==", rc, I64(1)), free_bb, not_one_bb)

        b.position_at_end(not_one_bb)
        b.cbranch(b.icmp_signed(">", rc, I64(1)), dec_bb, done_bb)

        b.position_at_end(dec_bb)
        old = b.atomic_rmw("sub", rc_ptr, I64(1), "release")
        b.cbranch(b.icmp_unsigned("==", old, I64(1)), free_bb, done_bb)

        b.position_at_end(done_bb)
        b.ret_void()

        b.position_at_end(free_bb)
        b.fence("acquire")
        base = byte_gep(b, payload_ptr, -desc.header)
        self._emit_drop_then_free(fn, b, payload_ptr, desc.payload.rc, base)
        return fn

    def _emit_drop_then_free(
        self,
        fn: ir.Function,
        b: ir.IRBuilder,
        slot: ir.Value,
        plan: mir.RcPlan | None,
        base: ir.Value,
    ) -> None:
        """Drop `slot` and free `base`, tail-calling the drop of a trailing `Arc(U)`."""
        match plan:
            case None:
                b.call(self.volute_free_fn(), [base])
                b.ret_void()
            case mir.RcArc(offset=off, box_id=next_id):
                # Load child pointer, free current box FIRST, then tail-call drop!
                nxt = b.load(byte_gep(b, slot, off), typ=PTR, align=mir.PTR_SIZE)
                b.call(self.volute_free_fn(), [base])
                b.call(self.drop_arc_fn(next_id), [nxt], cconv="tailcc", tail=MUST_TAIL)
                b.ret_void()
            case mir.RcFields(fields=fields):
                tail_idx = self._pick_tail_drop_field(fields)
                for idx, (off, child) in enumerate(fields):
                    if idx != tail_idx:
                        b.call(
                            self.rc_helper(child, False),
                            [byte_gep(b, slot, off)],
                            cconv="tailcc",
                        )
                last_off, last_child = fields[tail_idx]
                self._emit_drop_then_free(
                    fn, b, byte_gep(b, slot, last_off), last_child, base
                )
            case mir.RcCases(cases=cases):
                tag = b.load(slot, typ=I32, align=4)
                default_bb = fn.append_basic_block("drop_default")
                sw = b.switch(tag, default_bb)
                for case_tag, child in cases:
                    case_bb = fn.append_basic_block(f"drop_case_{case_tag}")
                    sw.add_case(I32(case_tag), case_bb)
                    b.position_at_end(case_bb)
                    self._emit_drop_then_free(fn, b, slot, child, base)
                b.position_at_end(default_bb)
                b.call(self.volute_free_fn(), [base])
                b.ret_void()
            case _:
                b.call(self.rc_helper(plan, False), [slot], cconv="tailcc")
                b.call(self.volute_free_fn(), [base])
                b.ret_void()

    def _pick_tail_drop_field(self, fields: tuple[tuple[int, mir.RcPlan], ...]) -> int:
        """Pick the last `RcArc` field with no side-effecting drop after it, else the last field."""
        for idx in range(len(fields) - 1, -1, -1):
            child = fields[idx][1]
            if isinstance(child, mir.RcArc):
                return idx
            if self._has_side_effect_drop(child, set()):
                break
        return len(fields) - 1

    def _has_side_effect_drop(
        self, plan: mir.RcPlan | None, seen: set[tuple[str, int]]
    ) -> bool:
        match plan:
            case None:
                return False
            case mir.RcHostRef() | mir.RcCont() | mir.RcReuse():
                return True
            case mir.RcArc(box_id=bid):
                key = ("arc", bid)
                if key in seen:
                    return False
                seen.add(key)
                return self._has_side_effect_drop(
                    self.program.boxes[bid].payload.rc, seen
                )
            case mir.RcSpan(span_id=sid):
                key = ("span", sid)
                if key in seen:
                    return False
                seen.add(key)
                return self._has_side_effect_drop(
                    self.program.span_bufs[sid].element.rc, seen
                )
            case mir.RcFields(fields=fields):
                return any(self._has_side_effect_drop(c, seen) for _, c in fields)
            case mir.RcArray(element=elem):
                return self._has_side_effect_drop(elem, seen)
            case mir.RcCases(cases=cases):
                return any(self._has_side_effect_drop(c, seen) for _, c in cases)

    def drop_span_fn(self, span_id: int) -> ir.Function:
        if span_id in self.span_drop_fns:
            return self.span_drop_fns[span_id]
        desc = self.program.span_bufs[span_id]
        fn = self.internal_fn(f"volute_drop_span_{span_id}", [PTR])
        self.span_drop_fns[span_id] = fn

        b = ir.IRBuilder(fn.append_basic_block("entry"))
        box = fn.args[0]
        is_null = b.icmp_unsigned("==", box, NULL_PTR)
        done_bb = fn.append_basic_block("done")
        dec_bb = fn.append_basic_block("dec")
        b.cbranch(is_null, done_bb, dec_bb)

        b.position_at_end(done_bb)
        b.ret_void()

        b.position_at_end(dec_bb)
        rc_ptr = byte_gep(b, box, -mir.PTR_SIZE)
        old = b.atomic_rmw("sub", rc_ptr, I64(1), "release")
        free_bb = fn.append_basic_block("free")
        b.cbranch(b.icmp_unsigned("==", old, I64(1)), free_bb, done_bb)

        b.position_at_end(free_bb)
        b.fence("acquire")
        if desc.element.rc is not None and desc.element.size > 0:
            elem_drop = self.rc_helper(desc.element.rc, False)
            backing_len = b.load(
                byte_gep(b, box, -(mir.PTR_SIZE * 2)), typ=I64, align=mir.PTR_SIZE
            )
            emit_counted_loop(
                fn,
                b,
                backing_len,
                lambda index: b.call(
                    elem_drop,
                    [element_ptr(b, box, index, desc.element.size)],
                    cconv="tailcc",
                ),
            )
        base = byte_gep(b, box, -desc.header)
        b.call(self.volute_free_fn(), [base])
        b.ret_void()
        return fn

    def _stb_drop_fn(self, name: str, release_fn: ir.Function) -> ir.Function:
        fn = self.internal_fn(name, [PTR])
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        ctrl = fn.args[0]
        check_bb = fn.append_basic_block("check")
        free_bb = fn.append_basic_block("free")
        done_bb = fn.append_basic_block("done")
        b.cbranch(b.icmp_unsigned("!=", ctrl, NULL_PTR), check_bb, done_bb)

        b.position_at_end(check_bb)
        rc_ptr = byte_gep(b, ctrl, -HOST_REF_HEADER)
        old = b.atomic_rmw("sub", rc_ptr, I64(1), "release")
        b.cbranch(b.icmp_unsigned("==", old, I64(1)), free_bb, done_bb)

        b.position_at_end(done_bb)
        b.ret_void()

        b.position_at_end(free_bb)
        b.fence("acquire")
        b.call(release_fn, [ctrl])
        b.call(self.volute_free_fn(), [byte_gep(b, ctrl, -HOST_REF_HEADER)])
        b.ret_void()
        return fn

    def drop_host_ref_fn(self) -> ir.Function:
        if self.host_ref_drop_fn is None:
            self.host_ref_drop_fn = self._stb_drop_fn(
                "volute_drop_host_ref", self.volute_release_host_ref_fn()
            )
        return self.host_ref_drop_fn

    def drop_cont_fn(self) -> ir.Function:
        if self.cont_drop_fn is None:
            self.cont_drop_fn = self._stb_drop_fn(
                "volute_drop_cont", self.volute_cont_drop_fn()
            )
        return self.cont_drop_fn

    def drop_reuse_fn(self, box_id: int) -> ir.Function:
        header = self.program.boxes[box_id].header
        if header in self.reuse_drop_fns:
            return self.reuse_drop_fns[header]
        fn = self.internal_fn(f"volute_drop_reuse_{header}", [PTR])
        self.reuse_drop_fns[header] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        tok = fn.args[0]
        free_bb = fn.append_basic_block("free")
        done_bb = fn.append_basic_block("done")
        b.cbranch(b.icmp_unsigned("!=", tok, NULL_PTR), free_bb, done_bb)
        b.position_at_end(free_bb)
        b.call(self.volute_free_fn(), [byte_gep(b, tok, -header)])
        b.branch(done_bb)
        b.position_at_end(done_bb)
        b.ret_void()
        return fn

    def c_drop_thunk(self, plan: mir.RcPlan) -> ir.Function:
        """C-ABI (`ccc`) wrapper around a `tailcc` drop helper for fiber runtime cleanup."""
        if plan in self.c_drop_thunks:
            return self.c_drop_thunks[plan]
        name = f"volute_c_drop_{len(self.c_drop_thunks)}"
        fn = self.internal_fn(name, [PTR], tailcc=False)
        self.c_drop_thunks[plan] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        b.call(self.rc_helper(plan, False), [fn.args[0]], cconv="tailcc")
        b.ret_void()
        return fn

    def task_entry_thunk(self, entry_fn: str, body_layout: mir.Layout) -> ir.Function:
        """C-ABI (`ccc`) wrapper that loads `body` from `ptr` and invokes `entry_fn(body)`."""
        key = (entry_fn, body_layout)
        if key in self.task_entry_thunks:
            return self.task_entry_thunks[key]
        name = f"volute_task_entry_{len(self.task_entry_thunks)}"
        fn = self.internal_fn(name, [PTR], tailcc=False, nounwind=False)
        self.task_entry_thunks[key] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        target = self.funcs[entry_fn]
        cconv = target.calling_convention or None
        args: list[ir.Value] = []
        if not body_layout.zero_size:
            args.append(load_packed_value(b, fn.args[0], body_layout))
        self.pad_win64_args(entry_fn, args)
        b.call(
            target,
            padded(target, args),
            cconv=cconv,
            tail=self.non_tail_marker(entry_fn),
        )
        b.ret_void()
        return fn

    def await_thunk(
        self, callee: str, arg_layouts: tuple[mir.Layout, ...]
    ) -> ir.Function:
        """C-ABI (`ccc`) thunk that unpacks `args` from suspended stack and calls `callee(*args, cont)`."""
        key = (callee, arg_layouts)
        if key in self.await_thunks:
            return self.await_thunks[key]
        name = f"volute_await_thunk_{len(self.await_thunks)}"
        fn = self.internal_fn(name, [PTR, PTR], tailcc=False, nounwind=False)
        self.await_thunks[key] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        args_ptr, cont_ptr = fn.args[0], fn.args[1]
        offsets, _, _ = pack_layouts(arg_layouts)
        call_args = [
            load_packed_value(b, byte_gep(b, args_ptr, off), lay)
            for lay, off in zip(arg_layouts, offsets, strict=True)
        ]
        call_args.append(cont_ptr)
        self.pad_win64_args(callee, call_args)
        target = self.funcs[callee]
        b.call(
            target,
            padded(target, call_args),
            cconv=target.calling_convention or None,
            tail=self.non_tail_marker(callee),
        )
        b.ret_void()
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

    def rc_helper(self, plan: mir.RcPlan, retain: bool) -> ir.Function:
        key = (plan, retain)
        if key in self.rc_helpers:
            return self.rc_helpers[key]
        name = f"volute_{'retain' if retain else 'drop'}_{len(self.rc_helpers)}"
        fn = self.internal_fn(name, [PTR])
        self.rc_helpers[key] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        base = fn.args[0]
        match plan:
            case (
                mir.RcArc(offset=off)
                | mir.RcHostRef(offset=off)
                | mir.RcCont(offset=off)
            ):
                p = b.load(byte_gep(b, base, off), typ=PTR, align=mir.PTR_SIZE)
                if retain:
                    emit_inc_scalar_rc(fn, b, p, plan)
                else:
                    b.call(
                        self.scalar_drop_fn(plan), [p], cconv="tailcc", tail=MUST_TAIL
                    )
                b.ret_void()
            case mir.RcSpan(offset=off, span_id=sid):
                box = span_box(b, byte_gep(b, base, off))
                if retain:
                    emit_inc_rc(fn, b, box, nullable=True)
                else:
                    b.call(
                        self.drop_span_fn(sid), [box], cconv="tailcc", tail=MUST_TAIL
                    )
                b.ret_void()
            case mir.RcReuse():
                assert not retain, "reuse tokens are linear and cannot be retained"
                tok = b.load(base, typ=PTR, align=mir.PTR_SIZE)
                b.call(self.scalar_drop_fn(plan), [tok], cconv="tailcc", tail=MUST_TAIL)
                b.ret_void()
            case mir.RcFields(fields=fields):
                for off, child in fields[:-1]:
                    b.call(
                        self.rc_helper(child, retain),
                        [byte_gep(b, base, off)],
                        cconv="tailcc",
                    )
                last_off, last_child = fields[-1]
                b.call(
                    self.rc_helper(last_child, retain),
                    [byte_gep(b, base, last_off)],
                    cconv="tailcc",
                    tail=MUST_TAIL,
                )
                b.ret_void()
            case mir.RcArray(length=n, stride=stride, element=child):
                child_fn = self.rc_helper(child, retain)
                emit_counted_loop(
                    fn,
                    b,
                    I64(n),
                    lambda index: b.call(
                        child_fn,
                        [element_ptr(b, base, index, stride)],
                        cconv="tailcc",
                    ),
                )
                b.ret_void()
            case mir.RcCases(cases=cases):
                tag = b.load(base, typ=I32, align=4)
                done_bb = fn.append_basic_block("done")
                sw = b.switch(tag, done_bb)
                for case_tag, child in cases:
                    case_bb = fn.append_basic_block(f"case_{case_tag}")
                    sw.add_case(I32(case_tag), case_bb)
                    b.position_at_end(case_bb)
                    b.call(
                        self.rc_helper(child, retain),
                        [base],
                        cconv="tailcc",
                        tail=MUST_TAIL,
                    )
                    b.ret_void()
                b.position_at_end(done_bb)
                b.ret_void()
        return fn

    #
    # Extern FFI wrappers (`_ffi.c` + LLVM `ccc` shims)
    #

    def _register_host_sig(self, sym: str, ext: mir.ExternFunc) -> None:
        ref_result = isinstance(ext.result, mir.ExternRef | mir.ExternOptionRef)
        ret_tag = (
            "host_ref"
            if ref_result
            else c_abi_tag(ext.result)
            if isinstance(ext.result, mir.ExternDirect)
            else "void"
        )
        param_tags: list[str] = []
        if ext.returns_aggregate:
            param_tags.append("ptr")
        for abi in ext.params:
            param_tags.append(
                c_abi_tag(abi) if isinstance(abi, mir.ExternDirect) else "ptr"
            )
        sig = (ret_tag, tuple(param_tags))
        existing = self.host_sigs.get(sym)
        if existing is not None and existing != sig:
            raise incompatible_extern(sym, ext.loc)
        self.host_sigs[sym] = sig

    def _emit_extern(self, ext: mir.ExternFunc) -> None:
        sym = validate_link_name(ext)
        self._register_host_sig(sym, ext)
        wrapper = self.funcs[ext.name]
        b = ir.IRBuilder(wrapper.append_basic_block("entry"))
        ref_result = isinstance(ext.result, mir.ExternRef | mir.ExternOptionRef)
        out_arg: ir.Value | None = wrapper.args[0] if ext.returns_aggregate else None
        first = 1 if ext.returns_aggregate else 0
        raw_params = wrapper.args[first : first + len(ext.params)]

        # Allocate host-ref return buffer in entry block for clean SROA.
        tmp = (
            alloca_opaque(b, ir.ArrayType(I8, HOST_REF_SIZE), mir.PTR_SIZE, "host_ref")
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
            if isinstance(abi, mir.ExternDirect):
                c_param_types.append(c_extern_type(abi))
                c_param_attrs.append(c_param_attr(abi.prim))
                c_args.append(b.zext(arg, I8) if abi.valtype == "i1" else arg)
            elif isinstance(abi, mir.ExternRef):
                # `arg` is the stb-style `ptr` pointing directly to `VoluteHostRef`.
                val = b.load(arg, typ=PTR, align=mir.PTR_SIZE)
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
                val = b.load(arg, typ=PTR, align=mir.PTR_SIZE)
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
            callee = self.declare_external(
                ffi_name,
                VOID,
                [PTR, *c_param_types],
                ext.loc,
                param_attrs=[None, *c_param_attrs],
            )
            b.call(callee, [tmp, *c_args])
            host_val = b.load(tmp, typ=PTR, align=mir.PTR_SIZE)
            is_null = b.icmp_unsigned("==", host_val, NULL_PTR)
            if isinstance(ext.result, mir.ExternOptionRef):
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
            b.call(self.trap_fn(), [])
            b.unreachable()
            b.position_at_end(ok_bb)
            b.ret(self._alloc_host_ref(b, host_val, tmp))
            return

        c_ret = (
            c_extern_type(ext.result)
            if isinstance(ext.result, mir.ExternDirect)
            else VOID
        )
        callee = self.declare_external(
            sym,
            c_ret,
            c_param_types,
            ext.loc,
            param_attrs=c_param_attrs,
            noreturn=ext.returns_never,
        )
        raw = b.call(callee, c_args)
        if ext.returns_never:
            b.call(self.trap_fn(), [])
            b.unreachable()
            return
        if isinstance(ext.result, mir.ExternDirect):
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
            self.volute_alloc_fn(),
            [
                I64(HOST_REF_HEADER + HOST_REF_SIZE),
                I64(mir.PTR_SIZE),
                self.c_string("host_ref"),
            ],
        )
        b.store(I64(1), base, align=mir.PTR_SIZE)
        ctrl = byte_gep(b, base, HOST_REF_HEADER)
        release_fn = b.load(byte_gep(b, tmp, mir.PTR_SIZE), typ=PTR, align=mir.PTR_SIZE)
        b.store(host_val, ctrl, align=mir.PTR_SIZE)
        b.store(release_fn, byte_gep(b, ctrl, mir.PTR_SIZE), align=mir.PTR_SIZE)
        return ctrl

    def _add_host_ref_ffi_wrapper(
        self, sym: str, params: tuple[mir.ExternAbi, ...]
    ) -> str:
        if sym in self.ffi_by_sym:
            return self.ffi_by_sym[sym]
        wrapper_name = f"volute_ffi_{len(self.ffi_wrappers)}"
        self.ffi_by_sym[sym] = wrapper_name
        c_params: list[str] = []
        c_args: list[str] = []
        for i, abi in enumerate(params):
            ty = c_param_type(abi) if isinstance(abi, mir.ExternDirect) else "void *"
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

    def _emit_runner(self, main_fn: mir.Function) -> None:
        runner = ir.Function(self.module, ir.FunctionType(VOID, []), "volute_run")
        b = ir.IRBuilder(runner.append_basic_block("entry"))
        target = self.funcs[main_fn.name]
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

    def _emit_result_drop(self, main_fn: mir.Function) -> ir.Function:
        drop = ir.Function(
            self.module,
            ir.FunctionType(VOID, [PTR]),
            f"{self.names[main_fn.name]}_result_drop",
        )
        b = ir.IRBuilder(drop.append_basic_block("entry"))
        if main_fn.ret_slot is None:
            assert main_fn.result_rc is not None
            b.call(self.scalar_drop_fn(main_fn.result_rc), drop.args, cconv="tailcc")
        elif main_fn.result_rc is not None:
            b.call(self.rc_helper(main_fn.result_rc, False), drop.args, cconv="tailcc")
        b.ret_void()
        return drop

    def _render_ffi(self) -> str:
        parts = ['#include <stdbool.h>\n#include "volute_runtime.h"\n']
        parts.extend(self.ffi_wrappers)
        return "\n".join(parts)

    def _render_header(self, main_fn: mir.Function | None) -> str:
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
            name = self.names[main_fn.name]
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


#
# Function locals and MIR statements
#


@dataclass
class FunctionEmitter:
    emitter: Emitter
    fn: mir.Function
    ir_fn: ir.Function
    b: ir.IRBuilder = field(init=False)
    param_vals: dict[int, ir.Value] = field(default_factory=dict)
    allocas: dict[int, ir.AllocaInstr] = field(default_factory=dict)
    # Where the body starts, in a function that calls itself in tail position.
    again: ir.Block | None = None

    def emit(self) -> None:
        entry = self.ir_fn.append_basic_block("entry")
        self.b = ir.IRBuilder(entry)
        # A function that calls itself in tail position is a loop: it keeps
        # every parameter where the next turn can give it a new value.
        is_loop = self.fn.name in tail_callees(self.fn.body)
        arg_idx = 0
        if self.fn.ret_slot is not None:
            self.param_vals[self.fn.ret_slot] = self.ir_fn.args[arg_idx]
            arg_idx += 1
        slot_params: list[tuple[int, ir.Value]] = []
        for pid in self.fn.param_locals:
            decl = self.fn.locals[pid]
            ir_arg = self.ir_fn.args[arg_idx]
            arg_idx += 1
            if decl.storage == "scalar" and not is_loop:
                self.param_vals[pid] = ir_arg
            else:
                slot_params.append((pid, ir_arg))

        for decl in self.fn.locals:
            if decl.id in self.param_vals:
                continue
            name = f"l{decl.id}"
            if decl.storage == "slot":
                al = alloca_opaque(
                    self.b,
                    ir.ArrayType(I8, max(decl.layout.size, 1)),
                    decl.layout.align,
                    name,
                )
            elif decl.storage == "view":
                al = alloca_opaque(self.b, PTR, mir.PTR_SIZE, name)
            else:
                ty, align = local_scalar(decl)
                al = alloca_opaque(self.b, ty, align, name)
            self.allocas[decl.id] = al

        for pid, ir_arg in slot_params:
            self._store_param(pid, ir_arg)
        if is_loop:
            self.again = self.ir_fn.append_basic_block("again")
            self.b.branch(self.again)
            self.b.position_at_end(self.again)

        self._statements(self.fn.body)
        if not self._terminated():
            if self.fn.returns_never or self.fn.result_scalar is not None:
                self.b.unreachable()
            else:
                self.b.ret_void()

    def _terminated(self) -> bool:
        assert self.b.block is not None
        return self.b.block.is_terminated

    def _val(self, lid: int) -> ir.Value:
        if lid in self.param_vals:
            return self.param_vals[lid]
        ty, align = local_scalar(self.fn.locals[lid])
        return self.b.load(self.allocas[lid], typ=ty, align=align)

    def _store_local(self, lid: int, value: ir.Value) -> None:
        _, align = local_scalar(self.fn.locals[lid])
        self.b.store(value, self.allocas[lid], align=align)

    def _store_param(self, pid: int, value: ir.Value) -> None:
        decl = self.fn.locals[pid]
        align = local_scalar(decl)[1] if decl.storage == "scalar" else decl.layout.align
        self.b.store(value, self.allocas[pid], align=align)

    def _slot(self, lid: int) -> ir.Value:
        if lid in self.param_vals:
            return self.param_vals[lid]
        if self.fn.locals[lid].storage == "scalar" and lid in self.fn.param_locals:
            # A pointer that a loop was handed, as it is on this turn.
            return self._val(lid)
        if self.fn.locals[lid].storage == "view":
            return self.b.load(self.allocas[lid], typ=PTR, align=mir.PTR_SIZE)
        return self.allocas[lid]

    def _statements(self, stmts: tuple[mir.Stmt, ...]) -> None:
        loc = self.fn.locals
        b = self.b
        for stmt in stmts:
            if self._terminated():
                return
            match stmt:
                case mir.ConstScalar(d, value):
                    self._store_local(d, scalar_constant(value, loc[d].layout.scalar))
                case mir.ConstBytes(d, content):
                    base = self._slot(d)
                    data_ptr: ir.Value = (
                        self.emitter.constant(content, 1) if content else NULL_PTR
                    )
                    b.store(data_ptr, base, align=mir.PTR_SIZE)
                    b.store(
                        I64(len(content)),
                        byte_gep(b, base, mir.PTR_SIZE),
                        align=mir.PTR_SIZE,
                    )
                    b.store(
                        NULL_PTR,
                        byte_gep(b, base, mir.PTR_SIZE * 2),
                        align=mir.PTR_SIZE,
                    )
                case mir.ConstArc(d, content, box_id):
                    self._store_local(d, self.emitter.const_arc(b, content, box_id))
                case mir.InitBytes(d, data):
                    if not any(data):
                        b.call(
                            self.emitter.memset_fn(),
                            [self._slot(d), I8(0), I64(len(data)), I1(0)],
                        )
                    else:
                        src = self.emitter.constant(data, loc[d].layout.align)
                        b.call(
                            self.emitter.memcpy_fn(),
                            [self._slot(d), src, I64(len(data)), I1(0)],
                        )
                case mir.Move(d, s):
                    if loc[d].storage == "scalar":
                        self._store_local(d, self._val(s))
                    elif loc[d].layout.size:
                        b.call(
                            self.emitter.memmove_fn(),
                            [
                                self._slot(d),
                                self._slot(s),
                                I64(loc[d].layout.size),
                                I1(0),
                            ],
                        )
                case mir.Retain(s):
                    plan = loc[s].layout.rc
                    assert plan is not None
                    if loc[s].storage == "scalar":
                        emit_inc_scalar_rc(self.ir_fn, b, self._val(s), plan)
                    else:
                        b.call(
                            self.emitter.rc_helper(plan, True),
                            [self._slot(s)],
                            cconv="tailcc",
                        )
                case mir.Drop(s):
                    self._emit_drop_local(s)
                case mir.Unary(d, op, s):
                    self._store_local(
                        d, emit_unary(b, op, primitive(loc[d]), self._val(s))
                    )
                case mir.Binary(d, op, left, right):
                    if loc[left].layout.scalar == "ptr":
                        assert op in ("==", "!=")
                        self._store_local(
                            d, b.icmp_unsigned(op, self._val(left), self._val(right))
                        )
                    else:
                        self._store_local(
                            d,
                            self._emit_binary(
                                op,
                                primitive(loc[left]),
                                self._val(left),
                                self._val(right),
                            ),
                        )
                case mir.Convert(d, s):
                    self._store_local(
                        d,
                        self._emit_convert(
                            primitive(loc[s]), primitive(loc[d]), self._val(s)
                        ),
                    )
                case mir.LoadTag(d, s):
                    null_tag = loc[s].layout.nullable_null_tag
                    if null_tag is not None:
                        is_null = b.icmp_unsigned("==", self._val(s), NULL_PTR)
                        self._store_local(
                            d, b.select(is_null, I32(null_tag), I32(1 - null_tag))
                        )
                    else:
                        self._store_local(d, b.load(self._slot(s), typ=I32, align=4))
                case mir.Project(d, s, off):
                    if d is not None:
                        if loc[s].storage == "scalar":
                            val = self._val(s)
                            self._store_local(d, val)
                            dst_rc = loc[d].layout.rc
                            if dst_rc is not None:
                                emit_inc_scalar_rc(self.ir_fn, b, val, dst_rc)
                        else:
                            self._copy_and_retain(d, byte_gep(b, self._slot(s), off))
                case mir.IndexLoad(d, s, idx_lid, stride, arr_len):
                    idx = self._val(idx_lid)
                    if arr_len is None:
                        assert s is not None
                        span = self._slot(s)
                        self._trap_if(
                            b.icmp_unsigned(">=", idx, span_len(b, span)), "oob"
                        )
                        if d is not None:
                            self._copy_and_retain(
                                d, element_ptr(b, span_data(b, span), idx, stride)
                            )
                    else:
                        self._trap_if(b.icmp_unsigned(">=", idx, I64(arr_len)), "oob")
                        if d is not None and s is not None:
                            self._copy_and_retain(
                                d, element_ptr(b, self._slot(s), idx, stride)
                            )
                case mir.Assemble(d, tag, fields):
                    null_tag = loc[d].layout.nullable_null_tag
                    if null_tag is not None:
                        if tag == null_tag:
                            self._store_local(d, NULL_PTR)
                        else:
                            self._store_local(d, self._val(fields[0][1]))
                    else:
                        base = self._slot(d)
                        if tag is not None:
                            b.store(I32(tag), base, align=4)
                        for off, src in fields:
                            self._store_value(byte_gep(b, base, off), src)
                case mir.AllocArc(d, src, box_id, reuse):
                    self._emit_alloc_arc(d, src, box_id, reuse)
                case mir.BorrowArc(d, src):
                    b.store(self._val(src), self.allocas[d], align=mir.PTR_SIZE)
                case mir.DropReuse(tok, src, box_id):
                    self._emit_drop_reuse(tok, src, box_id)
                case mir.ArrayToSpan(d, src, length, span_id):
                    self._emit_array_to_span(d, src, length, span_id)
                case mir.SpanAlloc(d, count_lid, fill, span_id):
                    self._emit_span_alloc(d, count_lid, fill, span_id)
                case mir.SpanLen(d, s):
                    self._store_local(d, span_len(b, self._slot(s)))
                case mir.SpanRaw(d, s):
                    self._store_local(d, span_data(b, self._slot(s)))
                case mir.SpanSubspan(d, s, start_lid, len_lid, span_id):
                    self._emit_span_subspan(d, s, start_lid, len_lid, span_id)
                case mir.SpanSet(d, s, idx_lid, val_lid, span_id):
                    self._emit_span_set(d, s, idx_lid, val_lid, span_id)
                case mir.Call(d, callee, args, live_rc):
                    self._emit_call(d, callee, args, tail=False, live_rc=live_rc)
                case mir.TailCall(callee, args):
                    self._emit_call(self.fn.ret_slot, callee, args, tail=True)
                case mir.WriteArcHole(
                    next_out, out_ptr, box_id, tag, fields, hole_off, reuse
                ):
                    box = self._emit_alloc_arc_ptr(box_id, reuse)
                    if tag is not None:
                        b.store(I32(tag), box, align=4)
                    for off, src in fields:
                        self._store_value(byte_gep(b, box, off), src)
                    hole_ptr = byte_gep(b, box, hole_off)
                    b.store(NULL_PTR, hole_ptr, align=mir.PTR_SIZE)
                    b.store(box, self._val(out_ptr), align=mir.PTR_SIZE)
                    self._store_local(next_out, hole_ptr)
                case mir.StoreArc(out_ptr, src):
                    b.store(self._val(src), self._val(out_ptr), align=mir.PTR_SIZE)
                case mir.CallInto(d, callee, args, live_rc):
                    self._emit_call_into(d, callee, args, live_rc)
                case mir.Await(d, callee, args, live_rc, returns_never):
                    self._emit_await(d, callee, args, live_rc, returns_never)
                case mir.TaskStart(d, body, stack_size, entry_fn):
                    self._emit_task_start(d, body, stack_size, entry_fn)
                case mir.TaskRun(task, live_rc):
                    self._emit_task_run(task, live_rc)
                case mir.ContResume(cont, value, live_rc):
                    self._emit_cont_resume(cont, value, live_rc)
                case mir.ContBind(d, cont, value):
                    self._emit_cont_bind(d, cont, value)
                case mir.If(cond, yes, no):
                    self._emit_if(cond, yes, no)
                case mir.Return(s):
                    if s is None:
                        b.ret_void()
                    else:
                        b.ret(self._val(s))
                case mir.Unreachable():
                    b.call(self.emitter.trap_fn(), [])
                    b.unreachable()

    def _emit_drop_local(self, lid: int) -> None:
        decl = self.fn.locals[lid]
        plan = decl.layout.rc
        assert plan is not None
        b = self.b
        if decl.storage == "scalar":
            b.call(self.emitter.scalar_drop_fn(plan), [self._val(lid)], cconv="tailcc")
        else:
            b.call(
                self.emitter.rc_helper(plan, False), [self._slot(lid)], cconv="tailcc"
            )

    def _alloc_box_payload(self, desc: mir.BoxDesc) -> ir.Value:
        base = self.b.call(
            self.emitter.volute_alloc_fn(),
            [
                I64(desc.header + desc.payload.size),
                I64(desc.header),
                self.emitter.c_string(desc.name),
            ],
        )
        return byte_gep(self.b, base, desc.header)

    def _emit_alloc_arc_ptr(self, box_id: int, reuse: int | None) -> ir.Value:
        """Obtain a fresh or reused `Arc(T)` payload pointer with `rc = 1`."""
        b = self.b
        desc = self.emitter.program.boxes[box_id]
        if reuse is None:
            payload_ptr = self._alloc_box_payload(desc)
        else:
            tok_val = self._val(reuse)
            reuse_bb = self.ir_fn.append_basic_block("arc_reuse")
            alloc_bb = self.ir_fn.append_basic_block("arc_alloc")
            init_bb = self.ir_fn.append_basic_block("arc_init")
            b.cbranch(b.icmp_unsigned("!=", tok_val, NULL_PTR), reuse_bb, alloc_bb)
            b.position_at_end(reuse_bb)
            b.branch(init_bb)
            b.position_at_end(alloc_bb)
            fresh = self._alloc_box_payload(desc)
            b.branch(init_bb)
            b.position_at_end(init_bb)
            phi = b.phi(PTR, name="arc_ptr")
            phi.add_incoming(tok_val, reuse_bb)
            phi.add_incoming(fresh, alloc_bb)
            payload_ptr = phi
        b.store(I64(1), byte_gep(b, payload_ptr, -mir.PTR_SIZE), align=mir.PTR_SIZE)
        return payload_ptr

    def _emit_alloc_arc(
        self, dst: int, src: int | None, box_id: int, reuse: int | None
    ) -> None:
        payload_ptr = self._emit_alloc_arc_ptr(box_id, reuse)
        if src is not None:
            self._store_value(payload_ptr, src)
        self._store_local(dst, payload_ptr)

    def _emit_drop_reuse(self, tok: int, src: int, box_id: int) -> None:
        """Release `src`; `tok` is its box, emptied, if nothing else held it."""
        b = self.b
        payload_rc = self.emitter.program.boxes[box_id].payload.rc
        p = self._val(src)
        rc_ptr = byte_gep(b, p, -mir.PTR_SIZE)
        rc = b.load_atomic(rc_ptr, "monotonic", mir.PTR_SIZE, typ=I64)
        unique_bb = self.ir_fn.append_basic_block("reuse_unique")
        not_one_bb = self.ir_fn.append_basic_block("reuse_not_one")
        dec_bb = self.ir_fn.append_basic_block("reuse_dec")
        shared_bb = self.ir_fn.append_basic_block("reuse_shared")
        done_bb = self.ir_fn.append_basic_block("reuse_done")
        b.cbranch(b.icmp_unsigned("==", rc, I64(1)), unique_bb, not_one_bb)

        b.position_at_end(not_one_bb)
        b.cbranch(b.icmp_signed(">", rc, I64(1)), dec_bb, shared_bb)

        b.position_at_end(dec_bb)
        old = b.atomic_rmw("sub", rc_ptr, I64(1), "release")
        b.cbranch(b.icmp_unsigned("==", old, I64(1)), unique_bb, shared_bb)

        b.position_at_end(unique_bb)
        b.fence("acquire")
        if payload_rc is not None:
            b.call(self.emitter.rc_helper(payload_rc, False), [p], cconv="tailcc")
        self._store_local(tok, p)
        b.branch(done_bb)

        b.position_at_end(shared_bb)
        self._store_local(tok, NULL_PTR)
        b.branch(done_bb)

        b.position_at_end(done_bb)

    def _copy_and_retain(self, dst: int, src_ptr: ir.Value) -> None:
        b = self.b
        decl = self.fn.locals[dst]
        layout = decl.layout
        if decl.storage == "scalar":
            if layout.scalar == "ptr":
                val = b.load(src_ptr, typ=PTR, align=mir.PTR_SIZE)
                self._store_local(dst, val)
                if layout.rc is not None:
                    emit_inc_scalar_rc(self.ir_fn, b, val, layout.rc)
            else:
                self._store_local(dst, load_packed_value(b, src_ptr, layout))
        else:
            if layout.size:
                b.call(
                    self.emitter.memmove_fn(),
                    [self._slot(dst), src_ptr, I64(layout.size), I1(0)],
                )
            if layout.rc is not None:
                b.call(
                    self.emitter.rc_helper(layout.rc, True),
                    [self._slot(dst)],
                    cconv="tailcc",
                )

    def _store_value(self, dst_ptr: ir.Value, src: int) -> None:
        decl = self.fn.locals[src]
        layout = decl.layout
        if layout.scalar == "ptr":
            self.b.store(self._val(src), dst_ptr, align=mir.PTR_SIZE)
        elif layout.prim is not None:
            mem_ty, align = MEM_TYPES[layout.prim]
            val = self._val(src)
            if layout.prim == "bool":
                val = self.b.zext(val, mem_ty)
            self.b.store(val, dst_ptr, align=align)
        elif layout.size:
            self.b.call(
                self.emitter.memmove_fn(),
                [dst_ptr, self._slot(src), I64(layout.size), I1(0)],
            )

    def _alloc_span_buf(self, count: ir.Value, desc: mir.SpanBufDesc) -> ir.Value:
        b = self.b
        elem_size = desc.element.size
        # Overflow-safe byte count: `count <= (UINT64_MAX - header) / elem_size`.
        max_count = ((1 << 64) - 1 - desc.header) // elem_size
        self._trap_if(b.icmp_unsigned(">", count, I64(max_count)), "span_ovf")
        total = b.add(I64(desc.header), b.mul(count, I64(elem_size)))
        base = b.call(
            self.emitter.volute_alloc_fn(),
            [total, I64(desc.header), self.emitter.c_string(f"Span<{desc.name}>")],
        )
        box = byte_gep(b, base, desc.header)
        b.store(count, byte_gep(b, box, -(mir.PTR_SIZE * 2)), align=mir.PTR_SIZE)
        b.store(I64(1), byte_gep(b, box, -mir.PTR_SIZE), align=mir.PTR_SIZE)
        return box

    def _write_span_desc(
        self, dst: int, data: ir.Value, length: ir.Value, box: ir.Value
    ) -> None:
        base = self._slot(dst)
        self.b.store(data, base, align=mir.PTR_SIZE)
        self.b.store(length, byte_gep(self.b, base, mir.PTR_SIZE), align=mir.PTR_SIZE)
        self.b.store(box, byte_gep(self.b, base, mir.PTR_SIZE * 2), align=mir.PTR_SIZE)

    def _emit_array_to_span(
        self, dst: int, src: int | None, length: int, span_id: int
    ) -> None:
        desc = self.emitter.program.span_bufs[span_id]
        if length == 0 or desc.element.size == 0 or src is None:
            self._write_span_desc(dst, NULL_PTR, I64(length), NULL_PTR)
            return
        box = self._alloc_span_buf(I64(length), desc)
        self.b.call(
            self.emitter.memcpy_fn(),
            [box, self._slot(src), I64(length * desc.element.size), I1(0)],
        )
        self._write_span_desc(dst, box, I64(length), box)

    def _emit_span_alloc(
        self, dst: int, count_lid: int, fill: int | None, span_id: int
    ) -> None:
        b = self.b
        desc = self.emitter.program.span_bufs[span_id]
        count = self._val(count_lid)
        if desc.element.size == 0 or fill is None:
            self._write_span_desc(dst, NULL_PTR, count, NULL_PTR)
            return
        empty_bb = self.ir_fn.append_basic_block("salloc_empty")
        alloc_bb = self.ir_fn.append_basic_block("salloc_nonempty")
        done_bb = self.ir_fn.append_basic_block("salloc_done")
        b.cbranch(b.icmp_unsigned("==", count, I64(0)), empty_bb, alloc_bb)

        b.position_at_end(empty_bb)
        self._write_span_desc(dst, NULL_PTR, I64(0), NULL_PTR)
        b.branch(done_bb)

        b.position_at_end(alloc_bb)
        box = self._alloc_span_buf(count, desc)

        def fill_element(index: ir.Value) -> None:
            element = element_ptr(b, box, index, desc.element.size)
            self._store_value(element, fill)
            if desc.element.rc is not None:
                b.call(
                    self.emitter.rc_helper(desc.element.rc, True),
                    [element],
                    cconv="tailcc",
                )

        emit_counted_loop(self.ir_fn, b, count, fill_element)
        self._write_span_desc(dst, box, count, box)
        b.branch(done_bb)

        b.position_at_end(done_bb)

    def _emit_span_subspan(
        self, dst: int, src: int, start_lid: int, len_lid: int, span_id: int
    ) -> None:
        b = self.b
        desc = self.emitter.program.span_bufs[span_id]
        span = self._slot(src)
        data, old_len, box = span_data(b, span), span_len(b, span), span_box(b, span)
        start = self._val(start_lid)
        length = self._val(len_lid)
        # Overflow-safe range check: `start <= old_len && length <= old_len - start`.
        bad_start = b.icmp_unsigned(">", start, old_len)
        rem = b.sub(old_len, start)
        bad_len = b.icmp_unsigned(">", length, rem)
        self._trap_if(b.or_(bad_start, bad_len), "subspan_oob")
        if desc.element.size == 0:
            self._write_span_desc(dst, NULL_PTR, length, NULL_PTR)
            return
        empty_bb = self.ir_fn.append_basic_block("sub_empty")
        nonempty_bb = self.ir_fn.append_basic_block("sub_nonempty")
        done_bb = self.ir_fn.append_basic_block("sub_done")
        b.cbranch(b.icmp_unsigned("==", length, I64(0)), empty_bb, nonempty_bb)

        b.position_at_end(empty_bb)
        b.call(self.emitter.drop_span_fn(span_id), [box], cconv="tailcc")
        self._write_span_desc(dst, NULL_PTR, I64(0), NULL_PTR)
        b.branch(done_bb)

        b.position_at_end(nonempty_bb)
        new_data = element_ptr(b, data, start, desc.element.size)
        self._write_span_desc(dst, new_data, length, box)
        b.branch(done_bb)

        b.position_at_end(done_bb)

    def _emit_span_set(
        self, dst: int, src: int, idx_lid: int, val_lid: int | None, span_id: int
    ) -> None:
        b = self.b
        desc = self.emitter.program.span_bufs[span_id]
        span = self._slot(src)
        data, length, box = span_data(b, span), span_len(b, span), span_box(b, span)
        idx = self._val(idx_lid)
        self._trap_if(b.icmp_unsigned(">=", idx, length), "set_oob")
        if desc.element.size == 0 or val_lid is None:
            self._write_span_desc(dst, NULL_PTR, length, NULL_PTR)
            return

        # Check uniqueness: `box != null && *(i64 *)(box - 8) == 1`.
        check_rc_bb = self.ir_fn.append_basic_block("set_check_rc")
        unique_bb = self.ir_fn.append_basic_block("set_unique")
        cow_bb = self.ir_fn.append_basic_block("set_cow")
        done_bb = self.ir_fn.append_basic_block("set_done")
        b.cbranch(b.icmp_unsigned("!=", box, NULL_PTR), check_rc_bb, cow_bb)

        b.position_at_end(check_rc_bb)
        rc = b.load_atomic(
            byte_gep(b, box, -mir.PTR_SIZE), "acquire", mir.PTR_SIZE, typ=I64
        )
        b.cbranch(b.icmp_unsigned("==", rc, I64(1)), unique_bb, cow_bb)

        # Unique fast path: drop old element at `data[idx]`, write `val` in place.
        b.position_at_end(unique_bb)
        elem_size = desc.element.size
        target_ptr = element_ptr(b, data, idx, elem_size)
        if desc.element.rc is not None:
            b.call(
                self.emitter.rc_helper(desc.element.rc, False),
                [target_ptr],
                cconv="tailcc",
            )
        self._store_value(target_ptr, val_lid)
        self._write_span_desc(dst, data, length, box)
        b.branch(done_bb)

        # Shared / static slow path: allocate fresh tightly sized buffer, copy elements,
        # retain elements `j != idx`, write `val` at `idx`, release old `box`.
        b.position_at_end(cow_bb)
        fresh = self._alloc_span_buf(length, desc)
        byte_len = b.mul(length, I64(elem_size))
        b.call(self.emitter.memcpy_fn(), [fresh, data, byte_len, I1(0)])
        if desc.element.rc is not None:
            elem_ret = self.emitter.rc_helper(desc.element.rc, True)

            def retain_kept(index: ir.Value) -> None:
                keep_bb = self.ir_fn.append_basic_block("cow_keep")
                next_bb = self.ir_fn.append_basic_block("cow_next")
                b.cbranch(b.icmp_unsigned("!=", index, idx), keep_bb, next_bb)
                b.position_at_end(keep_bb)
                b.call(
                    elem_ret,
                    [element_ptr(b, fresh, index, elem_size)],
                    cconv="tailcc",
                )
                b.branch(next_bb)
                b.position_at_end(next_bb)

            emit_counted_loop(self.ir_fn, b, length, retain_kept)

        self._store_value(element_ptr(b, fresh, idx, elem_size), val_lid)
        b.call(self.emitter.drop_span_fn(span_id), [box], cconv="tailcc")
        self._write_span_desc(dst, fresh, length, fresh)
        b.branch(done_bb)

        b.position_at_end(done_bb)

    def _emit_unwindable_call(
        self,
        target: ir.Function,
        values: list[ir.Value],
        cconv: str | None,
        live_rc: tuple[int, ...],
    ) -> ir.CallInstr:
        if not live_rc:
            return self.b.call(target, values, cconv=cconv)
        assert isinstance(self.ir_fn, VoluteFunction)
        self.emitter.personality_fn()
        self.ir_fn.personality = self.emitter.personality_symbol()
        normal_bb = self.ir_fn.append_basic_block("invoke_ok")
        unwind_bb = self.ir_fn.append_basic_block("invoke_lpad")
        res = self.b.invoke(target, values, normal_bb, unwind_bb, cconv=cconv)
        self.b.position_at_end(unwind_bb)
        lp = self.b.landingpad(LP_TY, cleanup=True)
        for lid in reversed(live_rc):
            self._emit_drop_local(lid)
        self.b.resume(lp)
        self.b.position_at_end(normal_bb)
        return res

    def _entry_alloca(self, typ: ir.Type, align: int, name: str) -> ir.AllocaInstr:
        """Emit a fixed stack `alloca` at the start of the function entry block."""
        cur = self.b.block
        assert cur is not None
        self.b.position_at_start(self.ir_fn.blocks[0])
        al = alloca_opaque(self.b, typ, align, name)
        self.b.position_at_end(cur)
        return al

    def _marshal_call_args(
        self, args: tuple[int, ...], *, is_extern: bool
    ) -> list[ir.Value]:
        b = self.b
        loc = self.fn.locals
        values: list[ir.Value] = []
        for a in args:
            decl = loc[a]
            if decl.storage == "scalar":
                values.append(self._val(a))
            elif is_extern:
                values.append(self._slot(a))
            else:
                values.append(
                    b.load(
                        self._slot(a),
                        typ=agg_param_type(decl.layout),
                        align=decl.layout.align,
                    )
                )
        return values

    def _emit_call(
        self,
        dst: int | None,
        callee: str,
        args: tuple[int, ...],
        *,
        tail: bool,
        live_rc: tuple[int, ...] = (),
    ) -> None:
        b = self.b
        if tail and callee == self.fn.name:
            self._emit_again(args)
            return
        is_extern = callee in self.emitter.extern_names
        values = self._marshal_call_args(args, is_extern=is_extern)
        if callee in self.emitter.aggregate_results:
            assert dst is not None
            values.insert(0, self._slot(dst))
        self.emitter.pad_win64_args(callee, values)
        target = self.emitter.funcs[callee]
        values = padded(target, values)
        cconv = target.calling_convention or None
        if tail:
            if self.emitter.can_musttail(self.fn.name, callee):
                res = b.call(target, values, cconv=cconv, tail=MUST_TAIL)
            else:
                res = b.call(target, values, cconv=cconv, tail=NO_TAIL)
            if self.fn.result_scalar is not None:
                b.ret(res)
            else:
                b.ret_void()
            return
        if not is_extern and callee not in self.emitter.calm_callees and live_rc:
            res = self._emit_unwindable_call(target, values, cconv, live_rc)
        else:
            res = b.call(
                target,
                values,
                cconv=cconv,
                tail=self.emitter.non_tail_marker(callee),
            )
        if callee in self.emitter.never_callees:
            b.unreachable()
        elif dst is not None and callee not in self.emitter.aggregate_results:
            self._store_local(dst, res)

    def _emit_again(self, args: tuple[int, ...]) -> None:
        """A call of the function by itself, in tail position: the parameters
        take their new values and the body runs again. Nothing is passed, so a
        parameter that is handed on as itself is not copied, and stays where
        it is. Every new value is read before any is written, since one may be
        read from where another goes."""
        assert self.again is not None
        changed = [
            (pid, arg)
            for pid, arg in zip(self.fn.param_locals, args, strict=True)
            if arg != pid
        ]
        values = self._marshal_call_args(
            tuple(arg for _, arg in changed), is_extern=False
        )
        for (pid, _), value in zip(changed, values, strict=True):
            self._store_param(pid, value)
        self.b.branch(self.again)

    def _emit_call_into(
        self,
        dst: int,
        callee: str,
        args: tuple[int, ...],
        live_rc: tuple[int, ...],
    ) -> None:
        self.b.store(NULL_PTR, self.allocas[dst], align=mir.PTR_SIZE)
        target = self.emitter.funcs[callee]
        values = [self.allocas[dst], *self._marshal_call_args(args, is_extern=False)]
        self.emitter.pad_win64_args(callee, values)
        values = padded(target, values)
        cconv = target.calling_convention or None
        if callee in self.emitter.calm_callees:
            self.b.call(
                target,
                values,
                cconv=cconv,
                tail=self.emitter.non_tail_marker(callee),
            )
        else:
            self._emit_unwindable_call(target, values, cconv, (*live_rc, dst))

    def _packed_value_ptr(self, lid: int | None) -> tuple[ir.Value, int, int]:
        """Return `(ptr, size, align)` holding `lid`'s packed memory representation."""
        if lid is None:
            return NULL_PTR, 0, 1
        decl = self.fn.locals[lid]
        lay = decl.layout
        if lay.size == 0:
            return NULL_PTR, 0, 1
        if decl.storage == "slot":
            return self._slot(lid), lay.size, lay.align
        buf = self._entry_alloca(ir.ArrayType(I8, lay.size), lay.align, "valbuf")
        self._store_value(buf, lid)
        return buf, lay.size, lay.align

    def _drop_thunk(self, lid: int | None) -> ir.Value:
        """What the runtime calls to drop local `lid` where it is packed, or
        null if nothing in it is counted."""
        plan = self.fn.locals[lid].layout.rc if lid is not None else None
        return self.emitter.c_drop_thunk(plan) if plan is not None else NULL_PTR

    def _emit_await(
        self,
        dst: int | None,
        callee: str,
        args: tuple[int, ...],
        live_rc: tuple[int, ...],
        returns_never: bool,
    ) -> None:
        b = self.b
        arg_layouts = tuple(self.fn.locals[a].layout for a in args)
        offsets, total, max_align = pack_layouts(arg_layouts)
        if total > 0:
            args_buf: ir.Value = self._entry_alloca(
                ir.ArrayType(I8, total), max_align, "await_args"
            )
            for a, off in zip(args, offsets, strict=True):
                self._store_value(byte_gep(b, args_buf, off), a)
        else:
            args_buf = NULL_PTR
        thunk = self.emitter.await_thunk(callee, arg_layouts)
        value_size = self.fn.locals[dst].layout.size if dst is not None else 0
        resume_buf: ir.Value = NULL_PTR
        scalar_resume = False
        if dst is not None and value_size > 0:
            dst_decl = self.fn.locals[dst]
            if dst_decl.storage == "slot":
                resume_buf = self._slot(dst)
            else:
                resume_buf = self._entry_alloca(
                    ir.ArrayType(I8, value_size),
                    dst_decl.layout.align,
                    "await_res",
                )
                scalar_resume = True
        self._emit_unwindable_call(
            self.emitter.volute_fiber_suspend_fn(),
            [thunk, args_buf, resume_buf],
            None,
            live_rc,
        )
        if returns_never:
            self.b.unreachable()
            return
        if scalar_resume:
            assert dst is not None
            self._store_local(
                dst, load_packed_value(self.b, resume_buf, self.fn.locals[dst].layout)
            )

    def _emit_task_start(
        self, dst: int, body: int | None, stack_size: int, entry_fn: str
    ) -> None:
        body_layout = (
            self.fn.locals[body].layout if body is not None else mir.Layout(0, 1, None)
        )
        body_ptr, size, align = self._packed_value_ptr(body)
        res = self.b.call(
            self.emitter.volute_task_start_fn(),
            [
                body_ptr,
                I64(size),
                I64(align),
                self._val(stack_size),
                self.emitter.task_entry_thunk(entry_fn, body_layout),
                self._drop_thunk(body),
            ],
        )
        self._store_local(dst, res)

    def _emit_task_run(self, task: int, live_rc: tuple[int, ...]) -> None:
        task_val = self._val(task)
        self._emit_unwindable_call(
            self.emitter.volute_task_run_fn(), [task_val], None, (*live_rc, task)
        )
        self._emit_drop_local(task)

    def _emit_cont_resume(
        self, cont: int, value: int | None, live_rc: tuple[int, ...]
    ) -> None:
        val_ptr, size, _ = self._packed_value_ptr(value)
        self._emit_unwindable_call(
            self.emitter.volute_cont_resume_fn(),
            [self._val(cont), val_ptr, I64(size), self._drop_thunk(value)],
            None,
            (*live_rc, cont),
        )
        self._emit_drop_local(cont)

    def _emit_cont_bind(self, dst: int, cont: int, value: int | None) -> None:
        val_ptr, size, align = self._packed_value_ptr(value)
        res = self.b.call(
            self.emitter.volute_cont_bind_fn(),
            [self._val(cont), val_ptr, I64(size), I64(align), self._drop_thunk(value)],
        )
        self._store_local(dst, res)
        self._emit_drop_local(cont)

    def _emit_if(
        self, cond: int, yes: tuple[mir.Stmt, ...], no: tuple[mir.Stmt, ...]
    ) -> None:
        b = self.b
        then_bb = self.ir_fn.append_basic_block("if_then")
        else_bb = self.ir_fn.append_basic_block("if_else")
        b.cbranch(self._val(cond), then_bb, else_bb)

        b.position_at_end(then_bb)
        self._statements(yes)
        then_end = b.block
        assert then_end is not None
        then_live = not then_end.is_terminated

        b.position_at_end(else_bb)
        self._statements(no)
        else_end = b.block
        assert else_end is not None
        else_live = not else_end.is_terminated

        if then_live or else_live:
            merge_bb = self.ir_fn.append_basic_block("if_end")
            if then_live:
                b.position_at_end(then_end)
                b.branch(merge_bb)
            if else_live:
                b.position_at_end(else_end)
                b.branch(merge_bb)
            b.position_at_end(merge_bb)

    def _trap_if(self, cond: ir.Value, label: str) -> None:
        trap_bb = self.ir_fn.append_basic_block(f"{label}_trap")
        ok_bb = self.ir_fn.append_basic_block(f"{label}_ok")
        self.b.cbranch(cond, trap_bb, ok_bb)
        self.b.position_at_end(trap_bb)
        self.b.call(self.emitter.trap_fn(), [])
        self.b.unreachable()
        self.b.position_at_end(ok_bb)

    def _emit_binary(
        self,
        op: vocab.BinaryOperator,
        ty: vocab.PrimitiveType,
        a: ir.Value,
        b_val: ir.Value,
    ) -> ir.Value:
        b = self.b
        if ty in vocab.FLOATS:
            match op:
                case "+":
                    return b.fadd(a, b_val)
                case "-":
                    return b.fsub(a, b_val)
                case "*":
                    return b.fmul(a, b_val)
                case "/":
                    return b.fdiv(a, b_val)
                case "!=":
                    return b.fcmp_unordered("!=", a, b_val)
                case _:
                    return b.fcmp_ordered(op, a, b_val)

        width = int_width(ty)
        signed = ty in vocab.SIGNED
        int_ty = ir.IntType(width)
        match op:
            case "+":
                return b.add(a, b_val)
            case "-":
                return b.sub(a, b_val)
            case "*":
                return b.mul(a, b_val)
            case "&":
                return b.and_(a, b_val)
            case "|":
                return b.or_(a, b_val)
            case "^":
                return b.xor(a, b_val)
            case "<<":
                amt = b.and_(b_val, int_ty(width - 1))
                return b.shl(a, amt)
            case ">>":
                amt = b.and_(b_val, int_ty(width - 1))
                return b.ashr(a, amt) if signed else b.lshr(a, amt)
            case "==" | "!=":
                return b.icmp_unsigned(op, a, b_val)
            case "<" | "<=" | ">" | ">=":
                return (
                    b.icmp_signed(op, a, b_val)
                    if signed
                    else b.icmp_unsigned(op, a, b_val)
                )
            case "/" | "%":
                return self._emit_int_div(op, a, b_val, width, signed)

    def _emit_int_div(
        self,
        op: vocab.BinaryOperator,
        aw: ir.Value,
        bw: ir.Value,
        width: int,
        signed: bool,
    ) -> ir.Value:
        b = self.b
        int_ty = ir.IntType(width)
        is_zero = b.icmp_unsigned("==", bw, int_ty(0))
        if not signed:
            self._trap_if(is_zero, "div0")
            return b.udiv(aw, bw) if op == "/" else b.urem(aw, bw)
        min_val = int_ty(1 << (width - 1))
        neg_one = int_ty((1 << width) - 1)
        is_min_neg1 = b.and_(
            b.icmp_unsigned("==", aw, min_val),
            b.icmp_unsigned("==", bw, neg_one),
        )
        if op == "/":
            self._trap_if(b.or_(is_zero, is_min_neg1), "div")
            return b.sdiv(aw, bw)
        # Signed `MIN % -1` is 0; substitute denominator 1 to avoid LLVM `srem` UB.
        self._trap_if(is_zero, "rem0")
        safe_b = b.select(is_min_neg1, int_ty(1), bw)
        return b.srem(aw, safe_b)

    def _emit_convert(
        self, src: vocab.PrimitiveType, dst: vocab.PrimitiveType, val: ir.Value
    ) -> ir.Value:
        if src == dst:
            return val
        b = self.b
        if src in vocab.FLOATS and dst in vocab.FLOATS:
            return b.fpext(val, F64) if dst == "f64" else b.fptrunc(val, F32)
        if src in vocab.FLOATS:
            dst_w = int_width(dst)
            sat_fn = self.emitter.fptoint_sat_fn(dst in vocab.SIGNED, dst_w, val.type)
            return b.call(sat_fn, [val])
        if dst in vocab.FLOATS:
            dst_ty = F32 if dst == "f32" else F64
            return (
                b.sitofp(val, dst_ty) if src in vocab.SIGNED else b.uitofp(val, dst_ty)
            )
        src_w = int_width(src)
        dst_w = int_width(dst)
        dst_ty = ir.IntType(dst_w)
        if dst_w < src_w:
            return b.trunc(val, dst_ty)
        if dst_w > src_w:
            return b.sext(val, dst_ty) if src in vocab.SIGNED else b.zext(val, dst_ty)
        return val


#
# Shared helpers
#


def llvm_scalar(vt: mir.ValType | None) -> ir.Type:
    assert vt is not None
    return SCALAR_LAYOUT[vt][0]


def llvm_return(vt: mir.ValType | None) -> ir.Type:
    return VOID if vt is None else SCALAR_LAYOUT[vt][0]


def agg_param_slots(layout: mir.Layout) -> int:
    word_bytes = min(layout.align, mir.PTR_SIZE)
    assert layout.size > 0 and layout.size % word_bytes == 0
    return layout.size // word_bytes


def has_result_drop(main_fn: mir.Function) -> bool:
    """Whether the entry gives its caller a result to let go of."""
    return not main_fn.returns_never and (
        main_fn.ret_slot is not None or main_fn.result_rc is not None
    )


def stack_padding(params: list[ir.Type], config: vocab.BuildConfig) -> list[ir.Type]:
    """What ends a `tailcc` function's parameters on AArch64, for those that go
    on the stack.

    The function pops its stack arguments rounded up to 16 bytes, and may write
    all of that when it tail-calls another. On AArch64, LLVM has an ordinary
    call reserve only what the arguments take, so where that is an odd number
    of words, the last word the callee writes is the caller's nearest local.

    An `i128` goes on the stack at a multiple of 16 bytes, so one that comes
    last leaves no such word. Parameters that fit AArch64's eight registers of
    either kind use no stack and need none. Where it is the floats that do not
    fit, nine words that no register takes send the `i128` to the stack too.
    """
    if config.arch != "aarch64":
        return []
    floats = sum(isinstance(param, ir.FloatType | ir.DoubleType) for param in params)
    words = sum(
        param.count if isinstance(param, ir.ArrayType) else 1 for param in params
    )
    if floats > 8:
        return [ir.ArrayType(I64, 9), I128]
    return [I128] if words - floats > 8 else []


def padded(target: ir.Function, values: list[ir.Value]) -> list[ir.Value]:
    """`values`, and nothing in particular for the padding `target` takes after them."""
    return [
        *values,
        *(
            ir.Constant(param, ir.Undefined)
            for param in target.ftype.args[len(values) :]
        ),
    ]


def agg_param_type(layout: mir.Layout) -> ir.Type:
    """Word-chunked LLVM array type for passing aggregates by value across `tailcc`."""
    word_bytes = min(layout.align, mir.PTR_SIZE)
    return ir.ArrayType(ir.IntType(word_bytes * 8), agg_param_slots(layout))


def win64_tail_plan(program: mir.Program) -> tuple[dict[str, int], dict[str, int]]:
    """Plan Win64 `tailcc` slot counts and cyclic SCC padding.

    LLVM's Win64 prologue cannot shift the return address for a `tailcc` callee
    that takes more stack slots than its caller (`> 4` register slots). Padding
    each multi-function tail-call cycle to its widest member keeps every cycle
    a `musttail` jump in O(1) stack.
    """
    slots: dict[str, int] = {}
    edges: dict[str, set[str]] = {}
    for fn in program.functions:
        if fn.export is not None:
            continue
        slots[fn.name] = win64_arg_slots(fn)
        edges[fn.name] = tail_callees(fn.body)
    pad: dict[str, int] = {}
    for scc in strongly_connected_components(edges):
        if len(scc) < 2:
            continue
        widest = max(slots[name] for name in scc)
        if widest <= 4:
            continue
        for name in scc:
            if slots[name] < widest:
                pad[name] = widest - slots[name]
                slots[name] = widest
    return slots, pad


def win64_arg_slots(fn: mir.Function) -> int:
    total = 1 if fn.ret_slot is not None else 0
    for pid in fn.param_locals:
        decl = fn.locals[pid]
        total += 1 if decl.storage == "scalar" else agg_param_slots(decl.layout)
    return total


def tail_callees(stmts: tuple[mir.Stmt, ...]) -> set[str]:
    callees: set[str] = set()
    for stmt in stmts:
        match stmt:
            case mir.TailCall(callee=callee):
                callees.add(callee)
            case mir.If(then=then, otherwise=otherwise):
                callees.update(tail_callees(then))
                callees.update(tail_callees(otherwise))
            case _:
                pass
    return callees


def strongly_connected_components(
    edges: dict[str, set[str]],
) -> list[list[str]]:
    index_by_node: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    sccs: list[list[str]] = []
    next_index = 0

    def visit(node: str) -> None:
        nonlocal next_index
        index_by_node[node] = next_index
        lowlink[node] = next_index
        next_index += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in edges.get(node, ()):
            if nxt not in edges:
                continue
            if nxt not in index_by_node:
                visit(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], index_by_node[nxt])
        if lowlink[node] == index_by_node[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            sccs.append(component)

    for node in edges:
        if node not in index_by_node:
            visit(node)
    return sccs


def local_scalar(decl: mir.LocalDecl) -> tuple[ir.Type, int]:
    assert decl.storage == "scalar" and decl.layout.scalar is not None
    return SCALAR_LAYOUT[decl.layout.scalar]


def opaque(val: ir.Value) -> ir.Value:
    val.type = PTR
    return val


def alloca_opaque(
    b: ir.IRBuilder, ty: ir.Type, align: int, name: str
) -> ir.AllocaInstr:
    al = b.alloca(ty, name=name)
    al.align = align
    al.type = PTR
    return al


def byte_gep(b: ir.IRBuilder, base: ir.Value, offset: int) -> ir.Value:
    return (
        base
        if offset == 0
        else opaque(b.gep(base, [I64(offset)], inbounds=True, source_etype=I8))
    )


def element_ptr(
    b: ir.IRBuilder, base: ir.Value, index: ir.Value, stride: int
) -> ir.Value:
    return opaque(
        b.gep(base, [b.mul(index, I64(stride))], inbounds=True, source_etype=I8)
    )


def pack_layouts(
    layouts: tuple[mir.Layout, ...],
) -> tuple[tuple[int, ...], int, int]:
    offsets: list[int] = []
    offset, max_align = 0, 1
    for lay in layouts:
        offset = mir.align_up(offset, lay.align)
        offsets.append(offset)
        offset += lay.size
        max_align = max(max_align, lay.align)
    total = mir.align_up(offset, max_align) if offset else 0
    return tuple(offsets), total, max_align


def span_data(b: ir.IRBuilder, span: ir.Value) -> ir.Value:
    return b.load(span, typ=PTR, align=mir.PTR_SIZE)


def span_len(b: ir.IRBuilder, span: ir.Value) -> ir.Value:
    return b.load(byte_gep(b, span, mir.PTR_SIZE), typ=I64, align=mir.PTR_SIZE)


def span_box(b: ir.IRBuilder, span: ir.Value) -> ir.Value:
    return b.load(byte_gep(b, span, mir.PTR_SIZE * 2), typ=PTR, align=mir.PTR_SIZE)


def emit_counted_loop(
    fn: ir.Function,
    b: ir.IRBuilder,
    count: ir.Value,
    body: Callable[[ir.Value], object],
) -> None:
    """Emit `body(index)` for each index below `count`, and leave `b` after the loop."""
    entry = b.block
    assert entry is not None
    loop_bb = fn.append_basic_block("loop")
    body_bb = fn.append_basic_block("loop_body")
    after_bb = fn.append_basic_block("loop_end")
    b.branch(loop_bb)
    b.position_at_end(loop_bb)
    index = b.phi(I64, name="i")
    index.add_incoming(I64(0), entry)
    b.cbranch(b.icmp_unsigned("<", index, count), body_bb, after_bb)
    b.position_at_end(body_bb)
    body(index)
    latch = b.block
    assert latch is not None
    index.add_incoming(b.add(index, I64(1)), latch)
    b.branch(loop_bb)
    b.position_at_end(after_bb)


def load_packed_value(b: ir.IRBuilder, ptr: ir.Value, layout: mir.Layout) -> ir.Value:
    """Load a Volute value from its natural C memory representation into an SSA value."""
    if layout.scalar == "ptr":
        return b.load(ptr, typ=PTR, align=mir.PTR_SIZE)
    if layout.prim is not None:
        mem_ty, align = MEM_TYPES[layout.prim]
        raw = b.load(ptr, typ=mem_ty, align=align)
        return b.icmp_unsigned("!=", raw, I8(0)) if layout.prim == "bool" else raw
    return b.load(ptr, typ=agg_param_type(layout), align=layout.align)


def emit_inc_scalar_rc(
    fn: ir.Function, b: ir.IRBuilder, box: ir.Value, plan: mir.RcPlan
) -> None:
    match plan:
        case mir.RcArc(nullable=nullable):
            emit_inc_rc(fn, b, box, nullable=nullable, immortal=True)
        case mir.RcHostRef(nullable=nullable) | mir.RcCont(nullable=nullable):
            emit_inc_rc(fn, b, box, nullable=nullable, immortal=False)
        case _:
            raise AssertionError(f"unexpected scalar RcPlan {plan!r}")


def emit_inc_rc(
    fn: ir.Function,
    b: ir.IRBuilder,
    box: ir.Value,
    *,
    nullable: bool,
    immortal: bool = False,
) -> None:
    done_bb: ir.Block | None = None
    if nullable:
        inc_bb = fn.append_basic_block("rc_inc")
        done_bb = fn.append_basic_block("rc_done")
        b.cbranch(b.icmp_unsigned("!=", box, NULL_PTR), inc_bb, done_bb)
        b.position_at_end(inc_bb)
    rc_ptr = byte_gep(b, box, -mir.PTR_SIZE)
    if immortal:
        rc = b.load_atomic(rc_ptr, "monotonic", mir.PTR_SIZE, typ=I64)
        store_bb = fn.append_basic_block("rc_store")
        if done_bb is None:
            done_bb = fn.append_basic_block("rc_done")
        b.cbranch(b.icmp_signed(">", rc, I64(0)), store_bb, done_bb)
        b.position_at_end(store_bb)
    b.atomic_rmw("add", rc_ptr, I64(1), "monotonic")
    if done_bb is not None:
        b.branch(done_bb)
        b.position_at_end(done_bb)


def c_extern_type(abi: mir.ExternDirect) -> ir.Type:
    return I8 if abi.valtype == "i1" else llvm_scalar(abi.valtype)


def c_param_attr(prim: vocab.PrimitiveType | None) -> str | None:
    if prim in ("bool", "u8", "u16"):
        return "zeroext"
    if prim in ("i8", "i16"):
        return "signext"
    return None


def c_param_type(abi: mir.ExternDirect) -> str:
    if abi.prim is not None:
        return C_PRIM_TYPES[abi.prim]
    return C_SCALAR_TYPES[abi.valtype]


def c_abi_tag(abi: mir.ExternDirect) -> str:
    match abi.prim:
        case "bool":
            return "bool"
        case "i8":
            return "i8s"
        case "u8":
            return "i8u"
        case "i16":
            return "i16s"
        case "u16":
            return "i16u"
        case _:
            return abi.valtype


def primitive(local: mir.LocalDecl) -> vocab.PrimitiveType:
    assert local.layout.prim is not None
    return local.layout.prim


def int_width(prim: vocab.PrimitiveType) -> int:
    return 1 if prim == "bool" else vocab.INT_BITS[prim]


def scalar_constant(value: int | float | bool, vt: mir.ValType | None) -> ir.Value:
    match vt:
        case "i1":
            return I1(1 if value else 0)
        case "i8":
            return I8(int(value) & 0xFF)
        case "i16":
            return I16(int(value) & 0xFFFF)
        case "i32":
            return I32(int(value) & 0xFFFFFFFF)
        case "i64":
            return I64(int(value) & 0xFFFFFFFFFFFFFFFF)
        case "f32":
            return F32(float(value))
        case "f64":
            return F64(float(value))
        case "ptr":
            assert int(value) == 0
            return NULL_PTR
        case None:
            raise AssertionError("zero-size scalar constant")


def emit_unary(
    b: ir.IRBuilder,
    op: vocab.UnaryOperator,
    ty: vocab.PrimitiveType,
    val: ir.Value,
) -> ir.Value:
    match op:
        case "-":
            if ty in vocab.FLOATS:
                return b.fneg(val)
            return b.sub(ir.IntType(int_width(ty))(0), val)
        case "!":
            return b.xor(val, I1(1))
        case "~":
            w = int_width(ty)
            return b.xor(val, ir.IntType(w)((1 << w) - 1))


def symbol_names(program: mir.Program) -> dict[str, str]:
    used: set[str] = set(RESERVED_LINK_NAMES)
    for ext in program.externs:
        used.add(validate_link_name(ext))
    names: dict[str, str] = {}
    exported: set[str] = set()
    for fn in program.functions:
        if fn.export is not None:
            sym = f"volute_{fn.export}"
            if sym in exported or (fn.export != "main" and sym in used):
                raise InternalError(f"duplicate exported symbol {sym!r}")
            exported.add(sym)
            names[fn.name] = sym
            used.add(sym)
    for fn in program.functions:
        if fn.export is None:
            base = f"volute_{sanitize(fn.name)}"
            if base.startswith(RESERVED_LINK_PREFIXES):
                base = f"volute_fn_{sanitize(fn.name)}"
            names[fn.name] = reserve_name(base, used)
    for ext in program.externs:
        names[ext.name] = reserve_name(f"volute_ext_{sanitize(ext.name)}", used)
    return names


def reserve_name(base: str, used: set[str]) -> str:
    candidate = base
    n = 1
    while candidate in used:
        candidate = f"{base}_{n}"
        n += 1
    used.add(candidate)
    return candidate


def sanitize(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name)
    return cleaned or "fn"


def validate_link_name(ext: mir.ExternFunc) -> str:
    name = ext.link_name
    if not C_IDENTIFIER.fullmatch(name) or name in C_KEYWORDS:
        raise UserError(
            ext.loc,
            "extern-signature",
            f"extern link name {name!r} is not a valid C identifier",
        )
    if name in RESERVED_LINK_NAMES or name.startswith(RESERVED_LINK_PREFIXES):
        raise UserError(
            ext.loc,
            "extern-signature",
            f"extern link name {name!r} is reserved by the Volute runtime",
        )
    return name


def incompatible_extern(name: str, loc: Loc | None) -> UserError | InternalError:
    message = f"incompatible extern declarations for {name!r}"
    if loc is None:
        return InternalError(message)
    return UserError(loc, "extern-signature", message)
