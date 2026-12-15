"""Raw ANF MIR lowering (`tir.Program -> mir.Program`).

Resolves natural C layouts, `BoxDesc` / `SpanBufDesc` metadata, `RcPlan` drop
trees, extern ABI, and zero-size erasure so downstream passes (`perceus.py`,
`llvm.py`) never import `tir`.
"""

import struct
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Literal

from . import tir, vocab
from .excepts import InternalError, UserError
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
    "ExternOptionRef",
    "ExternRef",
    "Function",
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
    "RcCont",
    "RcFields",
    "RcHostRef",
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
    "lower",
]


#
# Public API
#


def lower(program: tir.Program) -> Program:
    """Lower each copy into raw value-level ANF MIR (no RC ops)."""
    return Lowerer(program).lower()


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


@dataclass(frozen=True)
class RcHostRef:
    """An 8-byte stb-style `VoluteHostRef` pointer (`rc` at `ptr - 8`)."""

    offset: int
    nullable: bool = False


@dataclass(frozen=True)
class RcCont:
    """An 8-byte stb-style one-shot `Cont(T)` pointer (`rc` at `ptr - 8`)."""

    offset: int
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


type RcPlan = (
    RcArc | RcSpan | RcHostRef | RcCont | RcReuse | RcFields | RcArray | RcCases
)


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

    id: int
    name: str
    payload: Layout
    header: int


@dataclass(frozen=True)
class SpanBufDesc:
    """Heap layout of an stb-style `ArrayBuf(T)` (`backing_len` at `-16`, `rc` at `-8`)."""

    id: int
    name: str
    element: Layout
    header: int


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
    pass


@dataclass(frozen=True)
class ExternOptionRef:
    pass


type ExternAbi = ExternDirect | ExternRef | ExternOptionRef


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
# MIR statements (value-level ANF; `perceus.py` inserts `Retain` and `Drop`,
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


@dataclass(frozen=True)
class SpanAlloc:
    """Allocate a `Span(T)` of `count` copies of borrowed `fill` in `dst`."""

    dst: int
    count: int
    fill: int | None
    span_id: int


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


#
# Layout lowering (`tir.Program -> mir.Program`)
#


