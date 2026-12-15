"""Box-last-field TRMC (`$into`) specialization on ANF functions."""

from dataclasses import replace

from .anf import (
    PTR_SIZE,
    AllocArc,
    Assemble,
    Call,
    CallInto,
    Function,
    Layout,
    LocalDecl,
    RcArc,
    Return,
    StoreArc,
    TailCall,
    Unreachable,
    WriteArcHole,
    statements,
)
from .anf_ops import (
    EMPTY_RAW,
    Block,
    Tail,
    map_tails,
    owning_locals,
    scan_raw_owners,
    stmt_diverges,
    tails,
)

__all__ = ["specialize_trmc"]


#
# Public API
#


def specialize_trmc(functions: tuple[Function, ...]) -> tuple[Function, ...]:
    """Generate `$into` TRMC variants for recursive `Arc(T)`-returning tail-constructor functions."""
    eligible: dict[str, int] = {}
    for fn in functions:
        bid = trmc_box_id(fn)
        if bid is not None:
            eligible[fn.name] = bid
    if not eligible:
        return functions

    by_name = {fn.name: fn for fn in functions}
    # Discover eligible functions with TRMC tail-constructor edges or tail-call edges.
    trmc_edges: dict[str, set[str]] = {}
    all_edges: dict[str, set[str]] = {}
    for name, bid in eligible.items():
        fn = by_name[name]
        owning = owning_locals(fn, frozenset(fn.borrowed_params))
        hits = trmc_callees(fn, bid, eligible, owning)
        if hits:
            trmc_edges[name] = hits
        tc_hits = {
            s.callee
            for s in statements(fn.body)
            if isinstance(s, TailCall) and eligible.get(s.callee) == bid
        }
        edges = hits | tc_hits
        if edges:
            all_edges[name] = edges
    if not trmc_edges:
        return functions

    # Restrict specialization to functions participating in a cycle containing at least
    # one TRMC edge (avoids generating `$into` variants for one-shot non-recursive wrappers).
    def reaches(start: str, target: str) -> bool:
        seen: set[str] = set()
        stack = list(all_edges.get(start, ()))
        while stack:
            cur = stack.pop()
            if cur == target:
                return True
            if cur not in seen:
                seen.add(cur)
                stack.extend(all_edges.get(cur, ()))
        return False

    trmc_fns: dict[str, int] = {}
    for src, targets in trmc_edges.items():
        for dst in targets:
            if dst == src or reaches(dst, src):
                trmc_fns[src] = eligible[src]
                trmc_fns[dst] = eligible[dst]
    # Close transitively along cycle edges so every node on a TRMC cycle has `$into`.
    changed = True
    while changed:
        changed = False
        for name in list(trmc_fns):
            for nxt in all_edges.get(name, ()):
                if nxt not in trmc_fns and reaches(nxt, name):
                    trmc_fns[nxt] = eligible[nxt]
                    changed = True
    if not trmc_fns:
        return functions

    out: list[Function] = []
    extra: list[Function] = []
    for fn in functions:
        if fn.name not in trmc_fns:
            out.append(fn)
            continue
        wrapper, into_fn = build_trmc_pair(fn, trmc_fns[fn.name], trmc_fns)
        out.append(wrapper)
        extra.append(into_fn)
    return tuple(out + extra)


#
# TRMC rewriting
#


