"""Perceus ownership insertion, in-place reuse, borrowing analysis, and TailCall promotion."""

from dataclasses import dataclass, field, replace

from .anf import (
    AllocArc,
    Await,
    BoxDesc,
    Call,
    ContResume,
    Drop,
    DropReuse,
    Function,
    If,
    LocalDecl,
    Program,
    RcArc,
    RcReuse,
    Retain,
    Return,
    Stmt,
    TailCall,
    TaskRun,
    TaskStart,
    Unreachable,
    pointer_layout,
    statements,
)
from .anf_ops import (
    EMPTY_RAW,
    Block,
    RawOwners,
    RetShape,
    Tail,
    box_size_key,
    effect,
    extern_names_of,
    join_branches,
    live_rc_of,
    map_tails,
    order_drops,
    owning_locals,
    ret_shape,
    scan_raw_owners,
    stack_locals_of,
    stmt_diverges,
    tails,
    with_live_rc,
)
from .anf_trmc import specialize_trmc
from .anf_verify import verify

__all__ = ["apply_perceus"]


#
# Public API
#


def apply_perceus(program: Program) -> Program:
    """Insert Perceus `Retain`/`Drop`, promote `TailCall`, annotate `live_rc`, and verify."""
    extern_names = extern_names_of(program)
    tailcc_shapes = {
        f.name: ret_shape(f) for f in program.functions if f.export is None
    }
    borrowed = compute_borrowed_params(program, extern_names, tailcc_shapes)
    transformed = tuple(
        FnPerceus(fn, extern_names, tailcc_shapes, program.boxes, borrowed).run()
        for fn in program.functions
    )
    result = replace(program, functions=specialize_trmc(transformed))
    verify(result)
    return result


#
# 2-fact backward Perceus transformation and TailCall promotion
#