@dataclass
class Lowerer:
    program: tir.Program
    layouts: dict[tir.Type, Layout] = field(default_factory=dict)
    visiting: set[tir.Type] = field(default_factory=set)
    externs: list[ExternFunc] = field(default_factory=list)
    started: set[str] = field(default_factory=set)
    box_ids: dict[tir.Type, int] = field(default_factory=dict)
    pending_boxes: list[tir.Type] = field(default_factory=list)
    box_descs: dict[int, BoxDesc] = field(default_factory=dict)
    span_ids: dict[tir.Type, int] = field(default_factory=dict)
    pending_spans: list[tir.Type] = field(default_factory=list)
    span_descs: dict[int, SpanBufDesc] = field(default_factory=dict)

    def lower(self) -> Program:
        for extern in self.program.externs:
            try:
                self._declare_extern(extern)
            except ArrayTooLong as error:
                raise UserError(
                    extern.loc,
                    "array-too-long",
                    f"array {tir.describe(error.type)} exceeds 64-bit size limit",
                ) from error
        functions: list[Function] = []
        for function in self.program.functions:
            try:
                functions.append(self._lower_function(function))
                self._describe_heap()
            except ArrayTooLong as error:
                raise UserError(
                    function.loc,
                    "array-too-long",
                    f"array {tir.describe(error.type)} exceeds 64-bit size limit",
                ) from error
        suspending = suspending_functions(functions)
        boxes = tuple(self.box_descs[i] for i in range(len(self.box_descs)))
        span_bufs = tuple(self.span_descs[i] for i in range(len(self.span_descs)))
        return Program(
            functions=tuple(
                replace(fn, never_suspends=fn.name not in suspending)
                for fn in functions
            ),
            externs=tuple(self.externs),
            boxes=boxes,
            span_bufs=span_bufs,
            config=self.program.config,
        )

    def _describe_heap(self) -> None:
        while self.pending_boxes or self.pending_spans:
            while self.pending_boxes:
                target = self.pending_boxes.pop()
                payload = self.layout_of(target)
                bid = self.box_ids[target]
                self.box_descs[bid] = BoxDesc(
                    id=bid,
                    name=tir.describe(target),
                    payload=payload,
                    header=max(PTR_SIZE, payload.align),
                )
            while self.pending_spans:
                elem_ty = self.pending_spans.pop()
                elem = self.layout_of(elem_ty)
                sid = self.span_ids[elem_ty]
                self.span_descs[sid] = SpanBufDesc(
                    id=sid,
                    name=tir.describe(elem_ty),
                    element=elem,
                    header=max(PTR_SIZE * 2, elem.align),
                )

    def text_join(self, loc: Loc) -> str:
        """The runtime's join of `count` texts at a pointer, declared on first use."""
        name = "$text_join"
        if name not in self.started:
            self.started.add(name)
            self.externs.append(
                ExternFunc(
                    name=name,
                    link_name="volute_text_join",
                    loc=loc,
                    params=(ExternDirect("ptr"), ExternDirect("i64", prim="usize")),
                    result=None,
                    returns_aggregate=True,
                )
            )
        return name

    def box_id_of(self, target: tir.Type) -> int:
        if target not in self.box_ids:
            self.box_ids[target] = len(self.box_ids)
            self.pending_boxes.append(target)
        return self.box_ids[target]

    def span_id_of(self, element: tir.Type) -> int:
        if element not in self.span_ids:
            self.span_ids[element] = len(self.span_ids)
            self.pending_spans.append(element)
        return self.span_ids[element]

    def layout_of(self, type_: tir.Type) -> Layout:
        if type_ in self.layouts:
            return self.layouts[type_]
        match type_:
            case tir.PrimitiveType(name="unit" | "never"):
                lay = Layout(0, 1, None)
            case tir.PrimitiveType(name=name):
                vt, size = PRIM_LAYOUT[name]
                lay = Layout(size, size, vt, prim=name)
            case tir.BuiltinType(name=name, target=target):
                lay = self._builtin_layout(name, target)
            case tir.ArrayType(element=element, length=count):
                elem = self.layout_of(element) if count > 0 else None
                total = count * (elem.size if elem is not None else 0)
                if max(count, total) >= 1 << 63:
                    raise ArrayTooLong(type_)
                if total == 0:
                    lay = Layout(0, 1, None)
                else:
                    assert elem is not None
                    rc = (
                        RcArray(count, elem.size, elem.rc)
                        if elem.rc is not None
                        else None
                    )
                    lay = Layout(total, elem.align, None, rc=rc)
            case tir.DataType(decl=tir.DataDecl(kind="extern")):
                lay = Layout(PTR_SIZE, PTR_SIZE, "ptr", rc=RcHostRef(0))
            case tir.DataType(decl=decl):
                if type_ in self.visiting:
                    raise UserError(
                        decl.loc,
                        "infinite-size",
                        f"{tir.describe(type_)} has infinite size;"
                        f" break the cycle with Arc({tir.describe(type_)})",
                    )
                self.visiting.add(type_)
                try:
                    lay = self._data_layout(type_)
                finally:
                    self.visiting.discard(type_)
        self.layouts[type_] = lay
        return lay

    def _builtin_layout(self, name: tir.BuiltinName, target: tir.Type) -> Layout:
        match name:
            case "Span":
                sid = self.span_id_of(target)
                return Layout(PTR_SIZE * 3, PTR_SIZE, None, rc=RcSpan(0, sid))
            case "Arc":
                bid = self.box_id_of(target)
                return Layout(PTR_SIZE, PTR_SIZE, "ptr", rc=RcArc(0, bid))
            case "Ptr":
                return Layout(PTR_SIZE, PTR_SIZE, "ptr")
            case "Cont":
                return Layout(PTR_SIZE, PTR_SIZE, "ptr", rc=RcCont(0))

    def _pack_fields(
        self, field_types: Iterable[tir.Type], *, start: int = 0
    ) -> tuple[tuple[int, ...], int, int, RcPlan | None]:
        offset, max_align = start, 1
        offsets: list[int] = []
        rc_items: list[tuple[int, RcPlan]] = []
        for ty in field_types:
            fl = self.layout_of(ty)
            offset = align_up(offset, fl.align)
            offsets.append(offset)
            if fl.rc is not None:
                append_rc_field(rc_items, offset, fl.rc)
            offset += fl.size
            max_align = max(max_align, fl.align)
        return tuple(offsets), offset, max_align, collapse_rc_fields(rc_items)

    def _data_layout(self, type_: tir.DataType) -> Layout:
        cases = tir.cases_of(type_)
        # Nullable-pointer optimization: 2-case enum with 1 empty case + 1 single
        # non-null RC pointer payload fits in 1 scalar `ptr`.
        if len(cases) == 2:
            case_non_zero: list[list[Layout]] = [
                [
                    fl
                    for f in case.fields
                    if not (fl := self.layout_of(f.type)).zero_size
                ]
                for case in cases
            ]
            for null_tag in (0, 1):
                some_tag = 1 - null_tag
                if not case_non_zero[null_tag] and len(case_non_zero[some_tag]) == 1:
                    inner_lay = case_non_zero[some_tag][0]
                    if (
                        inner_lay.scalar == "ptr"
                        and isinstance(inner_lay.rc, RcArc | RcHostRef | RcCont)
                        and not inner_lay.rc.nullable
                    ):
                        return Layout(
                            size=PTR_SIZE,
                            align=PTR_SIZE,
                            scalar="ptr",
                            rc=replace(inner_lay.rc, offset=0, nullable=True),
                            case_offsets=tuple(
                                tuple(0 for _ in case.fields) for case in cases
                            ),
                            tag_size=0,
                            nullable_null_tag=null_tag,
                        )

        tag_size = 4 if len(cases) > 1 else 0
        max_align, max_end = (4 if tag_size else 1), tag_size
        case_offsets: list[tuple[int, ...]] = []
        rc_cases: list[tuple[int, RcPlan]] = []
        for case in cases:
            offsets, end, align, rc = self._pack_fields(
                (f.type for f in case.fields), start=tag_size
            )
            case_offsets.append(offsets)
            max_align = max(max_align, align)
            max_end = max(max_end, end)
            if rc is not None:
                rc_cases.append((case.tag, rc))
        size = align_up(max_end, max_align) if max_end > 0 else 0
        align = max_align if size else 1
        if not rc_cases:
            plan: RcPlan | None = None
        elif tag_size == 0:
            plan = rc_cases[0][1]
        else:
            plan = RcCases(tuple(rc_cases))
        return Layout(
            size=size,
            align=align,
            scalar=None,
            rc=plan,
            case_offsets=tuple(case_offsets),
            tag_size=tag_size,
        )

    def _extern_abi(self, ty: tir.Type, loc: Loc) -> ExternAbi | None:
        lay = self.layout_of(ty)
        if lay.zero_size:
            return None
        # A struct whose one counted field is a handle has that field's plan,
        # and is still a struct: only a pointer is a handle.
        if lay.scalar == "ptr" and isinstance(lay.rc, RcHostRef):
            return ExternOptionRef() if lay.rc.nullable else ExternRef()
        if self._has_forbidden_extern_rc(ty, lay.rc):
            raise UserError(
                loc,
                "extern-signature",
                f"extern cannot pass or return {tir.describe(ty)} across the C ABI",
            )
        return ExternDirect(lay.scalar or "ptr", prim=lay.prim)

    def _has_forbidden_extern_rc(self, ty: tir.Type, plan: RcPlan | None) -> bool:
        if isinstance(ty, tir.BuiltinType) and ty.name == "Span":
            return self._has_forbidden_extern_rc(
                ty.target, self.layout_of(ty.target).rc
            )
        match plan:
            # A handle in a struct, an enum or a span goes to C as the address
            # of its `VoluteHostRef`, and comes back as one that
            # `volute_host_ref` made.
            case None | RcSpan() | RcHostRef():
                return False
            case RcArc() | RcCont() | RcReuse():
                return True
            case RcFields(fields=fields):
                return any(
                    self._has_forbidden_extern_rc(tir.UNIT, child)
                    for _, child in fields
                )
            case RcArray(element=elem):
                return self._has_forbidden_extern_rc(tir.UNIT, elem)
            case RcCases(cases=cases):
                return any(
                    self._has_forbidden_extern_rc(tir.UNIT, child) for _, child in cases
                )

    def _declare_extern(self, extern: tir.Extern) -> None:
        res_lay = self.layout_of(extern.result)
        result = self._extern_abi(extern.result, extern.loc)
        if isinstance(result, ExternDirect) and res_lay.is_aggregate:
            result = None
        self.externs.append(
            ExternFunc(
                name=extern.name,
                link_name=extern.link_name,
                loc=extern.loc,
                params=tuple(
                    abi
                    for p_ty in extern.params
                    if (abi := self._extern_abi(p_ty, extern.loc)) is not None
                ),
                result=result,
                returns_aggregate=res_lay.is_aggregate,
                returns_never=extern.result == tir.NEVER,
            )
        )

    def _lower_function(self, function: tir.Function) -> Function:
        assert function.body is not None
        return FnLowerer(lowerer=self, loc=function.loc).lower_function(
            function.name,
            function.params,
            function.result,
            function.body,
            function.export,
        )


