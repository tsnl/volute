"""LLVM Perceus retain/drop/reuse helper emitter."""

from collections.abc import Callable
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
    VOID,
    byte_gep,
    element_ptr,
    emit_counted_loop,
    emit_dec_rc,
    emit_inc_rc,
    emit_inc_scalar_rc,
    span_box,
)
from .llvm_rt import Runtime

__all__ = ["RcEmitter"]


#
# Public API
#


@dataclass
class RcEmitter:
    """Lazily emits and caches Perceus retain/drop/reuse helpers."""

    rt: Runtime
    helpers: dict[str, dict[object, ir.Function]] = field(default_factory=dict)

    def helper(
        self,
        kind: str,
        key: object,
        params: list[ir.Type],
        body: Callable[[ir.Function, ir.IRBuilder], None],
    ) -> ir.Function:
        """The function of its `kind` that `body` writes for `key`, made when it
        is first asked for. The module keeps it to itself, and it returns
        nothing."""
        made = self.helpers.setdefault(kind, {})
        if key not in made:
            fn = self.rt.define(
                ir.FunctionType(VOID, params), f"volute_{kind}_{len(made)}"
            )
            fn.linkage = "internal"
            fn.attributes.add("uwtable")
            fn.attributes.add("nounwind")
            fn.calling_convention = "tailcc"
            made[key] = fn
            body(fn, ir.IRBuilder(fn.append_basic_block("entry")))
        return made[key]

    def scalar_drop_fn(self, plan: anf.RcPlan) -> ir.Function:
        """The function that drops what a pointer counted by `plan` refers to."""
        match plan:
            case anf.RcArc(box_id=bid):
                return self.drop_arc_fn(bid)
            case anf.RcHandle():
                return self.drop_handle_fn()
            case anf.RcReuse(box_id=bid):
                return self.drop_reuse_fn(bid)
            case _:
                raise AssertionError(f"unexpected scalar RcPlan {plan!r}")

    def drop_arc_fn(self, box_id: int) -> ir.Function:
        desc = self.rt.program.boxes[box_id]

        def body(fn: ir.Function, b: ir.IRBuilder) -> None:
            payload_ptr = fn.args[0]
            kept_bb = emit_dec_rc(fn, b, payload_ptr, nullable=True, immortal=True)
            base = byte_gep(b, payload_ptr, -desc.header)
            self._emit_drop_then_free(fn, b, payload_ptr, desc.payload.rc, base)
            b.position_at_end(kept_bb)
            b.ret_void()

        return self.helper("drop_arc", box_id, [PTR], body)

    def _emit_drop_then_free(
        self,
        fn: ir.Function,
        b: ir.IRBuilder,
        payload_ptr: ir.Value,
        plan: anf.RcPlan | None,
        base: ir.Value,
    ) -> None:
        """Emit payload child drops + `volute_free(base)` with `musttail` on the last `RcArc` child."""
        match plan:
            case None:
                b.call(self.rt.linked("volute_free"), [base])
                b.ret_void()
            case anf.RcArc(offset=off, box_id=child_bid):
                child_ptr = b.load(
                    byte_gep(b, payload_ptr, off), typ=PTR, align=anf.PTR_SIZE
                )
                b.call(self.rt.linked("volute_free"), [base])
                b.call(
                    self.drop_arc_fn(child_bid),
                    [child_ptr],
                    cconv="tailcc",
                    tail=MUST_TAIL,
                )
                b.ret_void()
            case anf.RcFields(fields=fields):
                tail_idx = self._pick_tail_drop_field(fields)
                if tail_idx is not None:
                    tail_off, tail_child = fields[tail_idx]
                    assert isinstance(tail_child, anf.RcArc)
                    for i, (off, child) in enumerate(fields):
                        if i != tail_idx:
                            b.call(
                                self.rc_helper(child, False),
                                [byte_gep(b, payload_ptr, off)],
                                cconv="tailcc",
                            )
                    child_ptr = b.load(
                        byte_gep(b, payload_ptr, tail_off + tail_child.offset),
                        typ=PTR,
                        align=anf.PTR_SIZE,
                    )
                    b.call(self.rt.linked("volute_free"), [base])
                    b.call(
                        self.drop_arc_fn(tail_child.box_id),
                        [child_ptr],
                        cconv="tailcc",
                        tail=MUST_TAIL,
                    )
                    b.ret_void()
                    return
                b.call(self.rc_helper(plan, False), [payload_ptr], cconv="tailcc")
                b.call(self.rt.linked("volute_free"), [base])
                b.ret_void()
            case anf.RcCases(cases=cases):
                tag = b.load(payload_ptr, typ=I32, align=4)
                default_bb = fn.append_basic_block("free_only")
                sw = b.switch(tag, default_bb)
                for case_tag, child in cases:
                    case_bb = fn.append_basic_block(f"drop_case_{case_tag}")
                    sw.add_case(I32(case_tag), case_bb)
                    b.position_at_end(case_bb)
                    self._emit_drop_then_free(fn, b, payload_ptr, child, base)
                b.position_at_end(default_bb)
                b.call(self.rt.linked("volute_free"), [base])
                b.ret_void()
            case _:
                b.call(self.rc_helper(plan, False), [payload_ptr], cconv="tailcc")
                b.call(self.rt.linked("volute_free"), [base])
                b.ret_void()

    def _pick_tail_drop_field(
        self, fields: tuple[tuple[int, anf.RcPlan], ...]
    ) -> int | None:
        """Pick the rightmost `RcArc` field safe to tail-drop without reordering host-ref release."""
        for i in range(len(fields) - 1, -1, -1):
            child = fields[i][1]
            if isinstance(child, anf.RcArc):
                return i
            if self._has_side_effect_drop(child, set()):
                return None
        return None

    def _has_side_effect_drop(
        self, plan: anf.RcPlan | None, seen: set[tuple[str, int]]
    ) -> bool:
        """Return True if dropping `plan` may invoke a host-provided release
        callback. A box or a span already `seen` is one the walk is inside of,
        as a type that holds itself is."""
        match plan:
            case None | anf.RcReuse():
                return False
            case anf.RcHandle():
                return True
            case anf.RcArc(box_id=bid):
                if ("box", bid) in seen:
                    return False
                seen.add(("box", bid))
                return self._has_side_effect_drop(
                    self.rt.program.boxes[bid].payload.rc, seen
                )
            case anf.RcSpan(span_id=sid):
                if ("span", sid) in seen:
                    return False
                seen.add(("span", sid))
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
        desc = self.rt.program.span_bufs[span_id]

        def body(fn: ir.Function, b: ir.IRBuilder) -> None:
            box = fn.args[0]
            kept_bb = emit_dec_rc(fn, b, box, nullable=True)
            if desc.element.rc is not None and desc.element.size > 0:
                elem_drop = self.rc_helper(desc.element.rc, False)
                backing_len = b.load(
                    byte_gep(b, box, -(anf.PTR_SIZE * 2)),
                    typ=I64,
                    align=anf.PTR_SIZE,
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
            b.call(self.rt.linked("volute_free"), [byte_gep(b, box, -desc.header)])
            b.ret_void()
            b.position_at_end(kept_bb)
            b.ret_void()

        return self.helper("drop_span", span_id, [PTR], body)

    def drop_handle_fn(self) -> ir.Function:
        release_fn = self.rt.linked("volute_release_host_ref")

        def body(fn: ir.Function, b: ir.IRBuilder) -> None:
            ctrl = fn.args[0]
            kept_bb = emit_dec_rc(fn, b, ctrl, nullable=True)
            b.call(release_fn, [ctrl])
            b.call(self.rt.linked("volute_free"), [byte_gep(b, ctrl, -HOST_REF_HEADER)])
            b.ret_void()
            b.position_at_end(kept_bb)
            b.ret_void()

        return self.helper("drop_host_ref", None, [PTR], body)

    def drop_reuse_fn(self, box_id: int) -> ir.Function:
        header = self.rt.program.boxes[box_id].header

        def body(fn: ir.Function, b: ir.IRBuilder) -> None:
            tok = fn.args[0]
            free_bb = fn.append_basic_block("free")
            done_bb = fn.append_basic_block("done")
            b.cbranch(b.icmp_unsigned("!=", tok, NULL_PTR), free_bb, done_bb)
            b.position_at_end(free_bb)
            b.call(self.rt.linked("volute_free"), [byte_gep(b, tok, -header)])
            b.branch(done_bb)
            b.position_at_end(done_bb)
            b.ret_void()

        return self.helper("drop_reuse", header, [PTR], body)

    def rc_helper(self, plan: anf.RcPlan, retain: bool) -> ir.Function:
        def body(fn: ir.Function, b: ir.IRBuilder) -> None:
            base = fn.args[0]
            match plan:
                case anf.RcArc(offset=off) | anf.RcHandle(offset=off):
                    ptr = b.load(byte_gep(b, base, off), typ=PTR, align=anf.PTR_SIZE)
                    if retain:
                        emit_inc_scalar_rc(fn, b, ptr, plan)
                    else:
                        b.call(
                            self.scalar_drop_fn(plan),
                            [ptr],
                            cconv="tailcc",
                            tail=MUST_TAIL,
                        )
                    b.ret_void()
                case anf.RcReuse(box_id=bid):
                    assert not retain
                    tok = b.load(base, typ=PTR, align=anf.PTR_SIZE)
                    b.call(
                        self.drop_reuse_fn(bid), [tok], cconv="tailcc", tail=MUST_TAIL
                    )
                    b.ret_void()
                case anf.RcSpan(offset=off, span_id=sid):
                    box = span_box(b, byte_gep(b, base, off))
                    if retain:
                        emit_inc_rc(fn, b, box, nullable=True)
                    else:
                        b.call(
                            self.drop_span_fn(sid),
                            [box],
                            cconv="tailcc",
                            tail=MUST_TAIL,
                        )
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

        return self.helper("retain" if retain else "drop", plan, [PTR], body)
