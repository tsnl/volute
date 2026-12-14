"""Perceus ownership insertion, tail-call promotion, and static MIR verification.

Reads raw value-level ANF `mir.Program` (no RC ops) and produces a verified
`mir.Program` with exact move-by-default semantics, eager drops on branch entry
and before calls, a `Retain` for each operand used again, `TailCall` promotion,
and per-call `live_rc` sets (for forced-unwind landing pads).
"""

from collections import Counter
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace

from . import mir
from .excepts import InternalError

__all__ = ["apply", "verify"]


#
# Public API
#


def apply(program: mir.Program) -> mir.Program:
    """Insert Perceus `Retain`/`Drop`, promote `TailCall`, annotate `live_rc`, and verify."""
    extern_names, never_callees = call_facts(program)
    tailcc_shapes = {
        f.name: ret_shape(f) for f in program.functions if f.export is None
    }
    borrowed = compute_borrowed_params(program, extern_names, tailcc_shapes)
    transformed = tuple(
        FnPerceus(
            fn,
            extern_names,
            never_callees,
            tailcc_shapes,
            program.boxes,
            borrowed,
        ).run()
        for fn in program.functions
    )
    transformed = specialize_trmc(transformed, never_callees)
    result = replace(program, functions=transformed)
    verify(result)
    return result


def verify(program: mir.Program) -> None:
    """Statically verify Perceus ownership balance on every path of every MIR function."""
    extern_names, never_callees = call_facts(program)
    borrowed_by_fn = {
        fn.name: frozenset(
            idx for idx, pid in enumerate(fn.param_locals) if pid in fn.borrowed_params
        )
        for fn in program.functions
    }
    for fn in program.functions:
        verify_function(fn, extern_names, never_callees, borrowed_by_fn)


#
# 2-fact backward Perceus transformation and TailCall promotion
#


def call_facts(program: mir.Program) -> tuple[frozenset[str], frozenset[str]]:
    """The names of the externs, and of every callee that never returns."""
    callees = (*program.functions, *program.externs)
    return (
        frozenset(e.name for e in program.externs),
        frozenset(c.name for c in callees if c.returns_never),
    )


type RetShape = tuple[str, mir.ValType | None]


def ret_shape(fn: mir.Function) -> RetShape:
    if fn.ret_slot is not None:
        return ("slot", None)
    return ("scalar", fn.result_scalar)


def owning_locals(
    fn: mir.Function, borrowed_lids: AbstractSet[int] = frozenset()
) -> set[int]:
    return {
        d.id
        for d in fn.locals
        if d.id != fn.ret_slot
        and d.layout.has_rc
        and d.storage != "view"
        and d.id not in borrowed_lids
    }


def stmt_diverges(stmt: mir.Stmt, never_callees: frozenset[str]) -> bool:
    return (isinstance(stmt, mir.Call) and stmt.callee in never_callees) or (
        isinstance(stmt, mir.Await) and stmt.returns_never
    )


def box_size_key(boxes: tuple[mir.BoxDesc, ...], box_id: int) -> tuple[int, int]:
    desc = boxes[box_id]
    return (desc.header, desc.payload.size)


