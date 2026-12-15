"""Static Perceus ownership verifier for ANF programs."""

from collections import Counter

from .anf import (
    Await,
    Call,
    CallInto,
    ContResume,
    Drop,
    Function,
    If,
    Program,
    Retain,
    Return,
    Stmt,
    TailCall,
    TaskRun,
    Unreachable,
)
from .anf_ops import (
    EMPTY_RAW,
    RawOwners,
    call_facts,
    effect,
    owning_locals,
    scan_raw_owners,
    stmt_diverges,
)
from .excepts import InternalError

__all__ = ["verify"]


#
# Public API
#


def verify(program: Program) -> None:
    """Statically verify Perceus ownership balance on every path of every ANF function."""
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
# Function verifier
#


def verify_function(
    fn: Function,
    extern_names: frozenset[str],
    never_callees: frozenset[str],
    borrowed_by_fn: dict[str, frozenset[int]],
) -> None:
    borrowed_lids = frozenset(fn.borrowed_params)
    owning = owning_locals(fn, borrowed_lids)

    def fail(msg: str) -> None:
        raise InternalError(f"ANF verifier ({fn.name}): {msg}")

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
        stmts: tuple[Stmt, ...],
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
                case If(then=yes, otherwise=no):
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
                case Return():
                    if cur:
                        fail(f"leaked owned locals on return: {sorted(cur)}")
                    return None
                case TailCall(callee=callee):
                    if callee in extern_names:
                        fail(f"TailCall to extern {callee}")
                    if cur:
                        fail(
                            f"leaked owned locals before TailCall({callee}): {sorted(cur)}"
                        )
                    return None
                case Unreachable():
                    return None
                case Drop(local=s) if s not in owning:
                    fail(f"Drop on non-owning local {s}")
                case Retain(local=s):
                    if s not in owning:
                        fail(f"Retain on non-owning local {s}")
                    cur[s] += 1
                case (
                    Call(live_rc=live_rc)
                    | CallInto(live_rc=live_rc)
                    | Await(live_rc=live_rc)
                    | TaskRun(live_rc=live_rc)
                    | ContResume(live_rc=live_rc)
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
