"""LLVM primitive types, target data layouts, C ABI tables, and pure IR helpers."""

import re
from collections.abc import Callable, Mapping, Sequence

from llvmlite import ir

from . import anf, vocab
from .excepts import InternalError, UserError
from .source import Loc

__all__ = [
    "C_SCALAR_TYPES",
    "DATA_LAYOUTS",
    "F32",
    "F64",
    "HANDLE_RELEASE",
    "HOST_REF_HEADER",
    "HOST_REF_SIZE",
    "I1",
    "I8",
    "I32",
    "I64",
    "LINKED",
    "LP_TY",
    "MUST_TAIL",
    "NO_TAIL",
    "NULL_PTR",
    "PTR",
    "VOID",
    "Callee",
    "VoluteFunction",
    "agg_param_type",
    "alloca_opaque",
    "byte_gep",
    "c_abi_tag",
    "c_param_attr",
    "c_param_type",
    "element_ptr",
    "emit_call",
    "emit_counted_loop",
    "emit_dec_rc",
    "emit_inc_rc",
    "emit_inc_scalar_rc",
    "emit_unary",
    "has_result_drop",
    "incompatible_extern",
    "int_width",
    "llvm_fn_return",
    "llvm_scalar",
    "load_packed_value",
    "load_reg_return",
    "local_scalar",
    "may_unwind",
    "memory_scalar",
    "pack_layouts",
    "padded",
    "param_types",
    "primitive",
    "reg_return_type",
    "returns_in_slot",
    "scalar_constant",
    "span_box",
    "span_data",
    "span_len",
    "stack_padding",
    "store_reg_return",
    "symbol_names",
    "validate_link_name",
    "win64_tail_plan",
]


#
# Public API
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

SCALAR_LAYOUT: Mapping[anf.ValType, tuple[ir.Type, int]] = {
    "i1": (I1, 1),
    "i8": (I8, 1),
    "i16": (I16, 2),
    "i32": (I32, 4),
    "i64": (I64, 8),
    "f32": (F32, 4),
    "f64": (F64, 8),
    "ptr": (PTR, anf.PTR_SIZE),
}