@dataclass
class FnPerceus:
    fn: mir.Function
    extern_names: frozenset[str]
    never_callees: frozenset[str]
    tailcc_shapes: dict[str, RetShape]
    boxes: tuple[mir.BoxDesc, ...]
    borrowed: dict[str, frozenset[int]]
    locals: list[mir.LocalDecl] = field(init=False)
    borrowed_lids: tuple[int, ...] = field(init=False)
    owning: set[int] = field(init=False)

    def __post_init__(self) -> None:
        self.locals = list(self.fn.locals)
        b_indices = self.borrowed.get(self.fn.name, frozenset())
        self.borrowed_lids = tuple(
            pid for idx, pid in enumerate(self.fn.param_locals) if idx in b_indices
        )
        self.owning = owning_locals(self.fn, frozenset(self.borrowed_lids))

    def run(self) -> mir.Function:
        body, live_entry = self._transform_block(self.fn.body, frozenset(), EMPTY_RAW)
        # Unused owning parameters are dropped eagerly at function entry.
        entry_drops: list[mir.Stmt] = [
            mir.Drop(pid)
            for pid in self.fn.param_locals
            if pid in self.owning and pid not in live_entry
        ]
        full_body = tuple(entry_drops) + body
        reused, _ = self._pair_reuse(full_body, [])
        reused, _ = self._finalize_reuse(reused, frozenset())
        promoted = (
            self._promote_tail_calls(reused, in_tail=self.fn.returns_never)
            if self.fn.export is None
            else reused
        )
        return replace(
            self.fn,
            locals=tuple(self.locals),
            body=promoted,
            borrowed_params=self.borrowed_lids,
        )

    def _fresh_reuse(self, box_id: int) -> int:
        lid = len(self.locals)
        lay = mir.Layout(mir.PTR_SIZE, mir.PTR_SIZE, "ptr", rc=mir.RcReuse(box_id))
        self.locals.append(mir.LocalDecl(lid, "$reuse", "scalar", lay))
        self.owning.add(lid)
        return lid

    def _pair_reuse(
        self,
        stmts: tuple[mir.Stmt, ...],
        avail: list[tuple[int, tuple[int, int]]],
    ) -> tuple[tuple[mir.Stmt, ...], set[int]]:
        """Offer the box of each dying `Arc(T)` to a later `AllocArc` of its size."""
        out: list[mir.Stmt] = []
        used: set[int] = set()
        for stmt in stmts:
            match stmt:
                case mir.Drop(local=lid) if (bid := self._box_of(lid)) is not None:
                    tok = self._fresh_reuse(bid)
                    out.append(mir.DropReuse(tok, lid, bid))
                    avail.append((tok, box_size_key(self.boxes, bid)))
                case mir.AllocArc(reuse=None, box_id=bid):
                    key = box_size_key(self.boxes, bid)
                    matched: int | None = None
                    for idx in range(len(avail) - 1, -1, -1):
                        if avail[idx][1] == key:
                            matched = avail.pop(idx)[0]
                            break
                    if matched is not None:
                        used.add(matched)
                        out.append(replace(stmt, reuse=matched))
                    else:
                        out.append(stmt)
                case mir.If(cond=cond, then=yes, otherwise=no):
                    yes_out, yes_used = self._pair_reuse(yes, list(avail))
                    no_out, no_used = self._pair_reuse(no, list(avail))
                    branch_used = yes_used | no_used
                    if branch_used:
                        avail[:] = [
                            item for item in avail if item[0] not in branch_used
                        ]
                        used.update(branch_used)
                    out.append(mir.If(cond, yes_out, no_out))
                case mir.Await() | mir.TaskRun() | mir.ContResume():
                    avail.clear()
                    out.append(stmt)
                case _:
                    out.append(stmt)
        return tuple(out), used

    def _box_of(self, lid: int) -> int | None:
        """The box of local `lid`, if it is an `Arc(T)` that is never null."""
        decl = self.locals[lid]
        match decl.layout.rc:
            case mir.RcArc(box_id=bid, nullable=False) if decl.storage == "scalar":
                return bid
            case _:
                return None

    def _finalize_reuse(
        self, stmts: tuple[mir.Stmt, ...], live_out: frozenset[int]
    ) -> tuple[tuple[mir.Stmt, ...], frozenset[int]]:
        """Drop a reuse token on entry to a branch that does not use it, make a
        `DropReuse` whose token nothing uses a `Drop`, and add tokens to `live_rc`."""
        live: set[int] = set(live_out)
        rev: list[mir.Stmt] = []
        for stmt in reversed(stmts):
            match stmt:
                case mir.Unreachable() | mir.Return():
                    live.clear()
                    rev.append(stmt)
                case mir.If(cond=cond, then=yes, otherwise=no):
                    after = frozenset(live)
                    joined, live = join_branches(
                        cond,
                        *self._finalize_reuse(yes, after),
                        *self._finalize_reuse(no, after),
                    )
                    rev.append(joined)
                case mir.DropReuse(token=tok, local=lid):
                    if tok in live:
                        live.discard(tok)
                        rev.append(stmt)
                    else:
                        rev.append(mir.Drop(lid))
                case mir.AllocArc(reuse=tok) if tok is not None:
                    live.add(tok)
                    rev.append(stmt)
                case mir.Call() | mir.Await() | mir.TaskRun() | mir.ContResume():
                    if stmt_diverges(stmt, self.never_callees):
                        live.clear()
                    if live:
                        rev.append(
                            replace(
                                stmt,
                                live_rc=tuple(sorted((*stmt.live_rc, *live))),
                            )
                        )
                    else:
                        rev.append(stmt)
                case _:
                    rev.append(stmt)
        rev.reverse()
        return tuple(rev), frozenset(live)

    def _transform_block(
        self,
        stmts: tuple[mir.Stmt, ...],
        live_out: frozenset[int],
        outer_raw: RawOwners,
    ) -> tuple[tuple[mir.Stmt, ...], frozenset[int]]:
        raw_owners, _ = scan_raw_owners(stmts, outer_raw, self.owning)

        live: set[int] = set(live_out)
        rev: list[mir.Stmt] = []

        for stmt in reversed(stmts):
            match stmt:
                case mir.Unreachable():
                    rev.append(stmt)
                    live.clear()
                case mir.Return(value=val):
                    rev.append(stmt)
                    live.clear()
                    if val is not None and val in self.owning:
                        live.add(val)
                case mir.If(cond=cond, then=then_body, otherwise=else_body):
                    after_if = frozenset(live)
                    joined, live = join_branches(
                        cond,
                        *self._transform_block(then_body, after_if, raw_owners),
                        *self._transform_block(else_body, after_if, raw_owners),
                    )
                    rev.append(joined)
                case _:
                    self._transform_simple(stmt, live, rev, raw_owners)

        rev.reverse()
        return tuple(rev), frozenset(live)

    def _transform_simple(
        self,
        stmt: mir.Stmt,
        live: set[int],
        rev: list[mir.Stmt],
        raw_owners: RawOwners,
    ) -> None:
        eff = effect(stmt, self.extern_names, self.borrowed)
        diverges = stmt_diverges(stmt, self.never_callees)
        if diverges:
            live.clear()
        for d in eff.defs:
            # What nothing reads dies as soon as it is made.
            if d in self.owning and d not in live and not diverges:
                rev.append(mir.Drop(d))
            live.discard(d)

        # What the statement reads, and what a raw pointer it reads points
        # into, stays owned across it, and dies after it if nothing reads it later.
        borrows = [u for u in eff.borrowed if u in self.owning]
        for u in eff.uses:
            borrows.extend(sorted(raw_owners.of(u)))
        borrows = list(dict.fromkeys(borrows))
        if not diverges:
            rev.extend(mir.Drop(u) for u in reversed(borrows) if u not in live)
        live.update(borrows)
        live_across = tuple(sorted(live))

        # The last statement to take a local moves it; an earlier one takes a
        # reference of its own first.
        retains: list[mir.Stmt] = []
        for u in reversed(eff.owned):
            if u not in self.owning:
                continue
            if u in live:
                retains.append(mir.Retain(u))
            else:
                live.add(u)
        rev.append(with_live_rc(stmt, live_across))
        rev.extend(retains)

    def _can_tail_call(self, call: mir.Call, target: int | None) -> bool:
        return (
            not call.live_rc
            and call.dst == target
            and self.tailcc_shapes.get(call.callee) == ret_shape(self.fn)
        )

    def _promote_tail_calls(
        self,
        stmts: tuple[mir.Stmt, ...],
        target: int | None = None,
        *,
        in_tail: bool = False,
    ) -> tuple[mir.Stmt, ...]:
        if not stmts:
            return stmts
        last = stmts[-1]
        if isinstance(last, mir.Return):
            ret_target = (
                self.fn.ret_slot if self.fn.ret_slot is not None else last.value
            )
            prefix = self._promote_tail_calls(stmts[:-1], ret_target, in_tail=True)
            if block_terminates(prefix, self.never_callees):
                return prefix
            return (*prefix, last)
        if not in_tail:
            return stmts
        if isinstance(last, mir.If):
            return (
                *stmts[:-1],
                mir.If(
                    last.cond,
                    self._promote_tail_calls(last.then, target, in_tail=True),
                    self._promote_tail_calls(last.otherwise, target, in_tail=True),
                ),
            )
        if isinstance(last, mir.Call) and self._can_tail_call(last, target):
            return (*stmts[:-1], mir.TailCall(last.callee, last.args))
        if isinstance(last, mir.Move) and last.dst == target:
            prefix = self._promote_tail_calls(stmts[:-1], last.src, in_tail=True)
            if prefix != stmts[:-1]:
                if block_terminates(prefix, self.never_callees):
                    return prefix
                return (*prefix, last)
        return stmts


