"""Shared ANF statement traversal, liveness helpers, and operand effect queries."""

from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace

from .anf import (
    AllocArc,
    ArrayToSpan,
    Assemble,
    Await,
    Binary,
    BorrowArc,
    BoxDesc,
    Call,
    CallInto,
    ConstArc,
    ConstBytes,
    ConstScalar,
    ContBind,
    ContResume,
    Convert,
    Drop,
    DropReuse,
    Function,
    If,
    IndexLoad,
    InitBytes,
    LoadTag,
    Move,
    Program,
    Project,
    Retain,
    Return,
    SpanAlloc,
    SpanLen,
    SpanRaw,
    SpanSet,
    SpanSubspan,
    Stmt,
    StoreArc,
    TailCall,
    TaskRun,
    TaskStart,
    Unary,
    Unreachable,
    ValType,
    WriteArcHole,
    statements,
)

__all__ = [
    "EMPTY_RAW",
    "Block",
    "RawOwners",
    "RetShape",
    "Tail",
    "box_size_key",
    "effect",
    "extern_names_of",
    "join_branches",
    "live_rc_of",
    "map_tails",
    "order_drops",
    "owning_locals",
    "ret_shape",
    "scan_raw_owners",
    "stack_locals_of",
    "stmt_diverges",
    "tails",
    "with_live_rc",
]


#
# Public API
#


type Block = tuple[Stmt, ...]
type RetShape = tuple[str, ValType | None]


@dataclass(frozen=True)
class Tail:
    """The end of one path: the statements that ran before its last block, that
    block, and the local that holds the function's result after it."""

    before: Block
    block: Block
    target: int | None


@dataclass(frozen=True)
class RawOwners:
    """Enclosing owning locals for `Ptr(T)` values (propagated) and `BorrowArc` views (non-propagated)."""

    ptrs: Mapping[int, frozenset[int]]
    views: Mapping[int, frozenset[int]]

    def of(self, lid: int) -> frozenset[int]:
        return self.ptrs.get(lid, frozenset()) | self.views.get(lid, frozenset())


EMPTY_RAW = RawOwners({}, {})


@dataclass(frozen=True)
class Effect:
    """The locals a statement defines, takes ownership of, and only reads."""

    defs: tuple[int, ...] = ()
    owned: tuple[int, ...] = ()
    borrowed: tuple[int, ...] = ()

    @property
    def uses(self) -> tuple[int, ...]:
        return (*self.owned, *self.borrowed)


def extern_names_of(program: Program) -> frozenset[str]:
    return frozenset(e.name for e in program.externs)


def map_tails(
    body: Block,
    ret_slot: int | None,
    leaf: Callable[[Tail], Block],
    *,
    in_tail: bool,
) -> Block:
    """`body` with `leaf` applied to each of its tails. A `Return`, or a `Move`
    into the result, is left out after a tail that now ends the function."""

    def visit(before: Block, block: Block, target: int | None, in_tail: bool) -> Block:
        match block[-1] if block else None:
            case Return(value=value) as last:
                result = ret_slot if ret_slot is not None else value
                return ended(visit(before, block[:-1], result, True), last)
            case _ if not in_tail:
                return block
            case If(cond=cond, then=yes, otherwise=no):
                inner = (*before, *block[:-1])
                return (
                    *block[:-1],
                    If(
                        cond,
                        visit(inner, yes, target, True),
                        visit(inner, no, target, True),
                    ),
                )
            case Move(dst=dst, src=src) as last if dst == target:
                return ended(visit(before, block[:-1], src, True), last)
            case _:
                return leaf(Tail(before, block, target))

    def ended(block: Block, last: Stmt) -> Block:
        return block if block_terminates(block) else (*block, last)

    return visit((), body, None, in_tail)


def tails(body: Block, ret_slot: int | None, *, in_tail: bool) -> list[Tail]:
    found: list[Tail] = []

    def keep(tail: Tail) -> Block:
        found.append(tail)
        return tail.block

    map_tails(body, ret_slot, keep, in_tail=in_tail)
    return found


def ret_shape(fn: Function) -> RetShape:
    if fn.ret_slot is not None:
        return ("slot", None)
    return ("scalar", fn.result_scalar)


def stack_locals_of(fn: Function) -> frozenset[int]:
    """Local IDs of stack-allocated `AllocArc`, `ArrayToSpan`, and `SpanAlloc` in `fn`."""
    return frozenset(
        stmt.dst
        for stmt in statements(fn.body)
        if (isinstance(stmt, AllocArc) and stmt.stack)
        or (isinstance(stmt, ArrayToSpan) and stmt.stack)
        or (isinstance(stmt, SpanAlloc) and stmt.stack_len is not None)
    )