C_SCALAR_TYPES: Mapping[anf.ValType | None, str] = {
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

# What emitted code calls and does not define: intrinsics of LLVM, and the
# functions of the runtime, as volute_runtime.h and volute_fiber.h declare
# them. Each has its result, its parameters, and whether it never unwinds.
LINKED: Mapping[str, tuple[ir.Type, tuple[ir.Type, ...], bool]] = {
    "llvm.trap": (VOID, (), False),
    "llvm.memcpy.p0.p0.i64": (VOID, (PTR, PTR, I64, I1), False),
    "llvm.memmove.p0.p0.i64": (VOID, (PTR, PTR, I64, I1), False),
    "llvm.memset.p0.i64": (VOID, (PTR, I8, I64, I1), False),
    "volute_alloc": (PTR, (I64, I64, PTR), True),
    "volute_free": (VOID, (PTR,), True),
    "volute_release_host_ref": (VOID, (PTR,), True),
    "volute_fiber_suspend": (VOID, (PTR, PTR, PTR), False),
    "volute_task_start": (PTR, (PTR, I64, I64, I64, PTR, PTR), True),
    "volute_task_run": (VOID, (PTR,), False),
    "volute_cont_resume": (VOID, (PTR, PTR, I64, PTR), False),
    "volute_cont_bind": (PTR, (PTR, PTR, I64, I64, PTR), True),
    "volute_cont_drop": (VOID, (PTR,), True),
}

RESERVED_LINK_NAMES: frozenset[str] = frozenset(
    (
        *LINKED,
        "main",
        "volute_main",
        "volute_main_result_drop",
        "volute_run",
        "volute_report_leaks",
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

# What the runtime lets go of each kind of handle with.
HANDLE_RELEASE: Mapping[anf.HandleKind, str] = {
    "host_ref": "volute_release_host_ref",
    "cont": "volute_cont_drop",
}

HOST_REF_SIZE = anf.PTR_SIZE * 2
HOST_REF_HEADER = anf.PTR_SIZE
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
# ABI, layout, and IR helpers
#


def llvm_scalar(vt: anf.ValType | None) -> ir.Type:
    assert vt is not None
    return SCALAR_LAYOUT[vt][0]


def llvm_return(vt: anf.ValType | None) -> ir.Type:
    return VOID if vt is None else SCALAR_LAYOUT[vt][0]


# Internal `tailcc` functions return aggregates up to 3 words (24 bytes:
# RAX/RDX/RCX on x86-64, X0-X2 on AArch64) directly in registers instead of
# through a caller-supplied stack slot.
REG_RETURN_MAX_BYTES = anf.PTR_SIZE * 3
REG_RETURN_MAX_CHUNKS = 3


def reg_return_chunks(
    layout: anf.Layout,
) -> tuple[tuple[int, ir.IntType, int], ...] | None:
    """`(offset, int_type, align)` chunks packing `layout` into return registers."""
    if layout.size == 0 or layout.size > REG_RETURN_MAX_BYTES:
        return None
    chunks: list[tuple[int, ir.IntType, int]] = []
    offset = 0
    remaining = layout.size
    for width in (8, 4, 2, 1):
        while remaining >= width:
            chunks.append((offset, ir.IntType(width * 8), min(layout.align, width)))
            offset += width
            remaining -= width
    return tuple(chunks) if len(chunks) <= REG_RETURN_MAX_CHUNKS else None


def reg_return_type(fn: anf.Function) -> ir.Type | None:
    """Register return type for an internal aggregate-returning `fn`, or `None`."""
    if fn.export is not None or fn.ret_slot is None:
        return None
    chunks = reg_return_chunks(fn.locals[fn.ret_slot].layout)
    if chunks is None:
        return None
    if len(chunks) == 1:
        return chunks[0][1]
    return ir.LiteralStructType([ty for _, ty, _ in chunks])


def llvm_fn_return(fn: anf.Function) -> ir.Type:
    reg_ty = reg_return_type(fn)
    return reg_ty if reg_ty is not None else llvm_return(fn.result_scalar)


def load_reg_return(
    b: ir.IRBuilder, ptr: ir.Value, layout: anf.Layout, ret_ty: ir.Type
) -> ir.Value:
    """Pack an aggregate at `ptr` into its register return SSA value."""
    chunks = reg_return_chunks(layout)
    assert chunks is not None
    if len(chunks) == 1:
        off, ty, align = chunks[0]
        return b.load(byte_gep(b, ptr, off), typ=ty, align=align)
    agg: ir.Value = ir.Constant(ret_ty, ir.Undefined)
    for index, (off, ty, align) in enumerate(chunks):
        part = b.load(byte_gep(b, ptr, off), typ=ty, align=align)
        agg = b.insert_value(agg, part, index)
    return agg


def store_reg_return(
    b: ir.IRBuilder, ptr: ir.Value, layout: anf.Layout, value: ir.Value
) -> None:
    """Unpack a register return SSA `value` into the destination slot at `ptr`."""
    chunks = reg_return_chunks(layout)
    assert chunks is not None
    if len(chunks) == 1:
        off, _, align = chunks[0]
        b.store(value, byte_gep(b, ptr, off), align=align)
        return
    for index, (off, _, align) in enumerate(chunks):
        b.store(b.extract_value(value, index), byte_gep(b, ptr, off), align=align)


def memory_scalar(vt: anf.ValType | None) -> ir.Type:
    """The scalar as memory and C hold it: a `bool` is a byte there."""
    return I8 if vt == "i1" else llvm_scalar(vt)


type Callee = anf.Function | anf.ExternFunc


def returns_in_slot(callee: Callee) -> bool:
    """Whether a call of `callee` passes where its result goes."""
    if isinstance(callee, anf.ExternFunc):
        return callee.returns_aggregate
    return callee.ret_slot is not None and reg_return_type(callee) is None


def may_unwind(callee: Callee) -> bool:
    """Whether a call of `callee` needs a way to unwind: it may suspend its task."""
    return isinstance(callee, anf.Function) and not callee.never_suspends


def param_types(fn: anf.Function) -> list[ir.Type]:
    """What `fn` takes: where its result goes, if that is a slot, then its
    parameters."""
    result = [PTR] if returns_in_slot(fn) else []
    return [*result, *(param_type(fn.locals[pid]) for pid in fn.param_locals)]


def param_type(decl: anf.LocalDecl) -> ir.Type:
    if decl.storage == "scalar":
        return llvm_scalar(decl.layout.scalar)
    return agg_param_type(decl.layout)


def argument_words(params: Sequence[ir.Type]) -> int:
    """The words that arguments of `params` take: an aggregate is an array of them."""
    return sum(
        param.count if isinstance(param, ir.ArrayType) else 1 for param in params
    )


def has_result_drop(main_fn: anf.Function) -> bool:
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
    if floats > 8:
        return [ir.ArrayType(I64, 9), I128]
    return [I128] if argument_words(params) - floats > 8 else []


def padded(target: ir.Function, values: list[ir.Value]) -> list[ir.Value]:
    """`values`, and nothing in particular for the padding `target` takes after them."""
    return [
        *values,
        *(
            ir.Constant(param, ir.Undefined)
            for param in target.ftype.args[len(values) :]
        ),
    ]


def emit_call(
    b: ir.IRBuilder,
    target: ir.Function,
    values: list[ir.Value],
    *,
    tail: bool | str = False,
) -> ir.CallInstr:
    """A call of `target` as it is declared."""
    return b.call(
        target,
        padded(target, values),
        cconv=target.calling_convention or None,
        tail=tail,
    )


def agg_param_type(layout: anf.Layout) -> ir.Type:
    """Word-chunked LLVM array type for passing aggregates by value across `tailcc`."""
    word_bytes = min(layout.align, anf.PTR_SIZE)
    assert layout.size > 0 and layout.size % word_bytes == 0
    return ir.ArrayType(ir.IntType(word_bytes * 8), layout.size // word_bytes)


def win64_tail_plan(program: anf.Program) -> tuple[dict[str, int], dict[str, int]]:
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
        slots[fn.name] = argument_words(param_types(fn))
        edges[fn.name] = {
            stmt.callee
            for stmt in anf.statements(fn.body)
            if isinstance(stmt, anf.TailCall)
        }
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


def local_scalar(decl: anf.LocalDecl) -> tuple[ir.Type, int]:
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
    layouts: tuple[anf.Layout, ...],
) -> tuple[tuple[int, ...], int, int]:
    offsets: list[int] = []
    offset, max_align = 0, 1
    for lay in layouts:
        offset = anf.align_up(offset, lay.align)
        offsets.append(offset)
        offset += lay.size
        max_align = max(max_align, lay.align)
    total = anf.align_up(offset, max_align) if offset else 0
    return tuple(offsets), total, max_align


def span_data(b: ir.IRBuilder, span: ir.Value) -> ir.Value:
    return b.load(span, typ=PTR, align=anf.PTR_SIZE)


def span_len(b: ir.IRBuilder, span: ir.Value) -> ir.Value:
    return b.load(byte_gep(b, span, anf.PTR_SIZE), typ=I64, align=anf.PTR_SIZE)


def span_box(b: ir.IRBuilder, span: ir.Value) -> ir.Value:
    return b.load(byte_gep(b, span, anf.PTR_SIZE * 2), typ=PTR, align=anf.PTR_SIZE)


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


def load_packed_value(b: ir.IRBuilder, ptr: ir.Value, layout: anf.Layout) -> ir.Value:
    """Load a Volute value from its natural C memory representation into an SSA value."""
    if layout.scalar == "ptr":
        return b.load(ptr, typ=PTR, align=anf.PTR_SIZE)
    if layout.prim is not None:
        raw = b.load(ptr, typ=memory_scalar(layout.scalar), align=layout.align)
        return b.icmp_unsigned("!=", raw, I8(0)) if layout.prim == "bool" else raw
    return b.load(ptr, typ=agg_param_type(layout), align=layout.align)


def emit_inc_scalar_rc(
    fn: ir.Function,
    b: ir.IRBuilder,
    box: ir.Value,
    plan: anf.RcPlan,
    *,
    boxes: tuple[anf.BoxDesc, ...] = (),
) -> None:
    match plan:
        case anf.RcArc(box_id=bid, nullable=nullable):
            atomic = boxes[bid].atomic if boxes else True
            emit_inc_rc(fn, b, box, nullable=nullable, immortal=True, atomic=atomic)
        case anf.RcHandle(nullable=nullable):
            emit_inc_rc(fn, b, box, nullable=nullable, immortal=False, atomic=True)
        case _:
            raise AssertionError(f"unexpected scalar RcPlan {plan!r}")


def emit_inc_rc(
    fn: ir.Function,
    b: ir.IRBuilder,
    box: ir.Value,
    *,
    nullable: bool,
    immortal: bool = False,
    atomic: bool = True,
) -> None:
    done_bb: ir.Block | None = None
    if nullable:
        inc_bb = fn.append_basic_block("rc_inc")
        done_bb = fn.append_basic_block("rc_done")
        b.cbranch(b.icmp_unsigned("!=", box, NULL_PTR), inc_bb, done_bb)
        b.position_at_end(inc_bb)
    rc_ptr = byte_gep(b, box, -anf.PTR_SIZE)
    if atomic:
        if immortal:
            rc = b.load_atomic(rc_ptr, "monotonic", anf.PTR_SIZE, typ=I64)
            store_bb = fn.append_basic_block("rc_store")
            if done_bb is None:
                done_bb = fn.append_basic_block("rc_done")
            b.cbranch(b.icmp_signed(">", rc, I64(0)), store_bb, done_bb)
            b.position_at_end(store_bb)
        b.atomic_rmw("add", rc_ptr, I64(1), "monotonic")
    else:
        rc = b.load(rc_ptr, typ=I64, align=anf.PTR_SIZE)
        if immortal:
            store_bb = fn.append_basic_block("rc_store")
            if done_bb is None:
                done_bb = fn.append_basic_block("rc_done")
            b.cbranch(b.icmp_signed(">", rc, I64(0)), store_bb, done_bb)
            b.position_at_end(store_bb)
        b.store(b.add(rc, I64(1)), rc_ptr, align=anf.PTR_SIZE)
    if done_bb is not None:
        b.branch(done_bb)
        b.position_at_end(done_bb)


def emit_dec_rc(
    fn: ir.Function,
    b: ir.IRBuilder,
    box: ir.Value,
    *,
    nullable: bool,
    immortal: bool = False,
    atomic: bool = True,
) -> ir.Block:
    """Give up one reference to `box`. Leaves `b` where that was the last one,
    and returns the block that goes on where it was not."""
    last_bb = fn.append_basic_block("rc_last")
    kept_bb = fn.append_basic_block("rc_kept")
    if nullable:
        dec_bb = fn.append_basic_block("rc_dec")
        b.cbranch(b.icmp_unsigned("!=", box, NULL_PTR), dec_bb, kept_bb)
        b.position_at_end(dec_bb)
    rc_ptr = byte_gep(b, box, -anf.PTR_SIZE)
    if atomic:
        if immortal:
            rc = b.load_atomic(rc_ptr, "monotonic", anf.PTR_SIZE, typ=I64)
            many_bb = fn.append_basic_block("rc_many")
            sub_bb = fn.append_basic_block("rc_sub")
            b.cbranch(b.icmp_unsigned("==", rc, I64(1)), last_bb, many_bb)
            b.position_at_end(many_bb)
            b.cbranch(b.icmp_signed(">", rc, I64(1)), sub_bb, kept_bb)
            b.position_at_end(sub_bb)
        old = b.atomic_rmw("sub", rc_ptr, I64(1), "release")
        b.cbranch(b.icmp_unsigned("==", old, I64(1)), last_bb, kept_bb)
        b.position_at_end(last_bb)
        b.fence("acquire")
        return kept_bb
    rc = b.load(rc_ptr, typ=I64, align=anf.PTR_SIZE)
    sub_bb = fn.append_basic_block("rc_sub")
    if immortal:
        many_bb = fn.append_basic_block("rc_many")
        b.cbranch(b.icmp_unsigned("==", rc, I64(1)), last_bb, many_bb)
        b.position_at_end(many_bb)
        b.cbranch(b.icmp_signed(">", rc, I64(1)), sub_bb, kept_bb)
    else:
        b.cbranch(b.icmp_unsigned("==", rc, I64(1)), last_bb, sub_bb)
    b.position_at_end(sub_bb)
    b.store(b.sub(rc, I64(1)), rc_ptr, align=anf.PTR_SIZE)
    b.branch(kept_bb)
    b.position_at_end(last_bb)
    return kept_bb


def c_param_attr(prim: vocab.PrimitiveType | None) -> str | None:
    if prim in ("bool", "u8", "u16"):
        return "zeroext"
    if prim in ("i8", "i16"):
        return "signext"
    return None


def c_param_type(abi: anf.ExternDirect) -> str:
    if abi.prim is not None:
        return C_PRIM_TYPES[abi.prim]
    return C_SCALAR_TYPES[abi.valtype]


def c_abi_tag(abi: anf.ExternDirect) -> str:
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


def primitive(local: anf.LocalDecl) -> vocab.PrimitiveType:
    assert local.layout.prim is not None
    return local.layout.prim


def int_width(prim: vocab.PrimitiveType) -> int:
    return 1 if prim == "bool" else vocab.INT_BITS[prim]


def scalar_constant(value: int | float | bool, vt: anf.ValType | None) -> ir.Value:
    assert vt is not None, "zero-size scalar constant"
    ty, size = SCALAR_LAYOUT[vt]
    match vt:
        case "i1":
            return ir.Constant(ty, 1 if value else 0)
        case "f32" | "f64":
            return ir.Constant(ty, float(value))
        case "ptr":
            assert int(value) == 0
            return NULL_PTR
        case _:
            return ir.Constant(ty, int(value) & ((1 << size * 8) - 1))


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


def symbol_names(program: anf.Program) -> dict[str, str]:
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


def validate_link_name(ext: anf.ExternFunc) -> str:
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