#
# TCO- and reuse-preserving borrowing / lending analysis
#


def compute_borrowed_params(
    program: mir.Program,
    extern_names: frozenset[str],
    tailcc_shapes: dict[str, RetShape],
) -> dict[str, frozenset[int]]:
    """Compute greatest fixed point of read-only borrowed parameter indices per internal function."""
    all_stmts_by_fn = {fn.name: iter_stmts(fn.body) for fn in program.functions}
    pinned = {fn.name for fn in program.functions if fn.export is not None}
    for stmts in all_stmts_by_fn.values():
        for stmt in stmts:
            match stmt:
                case mir.TaskStart(entry_fn=ef):
                    pinned.add(ef)
                case mir.Await(callee=callee):
                    pinned.add(callee)
                case _:
                    pass

    borrowed: dict[str, set[int]] = {}
    tail_calls_by_fn: dict[str, list[mir.Call]] = {}

    for fn in program.functions:
        stmts = all_stmts_by_fn[fn.name]
        tail_calls_by_fn[fn.name] = (
            tail_calls_in(fn.body, fn.ret_slot, in_tail=fn.returns_never)
            if fn.export is None
            else []
        )
        if fn.name in pinned:
            continue
        alloc_keys = {
            box_size_key(program.boxes, stmt.box_id)
            for stmt in stmts
            if isinstance(stmt, mir.AllocArc)
        }
        cand: set[int] = set()
        for idx, pid in enumerate(fn.param_locals):
            lay = fn.locals[pid].layout
            if not lay.has_rc:
                continue
            # Keep `Arc(T)` parameters owned when the function allocates the same box size
            # so that its box can be reused in place.
            if (
                isinstance(lay.rc, mir.RcArc)
                and not lay.rc.nullable
                and box_size_key(program.boxes, lay.rc.box_id) in alloc_keys
            ):
                continue
            cand.add(idx)
        if cand:
            borrowed[fn.name] = cand

    changed = True
    while changed:
        changed = False
        for fn in program.functions:
            fn_borrowed = borrowed.get(fn.name)
            fn_b_lids = (
                {fn.param_locals[i] for i in fn_borrowed}
                if fn_borrowed
                else frozenset[int]()
            )
            lid_to_idx = (
                {fn.param_locals[i]: i for i in fn_borrowed} if fn_borrowed else {}
            )
            if fn_borrowed:
                for stmt in all_stmts_by_fn[fn.name]:
                    for u in effect(stmt, extern_names, borrowed).owned:
                        idx = lid_to_idx.get(u)
                        if idx is not None and idx in fn_borrowed:
                            fn_borrowed.remove(idx)
                            changed = True
            # Preserve TCO: never borrow a callee parameter if any tail call passes
            # an owned local (not a borrowed parameter of the caller) to it.
            fn_shape = tailcc_shapes.get(fn.name)
            if fn_shape is not None:
                for tc in tail_calls_by_fn[fn.name]:
                    if tailcc_shapes.get(tc.callee) != fn_shape:
                        continue
                    callee_b = borrowed.get(tc.callee)
                    if not callee_b:
                        continue
                    for j, arg in enumerate(tc.args):
                        if (
                            j in callee_b
                            and arg not in fn_b_lids
                            and fn.locals[arg].layout.has_rc
                        ):
                            callee_b.remove(j)
                            changed = True

    return {name: frozenset(idxs) for name, idxs in borrowed.items() if idxs}