def build_trmc_pair(
    fn: Function, box_id: int, trmc_fns: dict[str, int]
) -> tuple[Function, Function]:
    """Split `fn` into an unwind-safe wrapper and an O(1)-stack `fn$into(out_ptr, ...)`."""
    into_name = f"{fn.name}$into"
    locals_list = list(fn.locals)
    b_set = frozenset(fn.borrowed_params)
    owning = owning_locals(fn, b_set)
    ptr_layout = Layout(PTR_SIZE, PTR_SIZE, "ptr")
    out_ptr = len(locals_list)
    locals_list.append(LocalDecl(out_ptr, "$out_ptr", "scalar", ptr_layout))

    def fresh_ptr() -> int:
        lid = len(locals_list)
        locals_list.append(LocalDecl(lid, "$hole", "scalar", ptr_layout))
        return lid

    def fresh_res() -> int:
        assert fn.result_rc is not None
        lid = len(locals_list)
        lay = Layout(PTR_SIZE, PTR_SIZE, "ptr", rc=fn.result_rc)
        locals_list.append(LocalDecl(lid, "$trmc_res", "scalar", lay))
        owning.add(lid)
        return lid

    def into_tail(tail: Tail) -> Block:
        block, target = tail.block, tail.target
        match block:
            case (*before, TailCall(callee=callee, args=args)) if (
                trmc_fns.get(callee) == box_id
            ):
                return (*before, TailCall(f"{callee}$into", (out_ptr, *args)))
            case (*before, TailCall(callee=callee, args=args)):
                tmp = fresh_res()
                return (
                    *before,
                    Call(tmp, callee, args, live_rc=()),
                    StoreArc(out_ptr, tmp),
                    Return(None),
                )
            case (*_, last) if isinstance(last, Unreachable) or stmt_diverges(last):
                return block
            case _:
                pass
        if target is None:
            return block
        matched = match_trmc_site(fn, tail, box_id, trmc_fns, owning)
        if matched is None:
            return (*block, StoreArc(out_ptr, target), Return(None))
        call, tag, other_fields, hole_off, tok = matched
        next_out = fresh_ptr()
        return (
            *block[:-3],
            WriteArcHole(next_out, out_ptr, box_id, tag, other_fields, hole_off, tok),
            TailCall(f"{call.callee}$into", (next_out, *call.args)),
        )

    into_body = map_tails(fn.body, fn.ret_slot, into_tail, in_tail=True)
    into_fn = Function(
        name=into_name,
        locals=tuple(locals_list),
        param_locals=(out_ptr, *fn.param_locals),
        ret_slot=None,
        result_scalar=None,
        body=into_body,
        export=None,
        returns_never=False,
        result_rc=None,
        never_suspends=fn.never_suspends,
        borrowed_params=fn.borrowed_params,
    )

    # Compact wrapper `fn(params) Arc(T)` calling `CallInto(res, fn$into, params)`.
    w_locals: list[LocalDecl] = []
    w_params: list[int] = []
    w_borrowed: list[int] = []
    for idx, pid in enumerate(fn.param_locals):
        orig = fn.locals[pid]
        w_locals.append(LocalDecl(idx, orig.name, orig.storage, orig.layout))
        w_params.append(idx)
        if pid in b_set:
            w_borrowed.append(idx)
    res_lid = len(w_locals)
    assert fn.result_rc is not None
    w_locals.append(
        LocalDecl(
            res_lid,
            "$res",
            "scalar",
            Layout(PTR_SIZE, PTR_SIZE, "ptr", rc=fn.result_rc),
        )
    )
    wrapper = replace(
        fn,
        locals=tuple(w_locals),
        param_locals=tuple(w_params),
        borrowed_params=tuple(w_borrowed),
        body=(
            CallInto(res_lid, into_name, tuple(w_params), live_rc=()),
            Return(res_lid),
        ),
    )
    return wrapper, into_fn


def trmc_callees(
    fn: Function, box_id: int, eligible: dict[str, int], owning: set[int]
) -> set[str]:
    """Return TRMC callee names used in box-last-field tail constructor positions."""
    sites = (
        match_trmc_site(fn, tail, box_id, eligible, owning)
        for tail in tails(fn.body, fn.ret_slot, in_tail=True)
    )
    return {site[0].callee for site in sites if site is not None}


def match_trmc_site(
    fn: Function,
    tail: Tail,
    box_id: int,
    eligible: dict[str, int],
    owning: set[int],
) -> (
    tuple[
        Call,
        int | None,
        tuple[tuple[int, int], ...],
        int,
        int | None,
    ]
    | None
):
    """Match trailing `(Call, Assemble, AllocArc)` forming a TRMC constructor into the result."""
    if tail.target is None or len(tail.block) < 3:
        return None
    call, asm, alloc = tail.block[-3:]
    if not (
        isinstance(call, Call)
        and isinstance(asm, Assemble)
        and isinstance(alloc, AllocArc)
    ):
        return None
    if (
        call.dst is None
        or eligible.get(call.callee) != box_id
        or alloc.dst != tail.target
        or alloc.src != asm.dst
        or alloc.box_id != box_id
        or fn.locals[asm.dst].layout.nullable_null_tag is not None
        or fn.locals[call.dst].layout.rc != fn.result_rc
    ):
        return None
    hole_hits = [(off, src) for off, src in asm.fields if src == call.dst]
    if len(hole_hits) != 1:
        return None
    hole_off = hole_hits[0][0]
    other_fields = tuple((off, src) for off, src in asm.fields if src != call.dst)
    other_owned = [src for _, src in other_fields if src in owning]
    if len(other_owned) != len(set(other_owned)):
        return None
    if alloc.reuse is not None and alloc.reuse in other_owned:
        return None
    consumed = set(other_owned)
    if alloc.reuse is not None:
        consumed.add(alloc.reuse)
    if set(call.live_rc) != consumed:
        return None
    if asm.dst in call.args or call.dst in call.args:
        return None
    raw_owners, _ = scan_raw_owners((*tail.before, *tail.block[:-3]), EMPTY_RAW, owning)
    for a in call.args:
        if a in consumed or raw_owners.of(a) & consumed:
            return None
    return call, asm.tag, other_fields, hole_off, alloc.reuse


def trmc_box_id(fn: Function) -> int | None:
    if (
        fn.export is None
        and not fn.returns_never
        and fn.ret_slot is None
        and isinstance(fn.result_rc, RcArc)
        and not fn.result_rc.nullable
    ):
        return fn.result_rc.box_id
    return None