#
# Function-body lowering (`tir.Expr -> raw ANF mir.Function`)
#


class Diverged(Exception):
    """Unconditional control transfer inside `FnLowerer`."""


@dataclass
class ArrayTooLong(Exception):
    """An array type whose size does not fit; `Lowerer.lower` says where."""

    type: tir.Type


@dataclass
class FnLowerer:
    lowerer: Lowerer
    loc: Loc
    locals: list[LocalDecl] = field(default_factory=list)
    tir_locals: dict[int, int | None] = field(default_factory=dict)
    stmts: list[Stmt] = field(default_factory=list)

    def layout_of(self, type_: tir.Type) -> Layout:
        return self.lowerer.layout_of(type_)

    def new_local(self, name: str, layout: Layout, storage: Storage) -> int:
        lid = len(self.locals)
        self.locals.append(LocalDecl(lid, name, storage, layout))
        return lid

    def new_value_local(self, name: str, ty: tir.Type) -> int:
        lay = self.layout_of(ty)
        assert not lay.zero_size
        return self.new_local(name, lay, lay.storage)

    def emit(self, stmt: Stmt) -> None:
        self.stmts.append(stmt)

    def capture_block(self, fn: Callable[[], None]) -> tuple[tuple[Stmt, ...], bool]:
        saved_stmts = self.stmts
        self.stmts = []
        try:
            fn()
            return tuple(self.stmts), False
        except Diverged:
            return tuple(self.stmts), True
        finally:
            self.stmts = saved_stmts

    def lower_function(
        self,
        name: str,
        params: tuple[tir.Local, ...],
        res_ty: tir.Type,
        body: tir.Expr,
        export: str | None,
    ) -> Function:
        res_lay = self.layout_of(res_ty)
        ret_slot = (
            self.new_local("$ret", res_lay, "slot") if res_lay.is_aggregate else None
        )
        param_locals: list[int] = []
        for param in params:
            p_lay = self.layout_of(param.type)
            if p_lay.zero_size:
                self.tir_locals[param.id] = None
                continue
            raw = self.new_local(f"$p{param.id}", p_lay, p_lay.storage)
            param_locals.append(raw)
            self.tir_locals[param.id] = raw

        try:
            if res_lay.zero_size:
                self._lower_discarded(body)
                self.emit(Return(None))
            elif res_lay.scalar is not None:
                res_loc = self.new_local("$res", res_lay, "scalar")
                self._lower_into(body, res_loc)
                self.emit(Return(res_loc))
            else:
                assert ret_slot is not None
                self._lower_into(body, ret_slot)
                self.emit(Return(None))
        except Diverged:
            pass

        return Function(
            name=name,
            locals=tuple(self.locals),
            param_locals=tuple(param_locals),
            ret_slot=ret_slot,
            result_scalar=res_lay.scalar,
            body=tuple(self.stmts),
            export=export,
            returns_never=res_ty == tir.NEVER,
            result_rc=res_lay.rc,
        )

    def _lower_discarded(self, node: tir.Expr) -> None:
        if isinstance(node, tir.Local):
            if node.type == tir.NEVER:
                self.emit(Unreachable())
                raise Diverged
            src = self.tir_locals[node.id]
            if src is not None and self.locals[src].layout.has_rc:
                src_decl = self.locals[src]
                if src_decl.storage != "view":
                    tmp = self.new_local("$drop", src_decl.layout, src_decl.storage)
                    self.emit(Move(tmp, src))
            return
        self._lower_val(node, "$drop")

    def _lower_ref(self, node: tir.Expr, name: str) -> int | None:
        """A local to read `node` through. Where `node` is the aggregate payload
        of an `Arc(T)`, that is a view of it in its box, so that reading a field
        copies and counts that field alone."""
        if isinstance(node, tir.Local):
            if node.type == tir.NEVER:
                self.emit(Unreachable())
                raise Diverged
            return self.tir_locals[node.id]
        arc = arc_get_source(node)
        if arc is None or not self.layout_of(node.type).is_aggregate:
            return self._lower_val(node, name)
        return self._borrow_arc(self._lower_scalar(arc), node.type, name)

    def _borrow_arc(self, arc: int, payload: tir.Type, name: str) -> int:
        view = self.new_local(name, self.layout_of(payload), "view")
        self.emit(BorrowArc(view, arc))
        return view

    def _lower_val(self, node: tir.Expr, name: str = "$v") -> int | None:
        if isinstance(node, tir.Local):
            if node.type == tir.NEVER:
                self.emit(Unreachable())
                raise Diverged
            src = self.tir_locals[node.id]
            if src is None or self.locals[src].storage != "view":
                return src
        lay = self.layout_of(node.type)
        if lay.zero_size:
            self._lower_into(node, None)
            return None
        tmp = self.new_value_local(name, node.type)
        self._lower_into(node, tmp)
        return tmp

    def _lower_scalar(self, node: tir.Expr) -> int:
        lid = self._lower_val(node, "$s")
        assert lid is not None
        return lid

    def _lower_into(self, node: tir.Expr, dst: int | None) -> None:
        match node:
            case tir.Const(value=None):
                return
            case tir.Const(value=bytes() as content):
                assert dst is not None
                self.emit(ConstBytes(dst, content))
            case tir.Const(value=value):
                assert (
                    dst is not None
                    and value is not None
                    and not isinstance(value, bytes)
                )
                self.emit(ConstScalar(dst, value))
            case tir.Local(id=local_id):
                if node.type == tir.NEVER:
                    self.emit(Unreachable())
                    raise Diverged
                src = self.tir_locals[local_id]
                if src is not None and dst is not None:
                    if self.locals[src].storage == "view":
                        self.emit(Project(dst, src, 0))
                    else:
                        self.emit(Move(dst, src))
            case tir.Var(local=local, init=init, rest=rest):
                if (
                    isinstance(init, tir.Local)
                    and (src := self.tir_locals[init.id]) is not None
                    and self.locals[src].storage != "view"
                ):
                    src_decl = self.locals[src]
                    lid = self.new_local(local.name, src_decl.layout, src_decl.storage)
                    self.emit(Move(lid, src))
                    self.tir_locals[local.id] = lid
                else:
                    self.tir_locals[local.id] = self._lower_ref(init, local.name)
                self._lower_into(rest, dst)
            case tir.Seq(first=first, rest=rest):
                self._lower_discarded(first)
                self._lower_into(rest, dst)
            case tir.If(condition=cond, then=then, otherwise=otherwise):
                self._lower_if(cond, then, otherwise, dst)
            case tir.Field():
                self._lower_field(node, dst)
            case tir.Tag(subject=subject):
                assert dst is not None
                self._lower_tag(subject, dst)
            case tir.Convert(value=value):
                assert dst is not None
                val = self._lower_scalar(value)
                self.emit(Convert(dst, val))
            case tir.Unary(operator=op, operand=operand):
                assert dst is not None
                val = self._lower_scalar(operand)
                self.emit(Unary(dst, op, val))
            case tir.Binary(operator=op, left=left, right=right):
                assert dst is not None
                lhs = self._lower_scalar(left)
                rhs = self._lower_scalar(right)
                self.emit(Binary(dst, op, lhs, rhs))
            case tir.Array():
                self._lower_array(node, dst)
            case tir.Build():
                self._lower_build(node, dst)
            case tir.Intrinsic():
                self._lower_intrinsic(node, dst)
            case tir.Call(callee=callee, arguments=arguments):
                arg_ids = self._lower_arg_list(arguments)
                is_never = node.type == tir.NEVER
                self.emit(Call(None if is_never else dst, callee, arg_ids))
                if is_never:
                    raise Diverged
            case tir.Await(callee=callee, arguments=arguments):
                arg_ids = self._lower_arg_list(arguments)
                is_never = node.type == tir.NEVER
                self.emit(
                    Await(
                        None if is_never else dst,
                        callee,
                        arg_ids,
                        returns_never=is_never,
                    )
                )
                if is_never:
                    raise Diverged

    def _lower_if(
        self, cond: tir.Expr, then: tir.Expr, otherwise: tir.Expr, dst: int | None
    ) -> None:
        cond_loc = self._lower_scalar(cond)
        then_stmts, then_div = self.capture_block(lambda: self._lower_into(then, dst))
        else_stmts, else_div = self.capture_block(
            lambda: self._lower_into(otherwise, dst)
        )
        self.emit(If(cond_loc, then_stmts, else_stmts))
        if then_div and else_div:
            raise Diverged

    def _lower_field(self, node: tir.Field, dst: int | None) -> None:
        # Collapse nested inline field projections into a single byte offset.
        offset = 0
        cur: tir.Expr = node
        while isinstance(cur, tir.Field):
            recv_lay = self.layout_of(cur.receiver.type)
            offset += recv_lay.case_offsets[cur.tag][cur.index]
            cur = cur.receiver
        src = self._lower_ref(cur, "$recv")
        if node.type == tir.NEVER:
            self.emit(Unreachable())
            raise Diverged
        if src is None or dst is None:
            return
        self.emit(Project(dst, src, offset))

    def _lower_index(
        self, receiver: tir.Expr, index: tir.Expr, dst: int | None
    ) -> None:
        recv_ty = receiver.type
        src = self._lower_ref(receiver, "$seq")
        idx = self._lower_scalar(index)
        if isinstance(recv_ty, tir.BuiltinType):
            assert src is not None
            stride = self.layout_of(recv_ty.target).size
            self.emit(IndexLoad(dst, src, idx, stride))
            if recv_ty.target == tir.NEVER:
                self.emit(Unreachable())
                raise Diverged
            return
        assert isinstance(recv_ty, tir.ArrayType)
        if recv_ty.length == 0:
            self.emit(Unreachable())
            raise Diverged
        elem_lay = self.layout_of(recv_ty.element)
        if src is None:
            # Zero-size array (e.g. `Arr(unit, 2)`): still bounds-check!
            self.emit(IndexLoad(None, None, idx, 0, recv_ty.length))
            if recv_ty.element == tir.NEVER:
                self.emit(Unreachable())
                raise Diverged
            return
        self.emit(IndexLoad(dst, src, idx, elem_lay.size, recv_ty.length))

    def _lower_tag(self, subject: tir.Expr, dst: int) -> None:
        lay = self.layout_of(subject.type)
        if not lay.has_tag:
            self._lower_discarded(subject)
            self.emit(ConstScalar(dst, 0))
            return
        src = self._lower_ref(subject, "$subj")
        assert src is not None
        self.emit(LoadTag(dst, src))

    def _lower_items(
        self,
        dst: int,
        tag: int | None,
        items: Iterable[tuple[tir.Expr, tir.Type, int]],
    ) -> None:
        evaluated: list[tuple[int, int]] = []
        for expr, item_ty, offset in items:
            if self.layout_of(item_ty).zero_size:
                self._lower_discarded(expr)
                continue
            val = self.new_value_local("$item", item_ty)
            self._lower_into(expr, val)
            evaluated.append((offset, val))
        self.emit(Assemble(dst, tag, tuple(evaluated)))

    def _lower_aggregate(
        self,
        node: tir.Build | tir.Array,
        dst: int | None,
        tag: int | None,
        items: Iterable[tuple[tir.Expr, tir.Type, int]],
    ) -> None:
        lay = self.layout_of(node.type)
        if lay.zero_size:
            for expr, _, _ in items:
                self._lower_discarded(expr)
            return
        assert dst is not None
        raw = self._const_bytes(node)
        if raw is not None:
            self.emit(InitBytes(dst, raw))
            return
        self._lower_items(dst, tag, items)

    def _lower_build(self, node: tir.Build, dst: int | None) -> None:
        lay = self.layout_of(node.type)
        declared = tir.case_fields_of(node.type, node.tag)
        offsets = lay.case_offsets[node.tag]
        self._lower_aggregate(
            node,
            dst,
            node.tag if lay.has_tag else None,
            ((expr, declared[idx].type, offsets[idx]) for idx, expr in node.fields),
        )

    def _lower_array(self, node: tir.Array, dst: int | None) -> None:
        element = node.type.element
        stride = self.layout_of(element).size
        self._lower_aggregate(
            node,
            dst,
            None,
            ((e, element, i * stride) for i, e in enumerate(node.elements)),
        )

    def _const_bytes(
        self, expr: tir.Expr, *, allow_enum_rc: bool = False
    ) -> bytes | None:
        lay = self.layout_of(expr.type)
        if lay.has_rc and not allow_enum_rc:
            return None
        match expr:
            case tir.Const(value=None):
                return b""
            case tir.Const(value=value, type=tir.PrimitiveType(name=name)) if (
                not isinstance(value, bytes)
            ):
                return struct.pack(PRIM_PACK[name], value)
            case tir.Array(elements=elements):
                buf = bytearray()
                for element in elements:
                    raw = self._const_bytes(element)
                    if raw is None:
                        return None
                    buf.extend(raw)
                return bytes(buf)
            case tir.Build(tag=tag, fields=fields):
                if lay.nullable_null_tag is not None:
                    if tag == lay.nullable_null_tag and not fields:
                        return b"\x00" * PTR_SIZE
                    return None
                buf = bytearray(lay.size)
                if lay.tag_size:
                    struct.pack_into("<I", buf, 0, tag)
                offsets = lay.case_offsets[tag]
                for idx, field_expr in fields:
                    raw = self._const_bytes(field_expr)
                    if raw is None:
                        return None
                    off = offsets[idx]
                    buf[off : off + len(raw)] = raw
                return bytes(buf)
            case _:
                return None

    def _lower_arg_list(self, arguments: tuple[tir.Expr, ...]) -> tuple[int, ...]:
        arg_ids: list[int] = []
        for arg in arguments:
            if self.layout_of(arg.type).zero_size:
                self._lower_discarded(arg)
                continue
            val = self._lower_val(arg, "$arg")
            assert val is not None
            arg_ids.append(val)
        return tuple(arg_ids)

    def _lower_intrinsic(self, node: tir.Intrinsic, dst: int | None) -> None:
        all_args = node.arguments
        match node.name:
            case "trap":
                self.emit(Unreachable())
                raise Diverged
            case "arc_new":
                assert dst is not None and isinstance(node.type, tir.BuiltinType)
                bid = self.lowerer.box_id_of(node.type.target)
                const_data = self._const_bytes(all_args[0], allow_enum_rc=True)
                if const_data is not None:
                    self.emit(ConstArc(dst, const_data, bid))
                    return
                src = self._lower_val(all_args[0], "$box")
                self.emit(AllocArc(dst, src, bid))
            case "arc_get":
                src = self._lower_scalar(all_args[0])
                if node.type == tir.NEVER:
                    self.emit(Unreachable())
                    raise Diverged
                if dst is not None:
                    view = self._borrow_arc(src, node.type, "$payload")
                    self.emit(Project(dst, view, 0))
            case "arc_ptr_eq":
                assert dst is not None
                lhs = self._lower_scalar(all_args[0])
                rhs = self._lower_scalar(all_args[1])
                self.emit(Binary(dst, "==", lhs, rhs))
            case "array_index" | "span_index":
                self._lower_index(all_args[0], all_args[1], dst)
            case "array_span":
                assert dst is not None
                src = self._lower_val(all_args[0], "$arr")
                arr_ty = all_args[0].type
                assert isinstance(arr_ty, tir.ArrayType)
                sid = self.lowerer.span_id_of(arr_ty.element)
                self.emit(ArrayToSpan(dst, src, arr_ty.length, sid))
            case "text_join":
                assert dst is not None
                parts = self._lower_val(all_args[0], "$parts")
                parts_ty = all_args[0].type
                assert isinstance(parts_ty, tir.ArrayType)
                if parts is None:
                    self.emit(ConstBytes(dst, b""))
                    return
                count = self.new_local("$count", self.layout_of(tir.USIZE), "scalar")
                self.emit(ConstScalar(count, parts_ty.length))
                callee = self.lowerer.text_join(self.loc)
                self.emit(Call(dst, callee, (parts, count)))
            case "text_join_span":
                assert dst is not None
                parts = self._lower_val(all_args[0], "$parts")
                assert parts is not None
                data = self.new_local(
                    "$parts_data", Layout(PTR_SIZE, PTR_SIZE, "ptr"), "scalar"
                )
                count = self.new_local(
                    "$parts_len", self.layout_of(tir.USIZE), "scalar"
                )
                self.emit(SpanRaw(data, parts))
                self.emit(SpanLen(count, parts))
                callee = self.lowerer.text_join(self.loc)
                self.emit(Call(dst, callee, (data, count)))
            case "span_empty":
                assert dst is not None
                self.emit(ConstBytes(dst, b""))
            case "span_alloc":
                assert dst is not None and isinstance(node.type, tir.BuiltinType)
                count = self._lower_scalar(all_args[0])
                fill = self._lower_val(all_args[1], "$fill")
                sid = self.lowerer.span_id_of(node.type.target)
                self.emit(SpanAlloc(dst, count, fill, sid))
            case "span_len":
                assert dst is not None
                src = self._lower_val(all_args[0], "$span")
                assert src is not None
                self.emit(SpanLen(dst, src))
            case "span_subspan":
                assert dst is not None and isinstance(node.type, tir.BuiltinType)
                src = self._lower_val(all_args[0], "$span")
                assert src is not None
                start = self._lower_scalar(all_args[1])
                length = self._lower_scalar(all_args[2])
                sid = self.lowerer.span_id_of(node.type.target)
                self.emit(SpanSubspan(dst, src, start, length, sid))
            case "span_set":
                assert dst is not None and isinstance(node.type, tir.BuiltinType)
                src = self._lower_val(all_args[0], "$span")
                assert src is not None
                idx = self._lower_scalar(all_args[1])
                val = self._lower_val(all_args[2], "$val")
                sid = self.lowerer.span_id_of(node.type.target)
                self.emit(SpanSet(dst, src, idx, val, sid))
            case "span_raw":
                assert dst is not None
                src = self._lower_val(all_args[0], "$span")
                assert src is not None
                self.emit(SpanRaw(dst, src))
            case "task_start":
                assert dst is not None
                body_lid = self._lower_val(all_args[0], "$body")
                stack_lid = self._lower_scalar(all_args[1])
                entry_fn = tir.closure_apply(all_args[0].type).name
                self.emit(TaskStart(dst, body_lid, stack_lid, entry_fn))
            case "task_run":
                task_lid = self._lower_scalar(all_args[0])
                self.emit(TaskRun(task_lid))
            case "cont_resume":
                cont_lid = self._lower_scalar(all_args[0])
                val_lid = self._lower_val(all_args[1], "$val")
                self.emit(ContResume(cont_lid, val_lid))
            case "cont_bind":
                assert dst is not None
                cont_lid = self._lower_scalar(all_args[0])
                val_lid = self._lower_val(all_args[1], "$val")
                self.emit(ContBind(dst, cont_lid, val_lid))
            case name:
                raise InternalError(f"unknown intrinsic {name!r}")