def owning_locals(
    fn: Function, borrowed_lids: AbstractSet[int] = frozenset()
) -> set[int]:
    return {
        d.id
        for d in fn.locals
        if d.id != fn.ret_slot
        and d.layout.has_rc
        and d.storage != "view"
        and d.id not in borrowed_lids
    }


def stmt_diverges(stmt: Stmt) -> bool:
    return isinstance(stmt, Call | Await) and stmt.returns_never


def box_size_key(boxes: tuple[BoxDesc, ...], box_id: int) -> tuple[int, int]:
    desc = boxes[box_id]
    return (desc.header, desc.payload.size)


def scan_raw_owners(
    stmts: tuple[Stmt, ...],
    outer: RawOwners,
    owning: set[int],
    stack_locals: AbstractSet[int] = frozenset(),
) -> tuple[RawOwners, set[int]]:
    """Map `Ptr(T)`, `BorrowArc` views, and locals holding stack-allocated
    `Arc`/`Span` buffers to their enclosing owning locals."""
    ptrs = dict(outer.ptrs)
    views = dict(outer.views)
    defined: set[int] = set()

    def owners_of(lid: int | None) -> frozenset[int]:
        if lid is None:
            return frozenset()
        found = ptrs.get(lid, frozenset[int]())
        return found | frozenset((lid,)) if lid in stack_locals else found

    def record(dst: int, owners: frozenset[int]) -> None:
        # Only owning locals (having RC fields) can hold stack `Arc`/`Span`
        # allocations; non-owning locals (scalars, `Ptr(T)`) keep only `SpanRaw` owners.
        kept = owners if dst in owning else owners - stack_locals
        if kept:
            ptrs[dst] = kept

    for stmt in stmts:
        defined.update(defs_of(stmt))
        match stmt:
            case SpanRaw(dst=d, src=s):
                owners = ptrs.get(s, frozenset[int]())
                if s in owning:
                    owners = owners | frozenset((s,))
                if owners:
                    ptrs[d] = owners
            case BorrowArc(dst=d, src=s):
                if s in owning:
                    views[d] = frozenset((s,))
                if owners := owners_of(s):
                    ptrs[d] = owners
            case (
                Move(dst=d, src=s)
                | Project(dst=d, src=s)
                | IndexLoad(dst=d, src=s)
                | AllocArc(dst=d, src=s)
                | ArrayToSpan(dst=d, src=s)
                | SpanAlloc(dst=d, fill=s)
                | SpanSubspan(dst=d, src=s)
            ) if d is not None:
                record(d, owners_of(s))
            case Assemble(dst=d, fields=fields):
                record(
                    d,
                    frozenset[int]().union(*(owners_of(src) for _, src in fields)),
                )
            case SpanSet(dst=d, src=s, value=v):
                record(d, owners_of(s) | owners_of(v))
            case If(then=yes, otherwise=no):
                cur = RawOwners(ptrs, views)
                yes_raw, yes_def = scan_raw_owners(yes, cur, owning, stack_locals)
                no_raw, no_def = scan_raw_owners(no, cur, owning, stack_locals)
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


def order_drops(lids: Iterable[int], raw_owners: RawOwners) -> tuple[int, ...]:
    """Order drops LIFO by local ID while dropping derived locals before their `raw_owners`."""
    todo = sorted(set(lids))
    if len(todo) <= 1:
        return tuple(todo)
    pending = set(todo)
    visited: set[int] = set()
    post: list[int] = []

    def visit(lid: int) -> None:
        if lid in visited:
            return
        visited.add(lid)
        for owner in sorted(raw_owners.of(lid) & pending):
            visit(owner)
        post.append(lid)

    for lid in todo:
        visit(lid)
    post.reverse()
    return tuple(post)


def join_branches(
    cond: int,
    yes: tuple[Stmt, ...],
    live_yes: frozenset[int],
    no: tuple[Stmt, ...],
    live_no: frozenset[int],
    raw_owners: RawOwners = EMPTY_RAW,
) -> tuple[If, set[int]]:
    """The `If` of two branches, each first dropping what only the other keeps
    live, and what is live on entry to it."""
    drop_yes = (Drop(lid) for lid in order_drops(live_no - live_yes, raw_owners))
    drop_no = (Drop(lid) for lid in order_drops(live_yes - live_no, raw_owners))
    return If(cond, (*drop_yes, *yes), (*drop_no, *no)), set(live_yes | live_no)


