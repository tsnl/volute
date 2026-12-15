"""Interprocedural escape analysis for ANF (`anf.Program -> anf.Program`).

Computes a 2-channel, 3-level escape lattice (`NONE < CALL < THREAD`) per local:
- `esc`: whether the value itself leaves its allocating frame (`CALL`) or may
  cross to host C / another coroutine (`THREAD`).
- `content`: whether a field or element stored *inside* the value (struct, enum,
  array, `Arc` payload, or `Span` element) leaves its allocating frame or thread.

This drives two optimizations from one analysis:
1. **Stack allocation (`esc == NONE`):** promotes non-escaping `AllocArc`,
   `ArrayToSpan`, and constant-length `SpanAlloc` (up to `STACK_ALLOC_MAX_BYTES`)
   onto the allocating frame's stack — including allocations stored inside
   non-escaping structs, enums, arrays, boxes, and spans.
2. **Non-atomic RC (`< THREAD`):** clears `BoxDesc.atomic` and `SpanBufDesc.atomic`
   on every heap descriptor not transitively reachable from a `THREAD`-escaping local.
"""

from collections import Counter
from dataclasses import dataclass, field, replace
from enum import IntEnum

from .anf import (
    AllocArc,
    ArrayToSpan,
    Assemble,
    Await,
    BorrowArc,
    Call,
    ConstScalar,
    ContBind,
    ContResume,
    Function,
    If,
    IndexLoad,
    Move,
    Program,
    Project,
    RcArc,
    RcArray,
    RcCases,
    RcFields,
    RcPlan,
    RcSpan,
    Return,
    SpanAlloc,
    SpanRaw,
    SpanSet,
    SpanSubspan,
    Stmt,
    TaskStart,
    statements,
)
from .anf_ops import effect, extern_names_of, ret_shape, tails

__all__ = ["analyze_escape"]


#
# Public API
#


# Cap stack-promoted buffers at one 4 KiB page so large arrays/boxes never
# threaten fixed fiber stacks.
STACK_ALLOC_MAX_BYTES = 4096


def analyze_escape(program: Program) -> Program:
    """Promote non-escaping `Arc`/`Span` allocations to the stack and downgrade
    thread-local `BoxDesc`/`SpanBufDesc` descriptors to non-atomic RC."""
    return EscapeAnalyzer(program).run()


#
# Escape lattice and fixed-point analysis
#


class Escape(IntEnum):
    NONE = 0
    CALL = 1
    THREAD = 2