#
# Shared layout helpers and constants
#


def arc_get_source(node: tir.Expr) -> tir.Expr | None:
    """The `Arc(T)` that `node` reads with `arc_get`, if `node` is such a call."""
    match node:
        case tir.Intrinsic(name="arc_get", arguments=(arc,)):
            return arc
        case _:
            return None


def suspending_functions(functions: Iterable[Function]) -> frozenset[str]:
    """The functions that may suspend the task they run in: those that
    `await`, and those that call one that does."""
    callers: dict[str, set[str]] = {}
    suspending: set[str] = set()
    for fn in functions:
        for stmt in statements(fn.body):
            match stmt:
                case Await() | TaskRun() | ContResume():
                    suspending.add(fn.name)
                case Call(callee=callee):
                    callers.setdefault(callee, set()).add(fn.name)
                case _:
                    pass
    pending = list(suspending)
    while pending:
        for caller in callers.get(pending.pop(), ()):
            if caller not in suspending:
                suspending.add(caller)
                pending.append(caller)
    return frozenset(suspending)


def statements(body: Iterable[Stmt]) -> Iterable[Stmt]:
    for stmt in body:
        yield stmt
        if isinstance(stmt, If):
            yield from statements(stmt.then)
            yield from statements(stmt.otherwise)


PTR_SIZE = 8

