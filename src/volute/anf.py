"""ANF IR datatypes (`anf.Program`): layouts, RC plans, and ANF statements."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from . import vocab
from .source import Loc

__all__ = [
    "PTR_SIZE",
    "AllocArc",
    "ArrayToSpan",
    "Assemble",
    "Await",
    "Binary",
    "BorrowArc",
    "BoxDesc",
    "Call",
    "CallInto",
    "ConstArc",
    "ConstBytes",
    "ConstScalar",
    "ContBind",
    "ContResume",
    "Convert",
    "Drop",
    "DropReuse",
    "ExternAbi",
    "ExternDirect",
    "ExternFunc",
    "ExternRef",
    "Function",
    "HandleKind",
    "If",
    "IndexLoad",
    "InitBytes",
    "Layout",
    "LoadTag",
    "LocalDecl",
    "Move",
    "Program",
    "Project",
    "RcArc",
    "RcArray",
    "RcCases",
    "RcFields",
    "RcHandle",
    "RcPlan",
    "RcReuse",
    "RcSpan",
    "Retain",
    "Return",
    "SpanAlloc",
    "SpanBufDesc",
    "SpanLen",
    "SpanRaw",
    "SpanSet",
    "SpanSubspan",
    "Stmt",
    "Storage",
    "StoreArc",
    "TailCall",
    "TaskRun",
    "TaskStart",
    "Unary",
    "Unreachable",
    "ValType",
    "WriteArcHole",
    "align_up",
    "pointer_layout",
    "statements",
]


#
# Public API
#


PTR_SIZE = 8


def align_up(offset: int, align: int) -> int:
    return (offset + align - 1) & ~(align - 1) if align > 1 else offset


def pointer_layout(rc: RcPlan | None = None) -> Layout:
    """The layout of a pointer, counted as `rc` says."""
    return Layout(PTR_SIZE, PTR_SIZE, "ptr", rc=rc)


def statements(body: Iterable[Stmt]) -> Iterable[Stmt]:
    """Every statement in `body`, flattening nested `If` arms."""
    for stmt in body:
        yield stmt
        if isinstance(stmt, If):
            yield from statements(stmt.then)
            yield from statements(stmt.otherwise)


#
# Layouts, RC plans, heap descriptors, locals, extern ABI, and program records
#


type ValType = Literal["i1", "i8", "i16", "i32", "i64", "f32", "f64", "ptr"]
# A view is a pointer to a value of the local's layout, held elsewhere and
# not owned by the local.
type Storage = Literal["scalar", "slot", "view"]


@dataclass(frozen=True)
class RcArc:
    """An 8-byte stb-style `Arc(T)` pointer (`rc` at `ptr - 8`)."""

    offset: int
    box_id: int
    nullable: bool = False


@dataclass(frozen=True)
class RcSpan:
    """A 24-byte `Span(T)` descriptor (`{ data, len, box }`, `box` at `offset + 16`)."""

    offset: int
    span_id: int


type HandleKind = Literal["host_ref", "cont"]


@dataclass(frozen=True)
class RcHandle:
    """An 8-byte stb-style pointer (`rc` at `ptr - 8`) to what the runtime lets
    go of: a `VoluteHostRef`, or a one-shot `Cont(T)`."""

    offset: int
    kind: HandleKind
    nullable: bool = False


@dataclass(frozen=True)
class RcReuse:
    """An 8-byte nullable reuse token pointing to a uniquely owned `Arc` payload buffer."""

    box_id: int


@dataclass(frozen=True)
class RcFields:
    """RC-bearing fields of a struct or flattened composite."""

    fields: tuple[tuple[int, RcPlan], ...]


@dataclass(frozen=True)
class RcArray:
    """Fixed-length array of RC-bearing elements."""

    length: int
    stride: int
    element: RcPlan


@dataclass(frozen=True)
class RcCases:
    """Tagged enum whose listed `(tag, plan)` cases carry RC values."""

    cases: tuple[tuple[int, RcPlan], ...]


type RcPlan = RcArc | RcSpan | RcHandle | RcReuse | RcFields | RcArray | RcCases


@dataclass(frozen=True)
class Layout:
    """Natural C memory layout and structural RC plan of a concrete type."""

    size: int
    align: int
    scalar: ValType | None
    prim: vocab.PrimitiveType | None = None
    rc: RcPlan | None = None
    case_offsets: tuple[tuple[int, ...], ...] = ()
    tag_size: int = 0
    nullable_null_tag: int | None = None

    @property
    def zero_size(self) -> bool:
        return self.size == 0

    @property
    def is_aggregate(self) -> bool:
        return self.size > 0 and self.scalar is None

    @property
    def has_rc(self) -> bool:
        return self.rc is not None

    @property
    def has_tag(self) -> bool:
        return self.tag_size > 0 or self.nullable_null_tag is not None

    @property
    def storage(self) -> Storage:
        return "scalar" if self.scalar is not None else "slot"


@dataclass(frozen=True)
class BoxDesc:
    """Heap layout of an stb-style `Arc(T)` allocation (`rc` at `ptr - 8`)."""

    name: str
    payload: Layout
    header: int
    atomic: bool = True


@dataclass(frozen=True)
class SpanBufDesc:
    """Heap layout of an stb-style `ArrayBuf(T)` (`backing_len` at `-16`, `rc` at `-8`)."""

    name: str
    element: Layout
    header: int
    atomic: bool = True


@dataclass(frozen=True)
class LocalDecl:
    id: int
    name: str
    storage: Storage
    layout: Layout


@dataclass(frozen=True)
class Function:
    name: str
    locals: tuple[LocalDecl, ...]
    param_locals: tuple[int, ...]
    ret_slot: int | None
    result_scalar: ValType | None
    body: tuple[Stmt, ...]
    export: str | None = None
    returns_never: bool = False
    result_rc: RcPlan | None = None
    # A call of it needs no way to unwind: it never suspends its task.
    never_suspends: bool = False
    borrowed_params: tuple[int, ...] = ()


@dataclass(frozen=True)
class ExternDirect:
    valtype: ValType
    prim: vocab.PrimitiveType | None = None


@dataclass(frozen=True)
class ExternRef:
    """A handle, which is null for no handle where `nullable`."""

    nullable: bool


type ExternAbi = ExternDirect | ExternRef


@dataclass(frozen=True)
class ExternFunc:
    name: str
    link_name: str
    loc: Loc
    params: tuple[ExternAbi, ...]
    result: ExternAbi | None
    returns_aggregate: bool = False
    returns_never: bool = False


@dataclass(frozen=True)
class Program:
    functions: tuple[Function, ...]
    externs: tuple[ExternFunc, ...]
    config: vocab.BuildConfig
    boxes: tuple[BoxDesc, ...] = ()
    span_bufs: tuple[SpanBufDesc, ...] = ()


#
# ANF statements (value-level ANF; Perceus inserts `Retain` and `Drop`,
# promotes `TailCall`, and annotates `Call.live_rc`)
#


@dataclass(frozen=True)
class ConstScalar:
    dst: int
    value: int | float | bool


@dataclass(frozen=True)
class ConstBytes:
    """Write a static immortal byte span `(data, len, null)` into `dst`."""

    dst: int
    content: bytes


@dataclass(frozen=True)
class ConstArc:
    """Write a static immortal `Arc(T)` pointer (`rc = -1` in rodata) into `dst`."""

    dst: int
    content: bytes
    box_id: int


@dataclass(frozen=True)
class InitBytes:
    """Initialize a non-RC aggregate slot `dst` from constant bytes."""

    dst: int
    content: bytes


@dataclass(frozen=True)
class Move:
    """Transfer value from `src` to `dst` without changing refcounts."""

    dst: int
    src: int


@dataclass(frozen=True)
class Retain:
    """Take one more reference to everything that owned `local` refers to."""

    local: int


@dataclass(frozen=True)
class Drop:
    """Consume and release an owned RC local."""

    local: int


@dataclass(frozen=True)
class Unary:
    dst: int
    op: vocab.UnaryOperator
    operand: int


@dataclass(frozen=True)
class Binary:
    dst: int
    op: vocab.BinaryOperator
    left: int
    right: int


@dataclass(frozen=True)
class Convert:
    dst: int
    operand: int


@dataclass(frozen=True)
class LoadTag:
    """Read the `i32` enum discriminant tag at offset 0 of borrowed `src`."""

    dst: int
    src: int


@dataclass(frozen=True)
class Project:
    """Copy a field at byte `offset` of borrowed `src` into `dst` (retaining RC)."""

    dst: int | None
    src: int
    offset: int


@dataclass(frozen=True)
class IndexLoad:
    """Bounds-check `index` against borrowed `src` and copy element into `dst`."""

    dst: int | None
    src: int | None
    index: int
    stride: int
    array_len: int | None = None


@dataclass(frozen=True)
class Assemble:
    """Construct a struct, enum case, or fixed array in `dst`, consuming all fields."""

    dst: int
    tag: int | None
    fields: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class AllocArc:
    """Allocate (or reuse via `reuse`) an stb-style `Arc(T)` box (`rc = 1`), consuming `src`."""

    dst: int
    src: int | None
    box_id: int
    reuse: int | None = None
    stack: bool = False


@dataclass(frozen=True)
class BorrowArc:
    """Point view `dst` at the payload of borrowed `Arc(T)` `src`."""

    dst: int
    src: int


@dataclass(frozen=True)
class DropReuse:
    """Release owned `Arc(T)` `local`: `token` is its box if nothing else held it, else null."""

    token: int
    local: int
    box_id: int


@dataclass(frozen=True)
class ArrayToSpan:
    """Move fixed array `src` into a fresh `ArrayBuf(T)` span in `dst`."""

    dst: int
    src: int | None
    length: int
    span_id: int
    stack: bool = False


@dataclass(frozen=True)
class SpanAlloc:
    """Allocate a `Span(T)` of `count` copies of borrowed `fill` in `dst`."""

    dst: int
    count: int
    fill: int | None
    span_id: int
    stack_len: int | None = None


@dataclass(frozen=True)
class SpanLen:
    """Load `usize` length of borrowed `Span(T)` `src` into `dst`."""

    dst: int
    src: int


@dataclass(frozen=True)
class SpanRaw:
    """Load opaque `Ptr(T)` data pointer of borrowed `Span(T)` `src` into `dst`."""

    dst: int
    src: int


@dataclass(frozen=True)
class SpanSubspan:
    """Bounds-checked O(1) view of owned `Span(T)` `src` into `dst`."""

    dst: int
    src: int
    start: int
    length: int
    span_id: int


@dataclass(frozen=True)
class SpanSet:
    """Perceus COW update of owned `Span(T)` `src` at `index` with owned `value`."""

    dst: int
    src: int
    index: int
    value: int | None
    span_id: int


@dataclass(frozen=True)
class Call:
    dst: int | None
    callee: str
    args: tuple[int, ...]
    live_rc: tuple[int, ...] = ()
    returns_never: bool = False


@dataclass(frozen=True)
class TailCall:
    """Guaranteed O(1)-stack tail call (`tail call tailcc`) consuming `args`."""

    callee: str
    args: tuple[int, ...]


@dataclass(frozen=True)
class WriteArcHole:
    """TRMC: allocate/reuse `Arc(T)` with a `NULL` hole at `hole_offset`, store it into `*out_ptr`, and yield `&box[hole_offset]` in `next_out`."""

    next_out: int
    out_ptr: int
    box_id: int
    tag: int | None
    fields: tuple[tuple[int, int], ...]
    hole_offset: int
    reuse: int | None = None


@dataclass(frozen=True)
class StoreArc:
    """TRMC base case: move owning `src: Arc(T)` into `*out_ptr`."""

    out_ptr: int
    src: int


@dataclass(frozen=True)
class CallInto:
    """TRMC wrapper call: initialize `dst: Arc(T)` to `NULL`, call `callee(&dst, *args)` with unwind cleanup on `dst`."""

    dst: int
    callee: str
    args: tuple[int, ...]
    live_rc: tuple[int, ...] = ()


@dataclass(frozen=True)
class Await:
    """Suspend current fiber, passing `Cont(T)` to `callee(*args, cont)` on trampoline."""

    dst: int | None
    callee: str
    args: tuple[int, ...]
    live_rc: tuple[int, ...] = ()
    returns_never: bool = False


@dataclass(frozen=True)
class TaskStart:
    """Create a `Task` running `entry_fn(body)` on a `stack_size`-byte fiber stack."""

    dst: int
    body: int | None
    stack_size: int
    entry_fn: str


@dataclass(frozen=True)
class TaskRun:
    """Consume and execute `task` on the fiber trampoline."""

    task: int
    live_rc: tuple[int, ...] = ()


@dataclass(frozen=True)
class ContResume:
    """Consume `cont` and `value`, resuming the suspended fiber (traps on 2nd call)."""

    cont: int
    value: int | None
    live_rc: tuple[int, ...] = ()


@dataclass(frozen=True)
class ContBind:
    """Consume `cont` and `value`, producing a `Task` that resumes the fiber."""

    dst: int
    cont: int
    value: int | None


@dataclass(frozen=True)
class If:
    cond: int
    then: tuple[Stmt, ...]
    otherwise: tuple[Stmt, ...]


@dataclass(frozen=True)
class Return:
    value: int | None


@dataclass(frozen=True)
class Unreachable:
    pass


type Stmt = (
    ConstScalar
    | ConstBytes
    | ConstArc
    | InitBytes
    | Move
    | Retain
    | Drop
    | Unary
    | Binary
    | Convert
    | LoadTag
    | Project
    | IndexLoad
    | Assemble
    | AllocArc
    | BorrowArc
    | DropReuse
    | ArrayToSpan
    | SpanAlloc
    | SpanLen
    | SpanRaw
    | SpanSubspan
    | SpanSet
    | Call
    | TailCall
    | WriteArcHole
    | StoreArc
    | CallInto
    | Await
    | TaskStart
    | TaskRun
    | ContResume
    | ContBind
    | If
    | Return
    | Unreachable
)