@dataclass
class EscapeAnalyzer:
    program: Program
    extern_names: frozenset[str] = field(init=False)
    fn_by_name: dict[str, Function] = field(init=False)
    stmts_by_fn: dict[str, tuple[Stmt, ...]] = field(init=False)
    esc: dict[str, list[Escape]] = field(init=False)
    content: dict[str, list[Escape]] = field(init=False)
    mutated_span: dict[str, list[bool]] = field(init=False)
    return_esc: dict[str, Escape] = field(init=False)
    return_content: dict[str, Escape] = field(init=False)
    in_same_scc: dict[str, frozenset[str]] = field(init=False)

    def __post_init__(self) -> None:
        self.extern_names = extern_names_of(self.program)
        self.fn_by_name = {fn.name: fn for fn in self.program.functions}
        self.stmts_by_fn = {
            fn.name: tuple(statements(fn.body)) for fn in self.program.functions
        }
        self.esc = {
            fn.name: [Escape.NONE] * len(fn.locals) for fn in self.program.functions
        }
        self.content = {
            fn.name: [Escape.NONE] * len(fn.locals) for fn in self.program.functions
        }
        self.mutated_span = {
            fn.name: [False] * len(fn.locals) for fn in self.program.functions
        }
        self.return_esc = {
            fn.name: Escape.THREAD if fn.export is not None else Escape.CALL
            for fn in self.program.functions
        }
        self.return_content = {
            fn.name: Escape.THREAD if fn.export is not None else Escape.CALL
            for fn in self.program.functions
        }
        self.in_same_scc = compute_sccs(self.program.functions, self.stmts_by_fn)

    def run(self) -> Program:
        self._seed()
        self._solve()
        thread_boxes, thread_spans = self._thread_escaping_descs()
        boxes = tuple(
            replace(desc, atomic=bid in thread_boxes)
            for bid, desc in enumerate(self.program.boxes)
        )
        spans = tuple(
            replace(desc, atomic=sid in thread_spans)
            for sid, desc in enumerate(self.program.span_bufs)
        )
        functions = tuple(self._promote_stack(fn) for fn in self.program.functions)
        return replace(self.program, functions=functions, boxes=boxes, span_bufs=spans)

    def _raise_esc(self, fn_name: str, lid: int, level: Escape) -> bool:
        levels = self.esc[fn_name]
        if level > levels[lid]:
            levels[lid] = level
            return True
        return False

    def _raise_content(self, fn_name: str, lid: int, level: Escape) -> bool:
        levels = self.content[fn_name]
        if level > levels[lid]:
            levels[lid] = level
            return True
        return False

    def _raise_both(self, fn_name: str, lid: int, level: Escape) -> bool:
        a = self._raise_esc(fn_name, lid, level)
        b = self._raise_content(fn_name, lid, level)
        return a or b

    def _mark_mutated(self, fn_name: str, lid: int) -> bool:
        flags = self.mutated_span[fn_name]
        if not flags[lid]:
            flags[lid] = True
            return True
        return False

    def _seed(self) -> None:
        shapes = {
            fn.name: ret_shape(fn) for fn in self.program.functions if fn.export is None
        }
        for fn in self.program.functions:
            ret_level = self.return_esc[fn.name]
            if fn.ret_slot is not None:
                self._raise_both(fn.name, fn.ret_slot, ret_level)
            # Never stack-allocate anything passed into a cyclic tail call so
            # O(1)-stack `musttail` recursion is always preserved.
            if fn.export is None:
                scc = self.in_same_scc[fn.name]
                fn_shape = shapes[fn.name]
                for tail in tails(fn.body, fn.ret_slot, in_tail=fn.returns_never):
                    if (
                        tail.block
                        and isinstance(last := tail.block[-1], Call)
                        and last.dst == tail.target
                        and last.callee in scc
                        and shapes.get(last.callee) == fn_shape
                    ):
                        for arg in last.args:
                            self._raise_both(fn.name, arg, Escape.CALL)

            for stmt in self.stmts_by_fn[fn.name]:
                match stmt:
                    case Return(value=val) if val is not None:
                        self._raise_both(fn.name, val, ret_level)
                    case Call(dst=d, callee=callee, args=args) if (
                        callee in self.extern_names
                    ):
                        for arg in args:
                            self._raise_both(fn.name, arg, Escape.THREAD)
                        if d is not None:
                            self._raise_both(fn.name, d, Escape.THREAD)
                    case SpanRaw(src=s):
                        self._raise_both(fn.name, s, Escape.THREAD)
                    case SpanSet(src=s):
                        # Keep COW-mutated spans heap-backed so `span.set`
                        # mutates in place when unique instead of always copying.
                        self._mark_mutated(fn.name, s)
                    case TaskStart(dst=d, body=body, entry_fn=entry_fn):
                        self._raise_both(fn.name, d, Escape.THREAD)
                        if body is not None:
                            self._raise_both(fn.name, body, Escape.THREAD)
                        entry = self.fn_by_name[entry_fn]
                        for pid in entry.param_locals:
                            self._raise_both(entry_fn, pid, Escape.THREAD)
                    case Await(dst=d, callee=callee, args=args):
                        if d is not None:
                            self._raise_both(fn.name, d, Escape.THREAD)
                        for arg in args:
                            self._raise_both(fn.name, arg, Escape.THREAD)
                        if callee in self.fn_by_name:
                            for pid in self.fn_by_name[callee].param_locals:
                                self._raise_both(callee, pid, Escape.THREAD)
                    case ContResume(cont=c, value=v):
                        self._raise_both(fn.name, c, Escape.THREAD)
                        if v is not None:
                            self._raise_both(fn.name, v, Escape.THREAD)
                    case ContBind(dst=d, cont=c, value=v):
                        self._raise_both(fn.name, d, Escape.THREAD)
                        self._raise_both(fn.name, c, Escape.THREAD)
                        if v is not None:
                            self._raise_both(fn.name, v, Escape.THREAD)
                    case _:
                        pass

    def _solve(self) -> None:
        changed = True
        while changed:
            changed = False
            for fn in self.program.functions:
                levels = self.esc[fn.name]
                contents = self.content[fn.name]
                mutated = self.mutated_span[fn.name]
                if fn.ret_slot is not None:
                    if self._raise_esc(fn.name, fn.ret_slot, self.return_esc[fn.name]):
                        changed = True
                    if self._raise_content(
                        fn.name, fn.ret_slot, self.return_content[fn.name]
                    ):
                        changed = True
                for stmt in self.stmts_by_fn[fn.name]:
                    if self._step(fn, levels, contents, mutated, stmt):
                        changed = True

    def _step(
        self,
        fn: Function,
        levels: list[Escape],
        contents: list[Escape],
        mutated: list[bool],
        stmt: Stmt,
    ) -> bool:
        fn_name = fn.name
        changed = False
        match stmt:
            case Return(value=val) if val is not None:
                if self._raise_esc(fn_name, val, self.return_esc[fn_name]):
                    changed = True
                if self._raise_content(fn_name, val, self.return_content[fn_name]):
                    changed = True
                if (
                    levels[val] == Escape.THREAD
                    and self.return_esc[fn_name] < Escape.THREAD
                ):
                    self.return_esc[fn_name] = Escape.THREAD
                    changed = True
                if (
                    contents[val] == Escape.THREAD
                    and self.return_content[fn_name] < Escape.THREAD
                ):
                    self.return_content[fn_name] = Escape.THREAD
                    changed = True
            case Move(dst=d, src=s):
                if self._raise_esc(fn_name, s, levels[d]):
                    changed = True
                if self._raise_content(fn_name, s, contents[d]):
                    changed = True
                if levels[s] == Escape.THREAD and self._raise_both(
                    fn_name, d, Escape.THREAD
                ):
                    changed = True
                if mutated[d] and self._mark_mutated(fn_name, s):
                    changed = True
            case BorrowArc(dst=d, src=s):
                # `d` views `s`'s payload; escaping a field of `d` escapes `s`'s content.
                if self._raise_content(fn_name, s, max(levels[d], contents[d])):
                    changed = True
                if levels[s] == Escape.THREAD and self._raise_both(
                    fn_name, d, Escape.THREAD
                ):
                    changed = True
            case Project(dst=d, src=s) if d is not None:
                if fn.locals[d].layout.has_rc:
                    elem_level = max(levels[d], contents[d])
                    if elem_level > Escape.NONE and self._raise_content(
                        fn_name, s, elem_level
                    ):
                        changed = True
                if levels[s] == Escape.THREAD and self._raise_both(
                    fn_name, d, Escape.THREAD
                ):
                    changed = True
            case IndexLoad(dst=d, src=s) if d is not None and s is not None:
                if fn.locals[d].layout.has_rc:
                    elem_level = max(levels[d], contents[d])
                    if elem_level > Escape.NONE and self._raise_content(
                        fn_name, s, elem_level
                    ):
                        changed = True
                if levels[s] == Escape.THREAD and self._raise_both(
                    fn_name, d, Escape.THREAD
                ):
                    changed = True
            case Assemble(dst=d, fields=fields):
                # Works uniformly for structs, enums, and fixed arrays.
                field_level = max(levels[d], contents[d])
                for _, src in fields:
                    if self._raise_both(fn_name, src, field_level):
                        changed = True
            case AllocArc(dst=d, src=src) if src is not None:
                payload_level = max(levels[d], contents[d])
                if self._raise_both(fn_name, src, payload_level):
                    changed = True
            case ArrayToSpan(dst=d, src=s) if s is not None:
                elem_level = max(levels[d], contents[d])
                if self._raise_both(fn_name, s, elem_level):
                    changed = True
            case SpanAlloc(dst=d, fill=fill) if fill is not None:
                elem_level = max(levels[d], contents[d])
                if self._raise_both(fn_name, fill, elem_level):
                    changed = True
            case SpanSubspan(dst=d, src=s):
                if self._raise_esc(fn_name, s, levels[d]):
                    changed = True
                if self._raise_content(fn_name, s, contents[d]):
                    changed = True
                if levels[s] == Escape.THREAD and self._raise_both(
                    fn_name, d, Escape.THREAD
                ):
                    changed = True
                if mutated[d] and self._mark_mutated(fn_name, s):
                    changed = True
            case SpanSet(dst=d, src=s, value=v):
                if self._raise_esc(fn_name, s, levels[d]):
                    changed = True
                if self._raise_content(fn_name, s, contents[d]):
                    changed = True
                if levels[s] == Escape.THREAD and self._raise_both(
                    fn_name, d, Escape.THREAD
                ):
                    changed = True
                if v is not None and self._raise_both(
                    fn_name, v, max(Escape.CALL, levels[d], contents[d])
                ):
                    changed = True
            case Call(dst=d, callee=callee, args=args) if callee in self.fn_by_name:
                target = self.fn_by_name[callee]
                target_levels = self.esc[callee]
                target_contents = self.content[callee]
                target_mutated = self.mutated_span[callee]
                for arg, pid in zip(args, target.param_locals, strict=True):
                    if self._raise_esc(fn_name, arg, target_levels[pid]):
                        changed = True
                    if self._raise_content(fn_name, arg, target_contents[pid]):
                        changed = True
                    if target_mutated[pid] and self._mark_mutated(fn_name, arg):
                        changed = True
                    if levels[arg] == Escape.THREAD and self._raise_both(
                        callee, pid, Escape.THREAD
                    ):
                        changed = True
                if d is not None:
                    if (
                        levels[d] == Escape.THREAD
                        and self.return_esc[callee] < Escape.THREAD
                    ):
                        self.return_esc[callee] = Escape.THREAD
                        changed = True
                    if (
                        contents[d] == Escape.THREAD
                        and self.return_content[callee] < Escape.THREAD
                    ):
                        self.return_content[callee] = Escape.THREAD
                        changed = True
                    if self.return_esc[callee] == Escape.THREAD and self._raise_both(
                        fn_name, d, Escape.THREAD
                    ):
                        changed = True
                    if self.return_content[
                        callee
                    ] == Escape.THREAD and self._raise_content(
                        fn_name, d, Escape.THREAD
                    ):
                        changed = True
            case _:
                pass
        return changed

    def _thread_escaping_descs(self) -> tuple[set[int], set[int]]:
        """Every `box_id` and `span_id` transitively reachable from any `THREAD`-escaping local."""
        thread_boxes: set[int] = set()
        thread_spans: set[int] = set()

        def mark_plan(plan: RcPlan | None) -> None:
            match plan:
                case None:
                    return
                case RcArc(box_id=bid):
                    if bid not in thread_boxes:
                        thread_boxes.add(bid)
                        mark_plan(self.program.boxes[bid].payload.rc)
                case RcSpan(span_id=sid):
                    if sid not in thread_spans:
                        thread_spans.add(sid)
                        mark_plan(self.program.span_bufs[sid].element.rc)
                case RcFields(fields=fields):
                    for _, child in fields:
                        mark_plan(child)
                case RcArray(element=elem):
                    mark_plan(elem)
                case RcCases(cases=cases):
                    for _, child in cases:
                        mark_plan(child)
                case _:
                    return

        for fn in self.program.functions:
            levels = self.esc[fn.name]
            for decl in fn.locals:
                if levels[decl.id] == Escape.THREAD:
                    mark_plan(decl.layout.rc)
        return thread_boxes, thread_spans

    def _promote_stack(self, fn: Function) -> Function:
        """Promote `NO_ESCAPE` `AllocArc`, `ArrayToSpan`, and constant-length
        `SpanAlloc` statements in `fn` to stack allocation."""
        levels = self.esc[fn.name]
        mutated = self.mutated_span[fn.name]
        stmts = self.stmts_by_fn[fn.name]
        scopes = FunctionScopes.scan(fn, self.extern_names)

        # Single-def integer constants (propagated across moves) for constant-length `SpanAlloc`.
        const_ints: dict[int, int] = {}
        for stmt in stmts:
            match stmt:
                case ConstScalar(dst=d, value=v) if (
                    isinstance(v, int)
                    and not isinstance(v, bool)
                    and scopes.def_counts[d] == 1
                ):
                    const_ints[d] = v
                case Move(dst=d, src=s) if (
                    s in const_ints and scopes.def_counts[d] == 1
                ):
                    const_ints[d] = const_ints[s]
                case _:
                    pass

        stack_arcs: set[int] = set()
        stack_array_spans: set[int] = set()
        stack_alloc_spans: dict[int, int] = {}

        for stmt in stmts:
            match stmt:
                case AllocArc(dst=d, box_id=bid):
                    desc = self.program.boxes[bid]
                    if (
                        levels[d] == Escape.NONE
                        and desc.header + desc.payload.size <= STACK_ALLOC_MAX_BYTES
                        and scopes.dominates_derived(d)
                    ):
                        stack_arcs.add(d)
                case ArrayToSpan(dst=d, length=length, span_id=sid):
                    elem = self.program.span_bufs[sid].element
                    if (
                        levels[d] == Escape.NONE
                        and not mutated[d]
                        and 0 < length * elem.size <= STACK_ALLOC_MAX_BYTES
                        and scopes.dominates_derived(d)
                    ):
                        stack_array_spans.add(d)
                case SpanAlloc(dst=d, count=count_lid, span_id=sid):
                    elem = self.program.span_bufs[sid].element
                    const_n = const_ints.get(count_lid)
                    if (
                        levels[d] == Escape.NONE
                        and not mutated[d]
                        and const_n is not None
                        and 0 < const_n * elem.size <= STACK_ALLOC_MAX_BYTES
                        and scopes.dominates_derived(d)
                    ):
                        stack_alloc_spans[d] = const_n
                case _:
                    pass

        if not stack_arcs and not stack_array_spans and not stack_alloc_spans:
            return fn
        return replace(
            fn,
            body=rewrite_stack_allocs(
                fn.body, stack_arcs, stack_array_spans, stack_alloc_spans
            ),
        )