PRIM_LAYOUT: Mapping[vocab.PrimitiveType, tuple[ValType, int]] = {
    "bool": ("i1", 1),
    "i8": ("i8", 1),
    "u8": ("i8", 1),
    "i16": ("i16", 2),
    "u16": ("i16", 2),
    "i32": ("i32", 4),
    "u32": ("i32", 4),
    "i64": ("i64", 8),
    "u64": ("i64", 8),
    "usize": ("i64", 8),
    "f32": ("f32", 4),
    "f64": ("f64", 8),
}

PRIM_PACK: Mapping[vocab.PrimitiveType, str] = {
    "bool": "<?",
    "i8": "<b",
    "u8": "<B",
    "i16": "<h",
    "u16": "<H",
    "i32": "<i",
    "u32": "<I",
    "i64": "<q",
    "u64": "<Q",
    "usize": "<Q",
    "f32": "<f",
    "f64": "<d",
}


def align_up(offset: int, align: int) -> int:
    return (offset + align - 1) & ~(align - 1) if align > 1 else offset


def append_rc_field(items: list[tuple[int, RcPlan]], offset: int, plan: RcPlan) -> None:
    match plan:
        case RcArc() | RcSpan() | RcHostRef() | RcCont():
            items.append((0, replace(plan, offset=offset + plan.offset)))
        case RcFields(fields=sub):
            for sub_off, child in sub:
                append_rc_field(items, offset + sub_off, child)
        case _:
            items.append((offset, plan))


def collapse_rc_fields(items: list[tuple[int, RcPlan]]) -> RcPlan | None:
    if not items:
        return None
    if len(items) == 1 and items[0][0] == 0:
        return items[0][1]
    return RcFields(tuple(items))