def block_terminates(stmts: Block) -> bool:
    for stmt in stmts:
        match stmt:
            case Unreachable() | Return() | TailCall():
                return True
            case _ if stmt_diverges(stmt):
                return True
            case If(then=yes, otherwise=no):
                if block_terminates(yes) and block_terminates(no):
                    return True
            case _:
                pass
    return False


def effect(
    stmt: Stmt,
    extern_names: AbstractSet[str],
    borrowed: Mapping[str, AbstractSet[int]],
    stack_locals: AbstractSet[int] = frozenset(),
) -> Effect:
    """What `stmt` does with its locals; scalar operands are left out."""
    eff = raw_effect(stmt, extern_names, borrowed)
    if (
        stack_locals
        and not isinstance(stmt, Drop)
        and any(u in stack_locals for u in eff.owned)
    ):
        return Effect(
            eff.defs,
            owned=tuple(u for u in eff.owned if u not in stack_locals),
            borrowed=(*eff.borrowed, *(u for u in eff.owned if u in stack_locals)),
        )
    return eff


def raw_effect(
    stmt: Stmt,
    extern_names: AbstractSet[str],
    borrowed: Mapping[str, AbstractSet[int]],
) -> Effect:
    match stmt:
        case (
            ConstScalar(dst=d)
            | ConstBytes(dst=d)
            | ConstArc(dst=d)
            | InitBytes(dst=d)
            | Unary(dst=d)
            | Convert(dst=d)
        ):
            return Effect((d,))
        case Binary(dst=d, left=left, right=right):
            return Effect((d,), borrowed=(left, right))
        case Move(dst=d, src=s) | SpanSubspan(dst=d, src=s):
            return Effect((d,), owned=(s,))
        case Retain(local=s):
            return Effect(borrowed=(s,))
        case Drop(local=s) | StoreArc(src=s) | TaskRun(task=s):
            return Effect(owned=(s,))
        case DropReuse(token=tok, local=s):
            return Effect((tok,), owned=(s,))
        case (
            LoadTag(dst=d, src=s)
            | SpanLen(dst=d, src=s)
            | SpanRaw(dst=d, src=s)
            | BorrowArc(dst=d, src=s)
        ):
            return Effect((d,), borrowed=(s,))
        case Project(dst=d, src=s):
            return Effect(some(d), borrowed=(s,))
        case IndexLoad(dst=d, src=s) | SpanAlloc(dst=d, fill=s):
            return Effect(some(d), borrowed=some(s))
        case Assemble(dst=d, fields=fields):
            return Effect((d,), owned=tuple(src for _, src in fields))
        case AllocArc(dst=d, src=s, reuse=tok):
            return Effect((d,), owned=some(s, tok))
        case ArrayToSpan(dst=d, src=s) | TaskStart(dst=d, body=s):
            return Effect((d,), owned=some(s))
        case SpanSet(dst=d, src=s, value=v) | ContBind(dst=d, cont=s, value=v):
            return Effect((d,), owned=some(s, v))
        case ContResume(cont=c, value=v):
            return Effect(owned=some(c, v))
        case Call(dst=d, callee=callee, args=args) if callee in extern_names:
            return Effect(some(d), borrowed=args)
        case Call(dst=d, callee=callee, args=args):
            return Effect(some(d), *split_args(args, borrowed.get(callee, frozenset())))
        case TailCall(callee=callee, args=args):
            return Effect((), *split_args(args, borrowed.get(callee, frozenset())))
        case CallInto(dst=d, callee=callee, args=args):
            # `args` follow the out pointer, which is the callee's first parameter.
            lent = {index - 1 for index in borrowed.get(callee, frozenset())}
            return Effect((d,), *split_args(args, lent))
        case WriteArcHole(next_out=d, fields=fields, reuse=tok):
            return Effect((d,), owned=(*(src for _, src in fields), *some(tok)))
        case Await(dst=d, args=args):
            return Effect(some(d), owned=args)
        case Return(value=v):
            return Effect(owned=some(v))
        case If() | Unreachable():
            return Effect()


def live_rc_of(stmt: Stmt) -> tuple[int, ...] | None:
    """The locals `stmt` says it holds while it runs, if it can unwind."""
    match stmt:
        case (
            Call(live_rc=live_rc)
            | CallInto(live_rc=live_rc)
            | Await(live_rc=live_rc)
            | TaskRun(live_rc=live_rc)
            | ContResume(live_rc=live_rc)
        ):
            return live_rc
        case _:
            return None


def with_live_rc(stmt: Stmt, live_rc: tuple[int, ...]) -> Stmt:
    return stmt if live_rc_of(stmt) is None else replace(stmt, live_rc=live_rc)


#
# Helpers
#


def defs_of(stmt: Stmt) -> tuple[int, ...]:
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