#
# Lexical block domination & derivation graph
#


@dataclass
class FunctionScopes:
    """Tracks block ancestry, definition counts, and local derivation edges so a
    stack allocation inside an `If` branch is promoted only when it dominates
    every local that derives from it."""

    parent: dict[int, int | None]
    def_counts: Counter[int]
    def_block: dict[int, int]
    use_blocks: dict[int, set[int]]
    derived: dict[int, set[int]]

    @staticmethod
    def scan(fn: Function, extern_names: frozenset[str]) -> FunctionScopes:
        parent: dict[int, int | None] = {0: None}
        def_counts: Counter[int] = Counter()
        def_block: dict[int, int] = dict.fromkeys(fn.param_locals, 0)
        use_blocks: dict[int, set[int]] = {}
        derived: dict[int, set[int]] = {}
        next_block = 1

        def link(src: int | None, dst: int | None) -> None:
            if src is not None and dst is not None:
                decl = fn.locals[dst]
                if decl.layout.has_rc or decl.storage == "view":
                    derived.setdefault(src, set()).add(dst)

        def walk(stmts: tuple[Stmt, ...], bid: int) -> None:
            nonlocal next_block
            for stmt in stmts:
                eff = effect(stmt, extern_names, {})
                for d in eff.defs:
                    def_counts[d] += 1
                    def_block.setdefault(d, bid)
                for u in eff.uses:
                    use_blocks.setdefault(u, set()).add(bid)
                match stmt:
                    case (
                        Move(dst=d, src=s)
                        | BorrowArc(dst=d, src=s)
                        | Project(dst=d, src=s)
                        | IndexLoad(dst=d, src=s)
                        | AllocArc(dst=d, src=s)
                        | ArrayToSpan(dst=d, src=s)
                        | SpanAlloc(dst=d, fill=s)
                        | SpanSubspan(dst=d, src=s)
                    ):
                        link(s, d)
                    case Assemble(dst=d, fields=fields):
                        for _, src in fields:
                            link(src, d)
                    case SpanSet(dst=d, src=s, value=v):
                        link(s, d)
                        link(v, d)
                    case If(cond=cond, then=yes, otherwise=no):
                        use_blocks.setdefault(cond, set()).add(bid)
                        yes_id = next_block
                        no_id = next_block + 1
                        next_block += 2
                        parent[yes_id] = bid
                        parent[no_id] = bid
                        walk(yes, yes_id)
                        walk(no, no_id)
                    case _:
                        pass

        walk(fn.body, 0)
        return FunctionScopes(parent, def_counts, def_block, use_blocks, derived)

    def dominates(self, anc: int, node: int) -> bool:
        cur: int | None = node
        while cur is not None:
            if cur == anc:
                return True
            cur = self.parent[cur]
        return False

    def dominates_derived(self, lid: int) -> bool:
        """True iff `lid` is single-def and its defining block dominates every
        local (and every use of every local) transitively derived from `lid`."""
        if self.def_counts[lid] != 1:
            return False
        root_block = self.def_block[lid]
        if root_block == 0:
            return True
        seen: set[int] = {lid}
        work: list[int] = [lid]
        while work:
            cur = work.pop()
            for ub in self.use_blocks.get(cur, ()):
                if not self.dominates(root_block, ub):
                    return False
            for nxt in self.derived.get(cur, ()):
                if nxt not in seen:
                    if self.def_counts[nxt] != 1 or not self.dominates(
                        root_block, self.def_block[nxt]
                    ):
                        return False
                    seen.add(nxt)
                    work.append(nxt)
        return True


