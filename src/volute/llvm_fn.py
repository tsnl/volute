"""LLVM IR function-body emitter (`anf.Function` statements and locals)."""

import math
from dataclasses import dataclass, field

from llvmlite import ir

from . import anf, vocab
from .llvm_abi import (
    BF16,
    F32,
    I1,
    I8,
    I32,
    I64,
    NULL_PTR,
    PTR,
    agg_param_type,
    alloca_opaque,
    byte_gep,
    element_ptr,
    emit_counted_loop,
    emit_dec_rc,
    emit_inc_scalar_rc,
    emit_unary,
    int_width,
    load_packed_value,
    local_scalar,
    primitive,
    returns_in_slot,
    scalar_constant,
    span_box,
    span_data,
    span_len,
)
from .llvm_rc import RcEmitter
from .llvm_rt import Runtime

__all__ = ["emit_function"]


#
# Public API
#


def emit_function(
    rt: Runtime, rc: RcEmitter, fn: anf.Function, ir_fn: ir.Function
) -> None:
    """Lower one ANF function into `ir_fn`."""
    FunctionEmitter(rt, rc, fn, ir_fn).emit()


#
# Function locals and ANF statements
#


@dataclass
class FunctionEmitter:
    rt: Runtime
    rc: RcEmitter
    fn: anf.Function
    ir_fn: ir.Function
    b: ir.IRBuilder = field(init=False)
    param_vals: dict[int, ir.Value] = field(default_factory=dict)
    allocas: dict[int, ir.AllocaInstr] = field(default_factory=dict)

    def emit(self) -> None:
        entry = self.ir_fn.append_basic_block("entry")
        self.b = ir.IRBuilder(entry)
        ir_args = iter(self.ir_fn.args)
        if self.fn.ret_slot is not None:
            self.param_vals[self.fn.ret_slot] = next(ir_args)
        slot_params: list[tuple[int, ir.Value]] = []
        for pid, ir_arg in zip(self.fn.param_locals, ir_args, strict=False):
            if self.fn.locals[pid].storage == "scalar":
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
                al = alloca_opaque(self.b, PTR, anf.PTR_SIZE, name)
            else:
                ty, align = local_scalar(decl)
                al = alloca_opaque(self.b, ty, align, name)
            self.allocas[decl.id] = al

        for pid, ir_arg in slot_params:
            decl = self.fn.locals[pid]
            self.b.store(ir_arg, self.allocas[pid], align=decl.layout.align)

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

    def _slot(self, lid: int) -> ir.Value:
        if lid in self.param_vals:
            return self.param_vals[lid]
        if self.fn.locals[lid].storage == "view":
            return self.b.load(self.allocas[lid], typ=PTR, align=anf.PTR_SIZE)
        return self.allocas[lid]

    def _statements(self, stmts: tuple[anf.Stmt, ...]) -> None:
        loc = self.fn.locals
        b = self.b
        for stmt in stmts:
            if self._terminated():
                return
            match stmt:
                case anf.ConstScalar(d, value):
                    self._store_local(d, scalar_constant(value, loc[d].layout.scalar))
                case anf.ConstBytes(d, content):
                    data_ptr: ir.Value = (
                        self.rt.constant(content, 1) if content else NULL_PTR
                    )
                    self._write_span_desc(d, data_ptr, I64(len(content)), NULL_PTR)
                case anf.ConstArc(d, content, box_id):
                    self._store_local(d, self.rt.const_arc(b, content, box_id))
                case anf.InitBytes(d, data):
                    if not any(data):
                        b.call(
                            self.rt.linked("llvm.memset.p0.i64"),
                            [self._slot(d), I8(0), I64(len(data)), I1(0)],
                        )
                    else:
                        src = self.rt.constant(data, loc[d].layout.align)
                        b.call(
                            self.rt.linked("llvm.memcpy.p0.p0.i64"),
                            [self._slot(d), src, I64(len(data)), I1(0)],
                        )
                case anf.Move(d, s):
                    if loc[d].storage == "scalar":
                        self._store_local(d, self._val(s))
                    elif loc[d].layout.size:
                        b.call(
                            self.rt.linked("llvm.memmove.p0.p0.i64"),
                            [
                                self._slot(d),
                                self._slot(s),
                                I64(loc[d].layout.size),
                                I1(0),
                            ],
                        )
                case anf.Retain(s):
                    plan = loc[s].layout.rc
                    assert plan is not None
                    if loc[s].storage == "scalar":
                        emit_inc_scalar_rc(self.ir_fn, b, self._val(s), plan)
                    else:
                        b.call(
                            self.rc.rc_helper(plan, True),
                            [self._slot(s)],
                            cconv="tailcc",
                        )
                case anf.Drop(s):
                    self._emit_drop_local(s)
                case anf.Unary(d, op, s):
                    self._store_local(
                        d, emit_unary(b, op, primitive(loc[d]), self._val(s))
                    )
                case anf.Binary(d, op, left, right):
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
                case anf.Convert(d, s):
                    self._store_local(
                        d, self._emit_convert(loc[s], loc[d], self._val(s))
                    )
                case anf.LoadTag(d, s):
                    null_tag = loc[s].layout.nullable_null_tag
                    if null_tag is not None:
                        is_null = b.icmp_unsigned("==", self._val(s), NULL_PTR)
                        self._store_local(
                            d, b.select(is_null, I32(null_tag), I32(1 - null_tag))
                        )
                    else:
                        self._store_local(d, b.load(self._slot(s), typ=I32, align=4))
                case anf.Project(d, s, off):
                    if d is not None:
                        if loc[s].storage == "scalar":
                            val = self._val(s)
                            self._store_local(d, val)
                            dst_rc = loc[d].layout.rc
                            if dst_rc is not None:
                                emit_inc_scalar_rc(self.ir_fn, b, val, dst_rc)
                        else:
                            self._copy_and_retain(d, byte_gep(b, self._slot(s), off))
                case anf.IndexLoad(d, s, idx_lid, stride, arr_len):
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
                case anf.Assemble(d, tag, fields):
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
                case anf.AllocArc(d, src, box_id, reuse):
                    self._emit_alloc_arc(d, src, box_id, reuse)
                case anf.BorrowArc(d, src):
                    b.store(self._val(src), self.allocas[d], align=anf.PTR_SIZE)
                case anf.DropReuse(tok, src, box_id):
                    self._emit_drop_reuse(tok, src, box_id)
                case anf.ArrayToSpan(d, src, length, span_id):
                    self._emit_array_to_span(d, src, length, span_id)
                case anf.SpanAlloc(d, count_lid, fill, span_id):
                    self._emit_span_alloc(d, count_lid, fill, span_id)
                case anf.SpanLen(d, s):
                    self._store_local(d, span_len(b, self._slot(s)))
                case anf.SpanRaw(d, s):
                    self._store_local(d, span_data(b, self._slot(s)))
                case anf.SpanSubspan(d, s, start_lid, len_lid, span_id):
                    self._emit_span_subspan(d, s, start_lid, len_lid, span_id)
                case anf.SpanSet(d, s, idx_lid, val_lid, span_id):
                    self._emit_span_set(d, s, idx_lid, val_lid, span_id)
                case anf.Call(d, callee, args, _, returns_never):
                    self._emit_call(
                        d, callee, args, tail=False, returns_never=returns_never
                    )
                case anf.TailCall(callee, args):
                    self._emit_call(self.fn.ret_slot, callee, args, tail=True)
                case anf.WriteArcHole(
                    next_out, out_ptr, box_id, tag, fields, hole_off, reuse
                ):
                    box = self._emit_alloc_arc_ptr(box_id, reuse)
                    if tag is not None:
                        b.store(I32(tag), box, align=4)
                    for off, src in fields:
                        self._store_value(byte_gep(b, box, off), src)
                    hole_ptr = byte_gep(b, box, hole_off)
                    b.store(NULL_PTR, hole_ptr, align=anf.PTR_SIZE)
                    b.store(box, self._val(out_ptr), align=anf.PTR_SIZE)
                    self._store_local(next_out, hole_ptr)
                case anf.StoreArc(out_ptr, src):
                    b.store(self._val(src), self._val(out_ptr), align=anf.PTR_SIZE)
                case anf.CallInto(d, callee, args):
                    self._emit_call_into(d, callee, args)
                case anf.If(cond, yes, no):
                    self._emit_if(cond, yes, no)
                case anf.Return(s):
                    if s is None:
                        b.ret_void()
                    else:
                        b.ret(self._val(s))
                case anf.Unreachable():
                    b.call(self.rt.linked("llvm.trap"), [])
                    b.unreachable()

    def _emit_drop_local(self, lid: int) -> None:
        decl = self.fn.locals[lid]
        plan = decl.layout.rc
        assert plan is not None
        b = self.b
        if decl.storage == "scalar":
            b.call(self.rc.scalar_drop_fn(plan), [self._val(lid)], cconv="tailcc")
        else:
            b.call(self.rc.rc_helper(plan, False), [self._slot(lid)], cconv="tailcc")

    def _alloc_box_payload(self, desc: anf.BoxDesc) -> ir.Value:
        base = self.b.call(
            self.rt.linked("volute_alloc"),
            [
                I64(desc.header + desc.payload.size),
                I64(desc.header),
                self.rt.c_string(desc.name),
            ],
        )
        return byte_gep(self.b, base, desc.header)

    def _emit_alloc_arc_ptr(self, box_id: int, reuse: int | None) -> ir.Value:
        """Obtain a fresh or reused `Arc(T)` payload pointer with `rc = 1`."""
        b = self.b
        desc = self.rt.program.boxes[box_id]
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
        b.store(I64(1), byte_gep(b, payload_ptr, -anf.PTR_SIZE), align=anf.PTR_SIZE)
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
        payload_rc = self.rt.program.boxes[box_id].payload.rc
        p = self._val(src)
        shared_bb = emit_dec_rc(self.ir_fn, b, p, nullable=False, immortal=True)
        done_bb = self.ir_fn.append_basic_block("reuse_done")
        if payload_rc is not None:
            b.call(self.rc.rc_helper(payload_rc, False), [p], cconv="tailcc")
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
                val = b.load(src_ptr, typ=PTR, align=anf.PTR_SIZE)
                self._store_local(dst, val)
                if layout.rc is not None:
                    emit_inc_scalar_rc(self.ir_fn, b, val, layout.rc)
            else:
                self._store_local(dst, load_packed_value(b, src_ptr, layout))
        else:
            if layout.size:
                b.call(
                    self.rt.linked("llvm.memmove.p0.p0.i64"),
                    [self._slot(dst), src_ptr, I64(layout.size), I1(0)],
                )
            if layout.rc is not None:
                b.call(
                    self.rc.rc_helper(layout.rc, True),
                    [self._slot(dst)],
                    cconv="tailcc",
                )

    def _store_value(self, dst_ptr: ir.Value, src: int) -> None:
        decl = self.fn.locals[src]
        layout = decl.layout
        if layout.scalar == "ptr":
            self.b.store(self._val(src), dst_ptr, align=anf.PTR_SIZE)
        elif layout.prim is not None:
            val = self._val(src)
            if layout.prim == "bool":
                val = self.b.zext(val, I8)
            self.b.store(val, dst_ptr, align=layout.align)
        elif layout.size:
            self.b.call(
                self.rt.linked("llvm.memmove.p0.p0.i64"),
                [dst_ptr, self._slot(src), I64(layout.size), I1(0)],
            )

    def _alloc_span_buf(self, count: ir.Value, desc: anf.SpanBufDesc) -> ir.Value:
        b = self.b
        elem_size = desc.element.size
        # Overflow-safe byte count: `count <= (UINT64_MAX - header) / elem_size`.
        max_count = ((1 << 64) - 1 - desc.header) // elem_size
        self._trap_if(b.icmp_unsigned(">", count, I64(max_count)), "span_ovf")
        total = b.add(I64(desc.header), b.mul(count, I64(elem_size)))
        base = b.call(
            self.rt.linked("volute_alloc"),
            [total, I64(desc.header), self.rt.c_string(f"Span<{desc.name}>")],
        )
        box = byte_gep(b, base, desc.header)
        b.store(count, byte_gep(b, box, -(anf.PTR_SIZE * 2)), align=anf.PTR_SIZE)
        b.store(I64(1), byte_gep(b, box, -anf.PTR_SIZE), align=anf.PTR_SIZE)
        return box

    def _write_span_desc(
        self, dst: int, data: ir.Value, length: ir.Value, box: ir.Value
    ) -> None:
        base = self._slot(dst)
        self.b.store(data, base, align=anf.PTR_SIZE)
        self.b.store(length, byte_gep(self.b, base, anf.PTR_SIZE), align=anf.PTR_SIZE)
        self.b.store(box, byte_gep(self.b, base, anf.PTR_SIZE * 2), align=anf.PTR_SIZE)

    def _emit_array_to_span(
        self, dst: int, src: int | None, length: int, span_id: int
    ) -> None:
        desc = self.rt.program.span_bufs[span_id]
        if length == 0 or desc.element.size == 0 or src is None:
            self._write_span_desc(dst, NULL_PTR, I64(length), NULL_PTR)
            return
        box = self._alloc_span_buf(I64(length), desc)
        self.b.call(
            self.rt.linked("llvm.memcpy.p0.p0.i64"),
            [box, self._slot(src), I64(length * desc.element.size), I1(0)],
        )
        self._write_span_desc(dst, box, I64(length), box)

    def _emit_span_alloc(
        self, dst: int, count_lid: int, fill: int | None, span_id: int
    ) -> None:
        b = self.b
        desc = self.rt.program.span_bufs[span_id]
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
                    self.rc.rc_helper(desc.element.rc, True),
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
        desc = self.rt.program.span_bufs[span_id]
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
        b.call(self.rc.drop_span_fn(span_id), [box], cconv="tailcc")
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
        desc = self.rt.program.span_bufs[span_id]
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
            byte_gep(b, box, -anf.PTR_SIZE), "acquire", anf.PTR_SIZE, typ=I64
        )
        b.cbranch(b.icmp_unsigned("==", rc, I64(1)), unique_bb, cow_bb)

        # Unique fast path: drop old element at `data[idx]`, write `val` in place.
        b.position_at_end(unique_bb)
        elem_size = desc.element.size
        target_ptr = element_ptr(b, data, idx, elem_size)
        if desc.element.rc is not None:
            b.call(
                self.rc.rc_helper(desc.element.rc, False),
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
        b.call(self.rt.linked("llvm.memcpy.p0.p0.i64"), [fresh, data, byte_len, I1(0)])
        if desc.element.rc is not None:
            elem_ret = self.rc.rc_helper(desc.element.rc, True)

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
        b.call(self.rc.drop_span_fn(span_id), [box], cconv="tailcc")
        self._write_span_desc(dst, fresh, length, fresh)
        b.branch(done_bb)

        b.position_at_end(done_bb)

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
        returns_never: bool = False,
    ) -> None:
        b = self.b
        callee_def = self.rt.callees[callee]
        values = self._marshal_call_args(
            args, is_extern=isinstance(callee_def, anf.ExternFunc)
        )
        if returns_in_slot(callee_def):
            assert dst is not None
            values.insert(0, self._slot(dst))
        if tail:
            res = self.rt.tail_call(b, self.fn.name, callee, values)
            if self.fn.result_scalar is not None:
                b.ret(res)
            else:
                b.ret_void()
            return
        res = self.rt.call(b, callee, values)
        if returns_never:
            b.unreachable()
        elif dst is not None and not returns_in_slot(callee_def):
            self._store_local(dst, res)

    def _emit_call_into(self, dst: int, callee: str, args: tuple[int, ...]) -> None:
        self.b.store(NULL_PTR, self.allocas[dst], align=anf.PTR_SIZE)
        values = [self.allocas[dst], *self._marshal_call_args(args, is_extern=False)]
        self.rt.call(self.b, callee, values)

    def _emit_if(
        self, cond: int, yes: tuple[anf.Stmt, ...], no: tuple[anf.Stmt, ...]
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
        self.b.call(self.rt.linked("llvm.trap"), [])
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
        self, source: anf.LocalDecl, target: anf.LocalDecl, val: ir.Value
    ) -> ir.Value:
        src, dst = primitive(source), primitive(target)
        if src == dst:
            return val
        if src in vocab.FLOATS and dst in vocab.FLOATS:
            return self._emit_float_convert(source, target, val)
        b = self.b
        _, src_size = local_scalar(source)
        dst_ty, dst_size = local_scalar(target)
        if src in vocab.FLOATS:
            sat_fn = self.rt.fptoint_sat_fn(
                dst in vocab.SIGNED, source.layout.scalar, target.layout.scalar
            )
            return b.call(sat_fn, [val])
        if dst in vocab.FLOATS:
            return (
                b.sitofp(val, dst_ty) if src in vocab.SIGNED else b.uitofp(val, dst_ty)
            )
        if dst_size < src_size:
            return b.trunc(val, dst_ty)
        if dst_size > src_size:
            return b.sext(val, dst_ty) if src in vocab.SIGNED else b.zext(val, dst_ty)
        return val

    def _emit_float_convert(
        self, source: anf.LocalDecl, target: anf.LocalDecl, val: ir.Value
    ) -> ir.Value:
        converted = self._emit_float_resize(source, target, val)
        if primitive(target) != "bf16":
            return converted
        # Optimizing for AArch64, LLVM rounds to a `bfloat` by adding to its
        # bits, and looks for a NaN first only in a `float` that may signal, so
        # a quiet NaN whose payload is nearly full carries into a zero.
        is_nan = self.b.fcmp_unordered("uno", val, val)
        return self.b.select(is_nan, ir.Constant(BF16, math.nan), converted)

    def _emit_float_resize(
        self, source: anf.LocalDecl, target: anf.LocalDecl, val: ir.Value
    ) -> ir.Value:
        b = self.b
        _, src_size = local_scalar(source)
        dst_ty, dst_size = local_scalar(target)
        if dst_size == src_size:
            # LLVM converts between `half` and `bfloat` only through a wider type.
            return b.fptrunc(b.fpext(val, F32), dst_ty)
        return b.fpext(val, dst_ty) if dst_size > src_size else b.fptrunc(val, dst_ty)
