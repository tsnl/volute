"""LLVM Perceus retain/drop/reuse helper and coroutine thunk emitter."""

from dataclasses import dataclass, field

from llvmlite import ir

from . import anf
from .llvm_abi import (
    HOST_REF_HEADER,
    I32,
    I64,
    MUST_TAIL,
    NULL_PTR,
    PTR,
    byte_gep,
    element_ptr,
    emit_counted_loop,
    emit_inc_rc,
    emit_inc_scalar_rc,
    load_packed_value,
    pack_layouts,
    padded,
    span_box,
)
from .llvm_rt import Runtime

__all__ = ["RcEmitter"]


#
# Public API
#


@dataclass
class RcEmitter:
    """Lazily emits and caches Perceus retain/drop/reuse helpers and coroutine thunks."""

    rt: Runtime
    rc_helpers: dict[tuple[anf.RcPlan, bool], ir.Function] = field(default_factory=dict)
    arc_drop_fns: dict[int, ir.Function] = field(default_factory=dict)
    span_drop_fns: dict[int, ir.Function] = field(default_factory=dict)
    reuse_drop_fns: dict[int, ir.Function] = field(default_factory=dict)
    host_ref_drop_fn: ir.Function | None = None
    cont_drop_fn: ir.Function | None = None
    c_drop_thunks: dict[anf.RcPlan, ir.Function] = field(default_factory=dict)
    task_entry_thunks: dict[tuple[str, anf.Layout], ir.Function] = field(
        default_factory=dict
    )
    await_thunks: dict[tuple[str, tuple[anf.Layout, ...]], ir.Function] = field(
        default_factory=dict
    )

    def scalar_drop_fn(self, plan: anf.RcPlan) -> ir.Function:
        """The function that drops what a pointer counted by `plan` refers to."""
        match plan:
            case anf.RcArc(box_id=bid):
                return self.drop_arc_fn(bid)
            case anf.RcHostRef():
                return self.drop_host_ref_fn()
            case anf.RcCont():
                return self.drop_cont_fn()
            case anf.RcReuse(box_id=bid):
                return self.drop_reuse_fn(bid)
            case _:
                raise AssertionError(f"unexpected scalar RcPlan {plan!r}")

    def drop_arc_fn(self, box_id: int) -> ir.Function:
        if box_id in self.arc_drop_fns:
            return self.arc_drop_fns[box_id]
        desc = self.rt.program.boxes[box_id]
        fn = self.rt.internal_fn(f"volute_drop_arc_{box_id}", [PTR])
        self.arc_drop_fns[box_id] = fn

        b = ir.IRBuilder(fn.append_basic_block("entry"))
        payload_ptr = fn.args[0]
        check_bb = fn.append_basic_block("check")
        done_bb = fn.append_basic_block("done")
        b.cbranch(b.icmp_unsigned("!=", payload_ptr, NULL_PTR), check_bb, done_bb)

        b.position_at_end(check_bb)
        rc_ptr = byte_gep(b, payload_ptr, -anf.PTR_SIZE)
        rc = b.load_atomic(rc_ptr, "monotonic", anf.PTR_SIZE, typ=I64)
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
        plan: anf.RcPlan | None,
        base: ir.Value,
    ) -> None:
        """Drop `slot` and free `base`, tail-calling the drop of a trailing `Arc(U)`."""
        match plan:
            case None:
                b.call(self.rt.volute_free_fn(), [base])
                b.ret_void()
            case anf.RcArc(offset=off, box_id=next_id):
                # Load child pointer, free current box FIRST, then tail-call drop!
                nxt = b.load(byte_gep(b, slot, off), typ=PTR, align=anf.PTR_SIZE)
                b.call(self.rt.volute_free_fn(), [base])
                b.call(self.drop_arc_fn(next_id), [nxt], cconv="tailcc", tail=MUST_TAIL)
                b.ret_void()
            case anf.RcFields(fields=fields):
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
            case anf.RcCases(cases=cases):
                tag = b.load(slot, typ=I32, align=4)
                default_bb = fn.append_basic_block("drop_default")
                sw = b.switch(tag, default_bb)
                for case_tag, child in cases:
                    case_bb = fn.append_basic_block(f"drop_case_{case_tag}")
                    sw.add_case(I32(case_tag), case_bb)
                    b.position_at_end(case_bb)
                    self._emit_drop_then_free(fn, b, slot, child, base)
                b.position_at_end(default_bb)
                b.call(self.rt.volute_free_fn(), [base])
                b.ret_void()
            case _:
                b.call(self.rc_helper(plan, False), [slot], cconv="tailcc")
                b.call(self.rt.volute_free_fn(), [base])
                b.ret_void()

    def _pick_tail_drop_field(self, fields: tuple[tuple[int, anf.RcPlan], ...]) -> int:
        """Pick the last `RcArc` field with no side-effecting drop after it, else the last field."""
        for idx in range(len(fields) - 1, -1, -1):
            child = fields[idx][1]
            if isinstance(child, anf.RcArc):
                return idx
            if self._has_side_effect_drop(child, set()):
                break
        return len(fields) - 1

    def _has_side_effect_drop(
        self, plan: anf.RcPlan | None, seen: set[tuple[str, int]]
    ) -> bool:
        match plan:
            case None:
                return False
            case anf.RcHostRef() | anf.RcCont() | anf.RcReuse():
                return True
            case anf.RcArc(box_id=bid):
                key = ("arc", bid)
                if key in seen:
                    return False
                seen.add(key)
                return self._has_side_effect_drop(
                    self.rt.program.boxes[bid].payload.rc, seen
                )
            case anf.RcSpan(span_id=sid):
                key = ("span", sid)
                if key in seen:
                    return False
                seen.add(key)
                return self._has_side_effect_drop(
                    self.rt.program.span_bufs[sid].element.rc, seen
                )
            case anf.RcFields(fields=fields):
                return any(self._has_side_effect_drop(c, seen) for _, c in fields)
            case anf.RcArray(element=elem):
                return self._has_side_effect_drop(elem, seen)
            case anf.RcCases(cases=cases):
                return any(self._has_side_effect_drop(c, seen) for _, c in cases)

    def drop_span_fn(self, span_id: int) -> ir.Function:
        if span_id in self.span_drop_fns:
            return self.span_drop_fns[span_id]
        desc = self.rt.program.span_bufs[span_id]
        fn = self.rt.internal_fn(f"volute_drop_span_{span_id}", [PTR])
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
        rc_ptr = byte_gep(b, box, -anf.PTR_SIZE)
        old = b.atomic_rmw("sub", rc_ptr, I64(1), "release")
        free_bb = fn.append_basic_block("free")
        b.cbranch(b.icmp_unsigned("==", old, I64(1)), free_bb, done_bb)

        b.position_at_end(free_bb)
        b.fence("acquire")
        if desc.element.rc is not None and desc.element.size > 0:
            elem_drop = self.rc_helper(desc.element.rc, False)
            backing_len = b.load(
                byte_gep(b, box, -(anf.PTR_SIZE * 2)), typ=I64, align=anf.PTR_SIZE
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
        b.call(self.rt.volute_free_fn(), [base])
        b.ret_void()
        return fn

    def _stb_drop_fn(self, name: str, release_fn: ir.Function) -> ir.Function:
        fn = self.rt.internal_fn(name, [PTR])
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
        b.call(self.rt.volute_free_fn(), [byte_gep(b, ctrl, -HOST_REF_HEADER)])
        b.ret_void()
        return fn

    def drop_host_ref_fn(self) -> ir.Function:
        if self.host_ref_drop_fn is None:
            self.host_ref_drop_fn = self._stb_drop_fn(
                "volute_drop_host_ref", self.rt.volute_release_host_ref_fn()
            )
        return self.host_ref_drop_fn

    def drop_cont_fn(self) -> ir.Function:
        if self.cont_drop_fn is None:
            self.cont_drop_fn = self._stb_drop_fn(
                "volute_drop_cont", self.rt.volute_cont_drop_fn()
            )
        return self.cont_drop_fn

    def drop_reuse_fn(self, box_id: int) -> ir.Function:
        header = self.rt.program.boxes[box_id].header
        if header in self.reuse_drop_fns:
            return self.reuse_drop_fns[header]
        fn = self.rt.internal_fn(f"volute_drop_reuse_{header}", [PTR])
        self.reuse_drop_fns[header] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        tok = fn.args[0]
        free_bb = fn.append_basic_block("free")
        done_bb = fn.append_basic_block("done")
        b.cbranch(b.icmp_unsigned("!=", tok, NULL_PTR), free_bb, done_bb)
        b.position_at_end(free_bb)
        b.call(self.rt.volute_free_fn(), [byte_gep(b, tok, -header)])
        b.branch(done_bb)
        b.position_at_end(done_bb)
        b.ret_void()
        return fn

    def c_drop_thunk(self, plan: anf.RcPlan) -> ir.Function:
        """C-ABI (`ccc`) wrapper around a `tailcc` drop helper for fiber runtime cleanup."""
        if plan in self.c_drop_thunks:
            return self.c_drop_thunks[plan]
        name = f"volute_c_drop_{len(self.c_drop_thunks)}"
        fn = self.rt.internal_fn(name, [PTR], tailcc=False)
        self.c_drop_thunks[plan] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        b.call(self.rc_helper(plan, False), [fn.args[0]], cconv="tailcc")
        b.ret_void()
        return fn

    def task_entry_thunk(self, entry_fn: str, body_layout: anf.Layout) -> ir.Function:
        """C-ABI (`ccc`) wrapper that loads `body` from `ptr` and invokes `entry_fn(body)`."""
        key = (entry_fn, body_layout)
        if key in self.task_entry_thunks:
            return self.task_entry_thunks[key]
        name = f"volute_task_entry_{len(self.task_entry_thunks)}"
        fn = self.rt.internal_fn(name, [PTR], tailcc=False, nounwind=False)
        self.task_entry_thunks[key] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        target = self.rt.funcs[entry_fn]
        cconv = target.calling_convention or None
        args: list[ir.Value] = []
        if not body_layout.zero_size:
            args.append(load_packed_value(b, fn.args[0], body_layout))
        self.rt.pad_win64_args(entry_fn, args)
        b.call(
            target,
            padded(target, args),
            cconv=cconv,
            tail=self.rt.non_tail_marker(entry_fn),
        )
        b.ret_void()
        return fn

    def await_thunk(
        self, callee: str, arg_layouts: tuple[anf.Layout, ...]
    ) -> ir.Function:
        """C-ABI (`ccc`) thunk that unpacks `args` from suspended stack and calls `callee(*args, cont)`."""
        key = (callee, arg_layouts)
        if key in self.await_thunks:
            return self.await_thunks[key]
        name = f"volute_await_thunk_{len(self.await_thunks)}"
        fn = self.rt.internal_fn(name, [PTR, PTR], tailcc=False, nounwind=False)
        self.await_thunks[key] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        args_ptr, cont_ptr = fn.args[0], fn.args[1]
        offsets, _, _ = pack_layouts(arg_layouts)
        call_args = [
            load_packed_value(b, byte_gep(b, args_ptr, off), lay)
            for lay, off in zip(arg_layouts, offsets, strict=True)
        ]
        call_args.append(cont_ptr)
        self.rt.pad_win64_args(callee, call_args)
        target = self.rt.funcs[callee]
        b.call(
            target,
            padded(target, call_args),
            cconv=target.calling_convention or None,
            tail=self.rt.non_tail_marker(callee),
        )
        b.ret_void()
        return fn

    def rc_helper(self, plan: anf.RcPlan, retain: bool) -> ir.Function:
        key = (plan, retain)
        if key in self.rc_helpers:
            return self.rc_helpers[key]
        name = f"volute_{'retain' if retain else 'drop'}_{len(self.rc_helpers)}"
        fn = self.rt.internal_fn(name, [PTR])
        self.rc_helpers[key] = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        base = fn.args[0]
        match plan:
            case (
                anf.RcArc(offset=off)
                | anf.RcHostRef(offset=off)
                | anf.RcCont(offset=off)
            ):
                p = b.load(byte_gep(b, base, off), typ=PTR, align=anf.PTR_SIZE)
                if retain:
                    emit_inc_scalar_rc(fn, b, p, plan)
                else:
                    b.call(
                        self.scalar_drop_fn(plan), [p], cconv="tailcc", tail=MUST_TAIL
                    )
                b.ret_void()
            case anf.RcSpan(offset=off, span_id=sid):
                box = span_box(b, byte_gep(b, base, off))
                if retain:
                    emit_inc_rc(fn, b, box, nullable=True)
                else:
                    b.call(
                        self.drop_span_fn(sid), [box], cconv="tailcc", tail=MUST_TAIL
                    )
                b.ret_void()
            case anf.RcReuse():
                assert not retain, "reuse tokens are linear and cannot be retained"
                tok = b.load(base, typ=PTR, align=anf.PTR_SIZE)
                b.call(self.scalar_drop_fn(plan), [tok], cconv="tailcc", tail=MUST_TAIL)
                b.ret_void()
            case anf.RcFields(fields=fields):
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
            case anf.RcArray(length=n, stride=stride, element=child):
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
            case anf.RcCases(cases=cases):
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