@dataclass
class FnPerceus:
    fn: Function
    extern_names: frozenset[str]
    tailcc_shapes: dict[str, RetShape]
    boxes: tuple[BoxDesc, ...]
    borrowed: dict[str, frozenset[int]]
    locals: list[LocalDecl] = field(init=False)
    borrowed_lids: tuple[int, ...] = field(init=False)
    owning: set[int] = field(init=False)
    stack_locals: frozenset[int] = field(init=False)

    def __post_init__(self) -> None:
        self.locals = list(self.fn.locals)
        b_indices = self.borrowed.get(self.fn.name, frozenset())
        self.borrowed_lids = tuple(
            pid for idx, pid in enumerate(self.fn.param_locals) if idx in b_indices
        )
        self.owning = owning_locals(self.fn, frozenset(self.borrowed_lids))
        self.stack_locals = stack_locals_of(self.fn)

    def run(self) -> Function:
        body, live_entry = self._transform_block(self.fn.body, frozenset(), EMPTY_RAW)
        # Unused owning parameters are dropped eagerly at function entry.
        entry_drops: list[Stmt] = [
            Drop(pid)
            for pid in self.fn.param_locals
            if pid in self.owning and pid not in live_entry
        ]
        full_body = tuple(entry_drops) + body
        reused, _ = self._pair_reuse(full_body, [])
        reused, _ = self._finalize_reuse(reused, frozenset())
        promoted = (
            map_tails(
                reused,
                self.fn.ret_slot,
                self._promote_tail_call,
                in_tail=self.fn.returns_never,
            )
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
        lay = pointer_layout(RcReuse(box_id))
        self.locals.append(LocalDecl(lid, "$reuse", "scalar", lay))
        self.owning.add(lid)
        return lid

    def _pair_reuse(
        self,
        stmts: tuple[Stmt, ...],
        avail: list[tuple[int, tuple[int, int]]],
    ) -> tuple[tuple[Stmt, ...], set[int]]:
        """Offer the box of each dying `Arc(T)` to a later `AllocArc` of its size."""
        out: list[Stmt] = []
        used: set[int] = set()
        for stmt in stmts:
            match stmt:
                case Drop(local=lid) if (bid := self._box_of(lid)) is not None:
                    tok = self._fresh_reuse(bid)
                    out.append(DropReuse(tok, lid, bid))
                    avail.append((tok, box_size_key(self.boxes, bid)))
                case AllocArc(reuse=None, stack=False, box_id=bid):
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
                case If(cond=cond, then=yes, otherwise=no):
                    yes_out, yes_used = self._pair_reuse(yes, list(avail))
                    no_out, no_used = self._pair_reuse(no, list(avail))
                    branch_used = yes_used | no_used
                    if branch_used:
                        avail[:] = [
                            item for item in avail if item[0] not in branch_used
                        ]
                        used.update(branch_used)
                    out.append(If(cond, yes_out, no_out))
                case Await() | TaskRun() | ContResume():
                    avail.clear()
                    out.append(stmt)
                case _:
                    out.append(stmt)
        return tuple(out), used

    def _box_of(self, lid: int) -> int | None:
        """The heap box of local `lid`, if it is a non-null, non-stack `Arc(T)`."""
        if lid in self.stack_locals:
            return None
        decl = self.locals[lid]
        match decl.layout.rc:
            case RcArc(box_id=bid, nullable=False) if decl.storage == "scalar":
                return bid
            case _:
                return None

    def _finalize_reuse(
        self, stmts: tuple[Stmt, ...], live_out: frozenset[int]
    ) -> tuple[tuple[Stmt, ...], frozenset[int]]:
        """Drop a reuse token on entry to a branch that does not use it, make a
        `DropReuse` whose token nothing uses a `Drop`, and add tokens to `live_rc`."""
        live: set[int] = set(live_out)
        rev: list[Stmt] = []
        for stmt in reversed(stmts):
            match stmt:
                case Unreachable() | Return():
                    live.clear()
                    rev.append(stmt)
                case If(cond=cond, then=yes, otherwise=no):
                    after = frozenset(live)
                    joined, live = join_branches(
                        cond,
                        *self._finalize_reuse(yes, after),
                        *self._finalize_reuse(no, after),
                    )
                    rev.append(joined)
                case DropReuse(token=tok, local=lid):
                    if tok in live:
                        live.discard(tok)
                        rev.append(stmt)
                    else:
                        rev.append(Drop(lid))
                case AllocArc(reuse=tok) if tok is not None:
                    live.add(tok)
                    rev.append(stmt)
                case _ if (held := live_rc_of(stmt)) is not None:
                    if stmt_diverges(stmt):
                        live.clear()
                    rev.append(
                        with_live_rc(stmt, (*held, *sorted(live))) if live else stmt
                    )
                case _:
                    rev.append(stmt)
        rev.reverse()
        return tuple(rev), frozenset(live)

    def _transform_block(
        self,
        stmts: tuple[Stmt, ...],
        live_out: frozenset[int],
        outer_raw: RawOwners,
    ) -> tuple[tuple[Stmt, ...], frozenset[int]]:
        raw_owners, _ = scan_raw_owners(
            stmts, outer_raw, self.owning, self.stack_locals
        )

        live: set[int] = set(live_out)
        rev: list[Stmt] = []

        for stmt in reversed(stmts):
            match stmt:
                case Unreachable():
                    rev.append(stmt)
                    live.clear()
                case Return(value=val):
                    rev.append(stmt)
                    live.clear()
                    if val is not None and val in self.owning:
                        live.add(val)
                case If(cond=cond, then=then_body, otherwise=else_body):
                    after_if = frozenset(live)
                    joined, live = join_branches(
                        cond,
                        *self._transform_block(then_body, after_if, raw_owners),
                        *self._transform_block(else_body, after_if, raw_owners),
                        raw_owners,
                    )
                    rev.append(joined)
                case _:
                    self._transform_simple(stmt, live, rev, raw_owners)

        rev.reverse()
        return tuple(rev), frozenset(live)

    def _transform_simple(
        self,
        stmt: Stmt,
        live: set[int],
        rev: list[Stmt],
        raw_owners: RawOwners,
    ) -> None:
        eff = effect(stmt, self.extern_names, self.borrowed, self.stack_locals)
        diverges = stmt_diverges(stmt)
        if diverges:
            live.clear()
        dead_defs: list[int] = []
        for d in eff.defs:
            # What nothing reads dies as soon as it is made.
            if d in self.owning and d not in live and not diverges:
                dead_defs.append(d)
            live.discard(d)

        # What the statement reads, and what a raw pointer or stack allocation
        # it references points into, stays owned across it, and dies after it
        # (and after any dead defs referencing it) if nothing reads it later.
        borrows = [u for u in eff.borrowed if u in self.owning]
        for u in eff.uses:
            borrows.extend(sorted(raw_owners.of(u)))
        borrows = list(dict.fromkeys(borrows))
        if not diverges:
            dying = [u for u in borrows if u not in live]
            dying.extend(dead_defs)
            rev.extend(Drop(u) for u in reversed(order_drops(dying, raw_owners)))
        live.update(borrows)
        live_across = tuple(reversed(order_drops(live, raw_owners)))

        # The last statement to take a local moves it; an earlier one takes a
        # reference of its own first.
        retains: list[Stmt] = []
        for u in reversed(eff.owned):
            if u not in self.owning:
                continue
            if u in live:
                retains.append(Retain(u))
            else:
                live.add(u)
        rev.append(with_live_rc(stmt, live_across))
        rev.extend(retains)

    def _can_tail_call(self, call: Call, target: int | None) -> bool:
        return (
            not call.live_rc
            and call.dst == target
            and self.tailcc_shapes.get(call.callee) == ret_shape(self.fn)
        )

    def _promote_tail_call(self, tail: Tail) -> Block:
        match tail.block:
            case (*before, Call() as call) if self._can_tail_call(call, tail.target):
                return (*before, TailCall(call.callee, call.args))
            case _:
                return tail.block


#
# TCO- and reuse-preserving borrowing / lending analysis
#


def compute_borrowed_params(
    program: Program,
    extern_names: frozenset[str],
    tailcc_shapes: dict[str, RetShape],
) -> dict[str, frozenset[int]]:
    """Compute greatest fixed point of read-only borrowed parameter indices per internal function."""
    all_stmts_by_fn = {fn.name: tuple(statements(fn.body)) for fn in program.functions}
    pinned = {fn.name for fn in program.functions if fn.export is not None}
    for stmts in all_stmts_by_fn.values():
        for stmt in stmts:
            match stmt:
                case TaskStart(entry_fn=ef):
                    pinned.add(ef)
                case Await(callee=callee):
                    pinned.add(callee)
                case _:
                    pass

    borrowed: dict[str, set[int]] = {}
    tail_calls_by_fn: dict[str, list[Call]] = {}
    stack_locals_by_fn = {fn.name: stack_locals_of(fn) for fn in program.functions}
    raw_owners_by_fn = {
        fn.name: scan_raw_owners(
            fn.body, EMPTY_RAW, owning_locals(fn), stack_locals_by_fn[fn.name]
        )[0]
        for fn in program.functions
    }

    for fn in program.functions:
        stmts = all_stmts_by_fn[fn.name]
        tail_calls_by_fn[fn.name] = tail_calls(fn) if fn.export is None else []
        if fn.name in pinned:
            continue
        alloc_keys = {
            box_size_key(program.boxes, stmt.box_id)
            for stmt in stmts
            if isinstance(stmt, AllocArc) and not stmt.stack
        }
        cand: set[int] = set()
        for idx, pid in enumerate(fn.param_locals):
            lay = fn.locals[pid].layout
            if not lay.has_rc:
                continue
            # Keep `Arc(T)` parameters owned when the function allocates the same box size
            # so that its box can be reused in place.
            if (
                isinstance(lay.rc, RcArc)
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
                fn_stack = stack_locals_by_fn[fn.name]
                for stmt in all_stmts_by_fn[fn.name]:
                    for u in effect(stmt, extern_names, borrowed, fn_stack).owned:
                        idx = lid_to_idx.get(u)
                        if idx is not None and idx in fn_borrowed:
                            fn_borrowed.remove(idx)
                            changed = True
            # Preserve TCO: never borrow a callee parameter if any tail call passes
            # an owned local (not a borrowed parameter or stack-allocated value) to it.
            fn_shape = tailcc_shapes.get(fn.name)
            if fn_shape is not None:
                fn_stack = stack_locals_by_fn[fn.name]
                fn_raw = raw_owners_by_fn[fn.name]
                for tc in tail_calls_by_fn[fn.name]:
                    if tailcc_shapes.get(tc.callee) != fn_shape:
                        continue
                    if any(
                        arg in fn_stack or (fn_raw.of(arg) & fn_stack)
                        for arg in tc.args
                    ):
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


def tail_calls(fn: Function) -> list[Call]:
    """The calls whose result is what `fn` returns."""
    return [
        last
        for tail in tails(fn.body, fn.ret_slot, in_tail=fn.returns_never)
        if tail.block
        and isinstance(last := tail.block[-1], Call)
        and last.dst == tail.target
    ]