def iter_stmts(stmts: tuple[mir.Stmt, ...]) -> list[mir.Stmt]:
    out: list[mir.Stmt] = []
    for stmt in stmts:
        out.append(stmt)
        if isinstance(stmt, mir.If):
            out.extend(iter_stmts(stmt.then))
            out.extend(iter_stmts(stmt.otherwise))
    return out


def tail_calls_in(
    stmts: tuple[mir.Stmt, ...],
    ret_slot: int | None,
    target: int | None = None,
    *,
    in_tail: bool = False,
) -> list[mir.Call]:
    if not stmts:
        return []
    last = stmts[-1]
    if isinstance(last, mir.Return):
        ret_target = ret_slot if ret_slot is not None else last.value
        return tail_calls_in(stmts[:-1], ret_slot, ret_target, in_tail=True)
    if not in_tail:
        return []
    if isinstance(last, mir.If):
        return tail_calls_in(last.then, ret_slot, target, in_tail=True) + tail_calls_in(
            last.otherwise, ret_slot, target, in_tail=True
        )
    if isinstance(last, mir.Call) and last.dst == target:
        return [last]
    if isinstance(last, mir.Move) and last.dst == target:
        return tail_calls_in(stmts[:-1], ret_slot, last.src, in_tail=True)
    return []


#
# Box-last-field TRMC (`into=True` specialization)
#