#
# Helpers
#


def rewrite_stack_allocs(
    stmts: tuple[Stmt, ...],
    stack_arcs: set[int],
    stack_array_spans: set[int],
    stack_alloc_spans: dict[int, int],
) -> tuple[Stmt, ...]:
    out: list[Stmt] = []
    for stmt in stmts:
        match stmt:
            case AllocArc(dst=d) if d in stack_arcs:
                out.append(replace(stmt, stack=True))
            case ArrayToSpan(dst=d) if d in stack_array_spans:
                out.append(replace(stmt, stack=True))
            case SpanAlloc(dst=d) if d in stack_alloc_spans:
                out.append(replace(stmt, stack_len=stack_alloc_spans[d]))
            case If(cond=cond, then=yes, otherwise=no):
                out.append(
                    If(
                        cond,
                        rewrite_stack_allocs(
                            yes, stack_arcs, stack_array_spans, stack_alloc_spans
                        ),
                        rewrite_stack_allocs(
                            no, stack_arcs, stack_array_spans, stack_alloc_spans
                        ),
                    )
                )
            case _:
                out.append(stmt)
    return tuple(out)


def compute_sccs(
    functions: tuple[Function, ...],
    stmts_by_fn: dict[str, tuple[Stmt, ...]],
) -> dict[str, frozenset[str]]:
    """Map each function name to the set of internal functions in its call-graph SCC
    that can reach it via at least one call edge (empty if non-recursive)."""
    internal = {fn.name for fn in functions}
    edges: dict[str, set[str]] = {
        fn.name: {
            stmt.callee
            for stmt in stmts_by_fn[fn.name]
            if isinstance(stmt, Call) and stmt.callee in internal
        }
        for fn in functions
    }
    index_by_node: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: dict[str, frozenset[str]] = {}
    next_index = 0

    def visit(node: str) -> None:
        nonlocal next_index
        index_by_node[node] = next_index
        lowlink[node] = next_index
        next_index += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in edges[node]:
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
            cyclic = len(component) > 1 or node in edges[node]
            members = frozenset(component) if cyclic else frozenset[str]()
            for member in component:
                result[member] = members

    for name in edges:
        if name not in index_by_node:
            visit(name)
    return result