def specialize_trmc(
    functions: tuple[mir.Function, ...],
    never_callees: frozenset[str],
) -> tuple[mir.Function, ...]:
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
        hits = has_trmc_site(
            fn, fn.body, None, bid, eligible, owning, EMPTY_RAW, in_tail=True
        )
        if hits:
            trmc_edges[name] = hits
        tc_hits = {
            s.callee
            for s in iter_stmts(fn.body)
            if isinstance(s, mir.TailCall) and eligible.get(s.callee) == bid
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

    out: list[mir.Function] = []
    extra: list[mir.Function] = []
    for fn in functions:
        if fn.name not in trmc_fns:
            out.append(fn)
            continue
        wrapper, into_fn = build_trmc_pair(
            fn, trmc_fns[fn.name], trmc_fns, never_callees
        )
        out.append(wrapper)
        extra.append(into_fn)
    return tuple(out + extra)


def build_trmc_pair(
    fn: mir.Function,
    box_id: int,
    trmc_fns: dict[str, int],
    never_callees: frozenset[str],
) -> tuple[mir.Function, mir.Function]:
    """Split `fn` into an unwind-safe wrapper and an O(1)-stack `fn$into(out_ptr, ...)`."""
    into_name = f"{fn.name}$into"
    locals_list = list(fn.locals)
    b_set = frozenset(fn.borrowed_params)
    owning = owning_locals(fn, b_set)
    ptr_layout = mir.Layout(mir.PTR_SIZE, mir.PTR_SIZE, "ptr")
    out_ptr = len(locals_list)
    locals_list.append(mir.LocalDecl(out_ptr, "$out_ptr", "scalar", ptr_layout))

    def fresh_ptr() -> int:
        lid = len(locals_list)
        locals_list.append(mir.LocalDecl(lid, "$hole", "scalar", ptr_layout))
        return lid

    def fresh_res() -> int:
        assert fn.result_rc is not None
        lid = len(locals_list)
        lay = mir.Layout(mir.PTR_SIZE, mir.PTR_SIZE, "ptr", rc=fn.result_rc)
        locals_list.append(mir.LocalDecl(lid, "$trmc_res", "scalar", lay))
        owning.add(lid)
        return lid

    def rewrite_tail(
        stmts: tuple[mir.Stmt, ...],
        target: int | None,
        raw_owners: RawOwners,
        *,
        in_tail: bool,
        emit_store: bool,
    ) -> tuple[mir.Stmt, ...]:
        if not stmts:
            if emit_store and target is not None:
                return (mir.StoreArc(out_ptr, target), mir.Return(None))
            return stmts
        last = stmts[-1]
        if isinstance(last, mir.Return):
            assert last.value is not None
            return rewrite_tail(
                stmts[:-1],
                last.value,
                raw_owners,
                in_tail=True,
                emit_store=True,
            )
        if not in_tail:
            return stmts
        if isinstance(last, mir.If):
            raw_before, _ = scan_raw_owners(stmts[:-1], raw_owners, owning)
            yes = rewrite_tail(
                last.then, target, raw_before, in_tail=True, emit_store=emit_store
            )
            no = rewrite_tail(
                last.otherwise, target, raw_before, in_tail=True, emit_store=emit_store
            )
            return (*stmts[:-1], mir.If(last.cond, yes, no))
        if isinstance(last, mir.TailCall):
            if trmc_fns.get(last.callee) == box_id:
                return (
                    *stmts[:-1],
                    mir.TailCall(f"{last.callee}$into", (out_ptr, *last.args)),
                )
            tmp = fresh_res()
            return (
                *stmts[:-1],
                mir.Call(tmp, last.callee, last.args, live_rc=()),
                mir.StoreArc(out_ptr, tmp),
                mir.Return(None),
            )
        if isinstance(last, mir.Unreachable) or stmt_diverges(last, never_callees):
            return stmts
        if isinstance(last, mir.Move) and target is not None and last.dst == target:
            return rewrite_tail(
                stmts[:-1],
                last.src,
                raw_owners,
                in_tail=True,
                emit_store=emit_store,
            )
        if target is not None and len(stmts) >= 3:
            raw_before, _ = scan_raw_owners(stmts[:-3], raw_owners, owning)
            matched = match_trmc_site(
                fn, stmts, target, box_id, trmc_fns, owning, raw_before
            )
            if matched is not None:
                call, tag, other_fields, hole_off, tok = matched
                next_out = fresh_ptr()
                return (
                    *stmts[:-3],
                    mir.WriteArcHole(
                        next_out, out_ptr, box_id, tag, other_fields, hole_off, tok
                    ),
                    mir.TailCall(f"{call.callee}$into", (next_out, *call.args)),
                )
        if emit_store and target is not None:
            return (*stmts, mir.StoreArc(out_ptr, target), mir.Return(None))
        return stmts

    into_body = rewrite_tail(fn.body, None, EMPTY_RAW, in_tail=True, emit_store=False)
    into_fn = mir.Function(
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
    w_locals: list[mir.LocalDecl] = []
    w_params: list[int] = []
    w_borrowed: list[int] = []
    for idx, pid in enumerate(fn.param_locals):
        orig = fn.locals[pid]
        w_locals.append(mir.LocalDecl(idx, orig.name, orig.storage, orig.layout))
        w_params.append(idx)
        if pid in b_set:
            w_borrowed.append(idx)
    res_lid = len(w_locals)
    assert fn.result_rc is not None
    w_locals.append(
        mir.LocalDecl(
            res_lid,
            "$res",
            "scalar",
            mir.Layout(mir.PTR_SIZE, mir.PTR_SIZE, "ptr", rc=fn.result_rc),
        )
    )
    wrapper = replace(
        fn,
        locals=tuple(w_locals),
        param_locals=tuple(w_params),
        borrowed_params=tuple(w_borrowed),
        body=(
            mir.CallInto(res_lid, into_name, tuple(w_params), live_rc=()),
            mir.Return(res_lid),
        ),
    )
    return wrapper, into_fn


def has_trmc_site(
    fn: mir.Function,
    stmts: tuple[mir.Stmt, ...],
    target: int | None,
    box_id: int,
    eligible: dict[str, int],
    owning: set[int],
    raw_owners: RawOwners,
    *,
    in_tail: bool = False,
) -> set[str]:
    """Return TRMC callee names used in box-last-field tail constructor positions."""
    if not stmts:
        return set()
    last = stmts[-1]
    if isinstance(last, mir.Return):
        if last.value is None:
            return set()
        return has_trmc_site(
            fn,
            stmts[:-1],
            last.value,
            box_id,
            eligible,
            owning,
            raw_owners,
            in_tail=True,
        )
    if not in_tail:
        return set()
    if isinstance(last, mir.If):
        raw_before, _ = scan_raw_owners(stmts[:-1], raw_owners, owning)
        return has_trmc_site(
            fn, last.then, target, box_id, eligible, owning, raw_before, in_tail=True
        ) | has_trmc_site(
            fn,
            last.otherwise,
            target,
            box_id,
            eligible,
            owning,
            raw_before,
            in_tail=True,
        )
    if target is None:
        return set()
    if isinstance(last, mir.Move) and last.dst == target:
        return has_trmc_site(
            fn,
            stmts[:-1],
            last.src,
            box_id,
            eligible,
            owning,
            raw_owners,
            in_tail=True,
        )
    if len(stmts) < 3:
        return set()
    raw_before, _ = scan_raw_owners(stmts[:-3], raw_owners, owning)
    matched = match_trmc_site(fn, stmts, target, box_id, eligible, owning, raw_before)
    return {matched[0].callee} if matched is not None else set()


def match_trmc_site(
    fn: mir.Function,
    stmts: tuple[mir.Stmt, ...],
    target: int,
    box_id: int,
    eligible: dict[str, int],
    owning: set[int],
    raw_owners: RawOwners,
) -> (
    tuple[
        mir.Call,
        int | None,
        tuple[tuple[int, int], ...],
        int,
        int | None,
    ]
    | None
):
    """Match trailing `(Call, Assemble, AllocArc)` forming a TRMC constructor into `target`."""
    if len(stmts) < 3:
        return None
    call, asm, alloc = stmts[-3], stmts[-2], stmts[-1]
    if not (
        isinstance(call, mir.Call)
        and isinstance(asm, mir.Assemble)
        and isinstance(alloc, mir.AllocArc)
    ):
        return None
    if (
        call.dst is None
        or eligible.get(call.callee) != box_id
        or alloc.dst != target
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
    for a in call.args:
        if a in consumed or raw_owners.of(a) & consumed:
            return None
    return call, asm.tag, other_fields, hole_off, alloc.reuse


def trmc_box_id(fn: mir.Function) -> int | None:
    if (
        fn.export is None
        and not fn.returns_never
        and fn.ret_slot is None
        and isinstance(fn.result_rc, mir.RcArc)
        and not fn.result_rc.nullable
    ):
        return fn.result_rc.box_id
    return None


#
# Statement operand queries
#


@dataclass(frozen=True)
class RawOwners:
    """Enclosing owning locals for `Ptr(T)` values (propagated) and `BorrowArc` views (non-propagated)."""

    ptrs: Mapping[int, frozenset[int]]
    views: Mapping[int, frozenset[int]]

    def of(self, lid: int) -> frozenset[int]:
        return self.ptrs.get(lid, frozenset()) | self.views.get(lid, frozenset())


EMPTY_RAW = RawOwners({}, {})


def scan_raw_owners(
    stmts: tuple[mir.Stmt, ...],
    outer: RawOwners,
    owning: set[int],
) -> tuple[RawOwners, set[int]]:
    """Map `Ptr(T)` and `BorrowArc` view locals to their enclosing owning locals."""
    ptrs = dict(outer.ptrs)
    views = dict(outer.views)
    defined: set[int] = set()
    for stmt in stmts:
        defined.update(defs_of(stmt))
        match stmt:
            case mir.SpanRaw(dst=d, src=s):
                owners = ptrs.get(s, frozenset[int]())
                if s in owning:
                    owners = owners | frozenset((s,))
                if owners:
                    ptrs[d] = owners
            case mir.BorrowArc(dst=d, src=s):
                if s in owning:
                    views[d] = frozenset((s,))
                if s in ptrs:
                    ptrs[d] = ptrs[s]
            case (
                mir.Move(dst=d, src=s)
                | mir.Project(dst=d, src=s)
                | mir.IndexLoad(dst=d, src=s)
                | mir.AllocArc(dst=d, src=s)
                | mir.ArrayToSpan(dst=d, src=s)
                | mir.SpanAlloc(dst=d, fill=s)
                | mir.SpanSubspan(dst=d, src=s)
            ) if d is not None and s is not None and s in ptrs:
                ptrs[d] = ptrs[s]
            case mir.Assemble(dst=d, fields=fields):
                owners = frozenset[int]().union(
                    *(ptrs.get(src, frozenset[int]()) for _, src in fields)
                )
                if owners:
                    ptrs[d] = owners
            case mir.SpanSet(dst=d, src=s, value=v):
                owners = ptrs.get(s, frozenset[int]()) | (
                    ptrs.get(v, frozenset[int]()) if v is not None else frozenset[int]()
                )
                if owners:
                    ptrs[d] = owners
            case mir.If(then=yes, otherwise=no):
                cur = RawOwners(ptrs, views)
                yes_raw, yes_def = scan_raw_owners(yes, cur, owning)
                no_raw, no_def = scan_raw_owners(no, cur, owning)
                for k in yes_def | no_def:
                    ext = (yes_raw.ptrs.get(k, frozenset()) - yes_def) | (
                        no_raw.ptrs.get(k, frozenset()) - no_def
                    )
                    if ext:
                        ptrs[k] = ext
                    defined.add(k)
            case _:
                pass
    return RawOwners(ptrs, views), defined


def join_branches(
    cond: int,
    yes: tuple[mir.Stmt, ...],
    live_yes: frozenset[int],
    no: tuple[mir.Stmt, ...],
    live_no: frozenset[int],
) -> tuple[mir.If, set[int]]:
    """The `If` of two branches, each first dropping what only the other keeps
    live, and what is live on entry to it."""
    drop_yes = (mir.Drop(lid) for lid in sorted(live_no - live_yes))
    drop_no = (mir.Drop(lid) for lid in sorted(live_yes - live_no))
    return mir.If(cond, (*drop_yes, *yes), (*drop_no, *no)), set(live_yes | live_no)


def block_terminates(
    stmts: tuple[mir.Stmt, ...], never_callees: frozenset[str]
) -> bool:
    for stmt in stmts:
        match stmt:
            case mir.Unreachable() | mir.Return() | mir.TailCall():
                return True
            case _ if stmt_diverges(stmt, never_callees):
                return True
            case mir.If(then=yes, otherwise=no):
                if block_terminates(yes, never_callees) and block_terminates(
                    no, never_callees
                ):
                    return True
            case _:
                pass
    return False


@dataclass(frozen=True)
class Effect:
    """The locals a statement defines, takes ownership of, and only reads."""

    defs: tuple[int, ...] = ()
    owned: tuple[int, ...] = ()
    borrowed: tuple[int, ...] = ()

    @property
    def uses(self) -> tuple[int, ...]:
        return (*self.owned, *self.borrowed)


def effect(
    stmt: mir.Stmt,
    extern_names: AbstractSet[str],
    borrowed: Mapping[str, AbstractSet[int]],
) -> Effect:
    """What `stmt` does with its locals; scalar operands are left out."""
    match stmt:
        case (
            mir.ConstScalar(dst=d)
            | mir.ConstBytes(dst=d)
            | mir.ConstArc(dst=d)
            | mir.InitBytes(dst=d)
            | mir.Unary(dst=d)
            | mir.Convert(dst=d)
        ):
            return Effect((d,))
        case mir.Binary(dst=d, left=left, right=right):
            return Effect((d,), borrowed=(left, right))
        case mir.Move(dst=d, src=s) | mir.SpanSubspan(dst=d, src=s):
            return Effect((d,), owned=(s,))
        case mir.Retain(local=s):
            return Effect(borrowed=(s,))
        case mir.Drop(local=s) | mir.StoreArc(src=s) | mir.TaskRun(task=s):
            return Effect(owned=(s,))
        case mir.DropReuse(token=tok, local=s):
            return Effect((tok,), owned=(s,))
        case (
            mir.LoadTag(dst=d, src=s)
            | mir.SpanLen(dst=d, src=s)
            | mir.SpanRaw(dst=d, src=s)
            | mir.BorrowArc(dst=d, src=s)
        ):
            return Effect((d,), borrowed=(s,))
        case mir.Project(dst=d, src=s):
            return Effect(some(d), borrowed=(s,))
        case mir.IndexLoad(dst=d, src=s) | mir.SpanAlloc(dst=d, fill=s):
            return Effect(some(d), borrowed=some(s))
        case mir.Assemble(dst=d, fields=fields):
            return Effect((d,), owned=tuple(src for _, src in fields))
        case mir.AllocArc(dst=d, src=s, reuse=tok):
            return Effect((d,), owned=some(s, tok))
        case mir.ArrayToSpan(dst=d, src=s) | mir.TaskStart(dst=d, body=s):
            return Effect((d,), owned=some(s))
        case mir.SpanSet(dst=d, src=s, value=v) | mir.ContBind(dst=d, cont=s, value=v):
            return Effect((d,), owned=some(s, v))
        case mir.ContResume(cont=c, value=v):
            return Effect(owned=some(c, v))
        case mir.Call(dst=d, callee=callee, args=args) if callee in extern_names:
            return Effect(some(d), borrowed=args)
        case mir.Call(dst=d, callee=callee, args=args):
            return Effect(some(d), *split_args(args, borrowed.get(callee, frozenset())))
        case mir.TailCall(callee=callee, args=args):
            return Effect((), *split_args(args, borrowed.get(callee, frozenset())))
        case mir.CallInto(dst=d, callee=callee, args=args):
            # `args` follow the out pointer, which is the callee's first parameter.
            lent = {index - 1 for index in borrowed.get(callee, frozenset())}
            return Effect((d,), *split_args(args, lent))
        case mir.WriteArcHole(next_out=d, fields=fields, reuse=tok):
            return Effect((d,), owned=(*(src for _, src in fields), *some(tok)))
        case mir.Await(dst=d, args=args):
            return Effect(some(d), owned=args)
        case mir.Return(value=v):
            return Effect(owned=some(v))
        case mir.If() | mir.Unreachable():
            return Effect()


def defs_of(stmt: mir.Stmt) -> tuple[int, ...]:
    return effect(stmt, frozenset(), {}).defs


def some(*locals_: int | None) -> tuple[int, ...]:
    return tuple(lid for lid in locals_ if lid is not None)


def split_args(
    args: tuple[int, ...], lent: AbstractSet[int]
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """`args` a callee takes ownership of, and those at `lent` positions it only reads."""
    return (
        tuple(a for index, a in enumerate(args) if index not in lent),
        tuple(a for index, a in enumerate(args) if index in lent),
    )


def with_live_rc(stmt: mir.Stmt, live_rc: tuple[int, ...]) -> mir.Stmt:
    match stmt:
        case mir.Call() | mir.Await() | mir.TaskRun() | mir.ContResume():
            return replace(stmt, live_rc=live_rc)
        case _:
            return stmt


#
# Static ownership verifier (`mir.Function -> None`)
#


def verify_function(
    fn: mir.Function,
    extern_names: frozenset[str],
    never_callees: frozenset[str],
    borrowed_by_fn: dict[str, frozenset[int]],
) -> None:
    borrowed_lids = frozenset(fn.borrowed_params)
    owning = owning_locals(fn, borrowed_lids)

    def fail(msg: str) -> None:
        raise InternalError(f"MIR verifier ({fn.name}): {msg}")

    def require_owned(owned: Counter[int], lid: int) -> None:
        if lid in owning and not owned[lid]:
            fail(f"use/drop of unowned local {lid} ({fn.locals[lid].name})")

    def consume(owned: Counter[int], lid: int) -> None:
        if lid in borrowed_lids:
            fail(f"cannot consume borrowed parameter {lid} ({fn.locals[lid].name})")
        if lid in owning:
            require_owned(owned, lid)
            owned[lid] -= 1

    def produce(owned: Counter[int], lid: int) -> None:
        if lid in owning:
            if owned[lid]:
                fail(f"overwriting owned local {lid} ({fn.locals[lid].name})")
            owned[lid] = 1

    def walk(
        stmts: tuple[mir.Stmt, ...],
        owned: Counter[int],
        outer_raw: RawOwners,
    ) -> Counter[int] | None:
        """The references held after `stmts`, or nothing if control does not get there."""
        raw_owners, _ = scan_raw_owners(stmts, outer_raw, owning)
        cur = Counter(owned)
        for stmt in stmts:
            eff = effect(stmt, extern_names, borrowed_by_fn)
            # Owned operands go first, so that one local cannot be both handed
            # over and lent in the same statement.
            for u in eff.owned:
                consume(cur, u)
            cur = +cur
            for u in eff.borrowed:
                require_owned(cur, u)
            for u in eff.uses:
                for owner in raw_owners.of(u):
                    require_owned(cur, owner)
            match stmt:
                case mir.If(then=yes, otherwise=no):
                    yes_out = walk(yes, cur, raw_owners)
                    no_out = walk(no, cur, raw_owners)
                    if yes_out is None and no_out is None:
                        return None
                    if yes_out is not None and no_out is not None and yes_out != no_out:
                        fail(
                            f"branch ownership mismatch: then={sorted(yes_out)},"
                            f" else={sorted(no_out)}"
                        )
                    cur = yes_out if yes_out is not None else no_out
                    assert cur is not None
                case mir.Return():
                    if cur:
                        fail(f"leaked owned locals on return: {sorted(cur)}")
                    return None
                case mir.TailCall(callee=callee):
                    if callee in extern_names:
                        fail(f"TailCall to extern {callee}")
                    if cur:
                        fail(
                            f"leaked owned locals before TailCall({callee}): {sorted(cur)}"
                        )
                    return None
                case mir.Unreachable():
                    return None
                case mir.Drop(local=s) if s not in owning:
                    fail(f"Drop on non-owning local {s}")
                case mir.Retain(local=s):
                    if s not in owning:
                        fail(f"Retain on non-owning local {s}")
                    cur[s] += 1
                case (
                    mir.Call(live_rc=live_rc)
                    | mir.CallInto(live_rc=live_rc)
                    | mir.Await(live_rc=live_rc)
                    | mir.TaskRun(live_rc=live_rc)
                    | mir.ContResume(live_rc=live_rc)
                ) if Counter(live_rc) != cur:
                    fail(
                        f"{type(stmt).__name__} live_rc={live_rc} != live={sorted(cur)}"
                    )
                case _:
                    pass
            if stmt_diverges(stmt, never_callees):
                return None
            for d in eff.defs:
                produce(cur, d)
        return cur

    end = walk(fn.body, Counter(p for p in fn.param_locals if p in owning), EMPTY_RAW)
    if end:
        fail(f"leaked owned locals at fallthrough: {sorted(end)}")
