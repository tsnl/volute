"""Lower Mono into verified, Perceus-managed ANF (`mono.Program -> anf.Program`).

Resolves natural C layouts, `BoxDesc` / `SpanBufDesc` metadata, `RcPlan` drop
trees, extern ABI, and zero-size erasure, then invokes Perceus ownership
insertion, TRMC `$into` specialization, and static ownership verification.
"""

import struct
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Never

from . import mono, vocab
from .anf import (
    PTR_SIZE,
    AllocArc,
    ArrayToSpan,
    Assemble,
    Await,
    Binary,
    BorrowArc,
    BoxDesc,
    Call,
    ConstArc,
    ConstBytes,
    ConstScalar,
    ContBind,
    ContResume,
    Convert,
    ExternAbi,
    ExternDirect,
    ExternFunc,
    ExternRef,
    Function,
    If,
    IndexLoad,
    InitBytes,
    Layout,
    LoadTag,
    LocalDecl,
    Move,
    Program,
    Project,
    RcArc,
    RcArray,
    RcCases,
    RcFields,
    RcHandle,
    RcPlan,
    RcReuse,
    RcSpan,
    Return,
    SpanAlloc,
    SpanBufDesc,
    SpanLen,
    SpanRaw,
    SpanSet,
    SpanSubspan,
    Stmt,
    Storage,
    TaskRun,
    TaskStart,
    Unary,
    Unreachable,
    ValType,
    align_up,
    pointer_layout,
    statements,
)
from .anf_perceus import apply_perceus
from .excepts import InternalError, UserError
from .source import Loc

__all__ = ["lower"]


#
# Public API
#


def lower(program: mono.Program) -> Program:
    """Lower each copy into verified, Perceus-managed ANF."""
    return apply_perceus(Lowerer(program).lower())


#
# Layout lowering (`mono.Program -> anf.Program`)
#


@dataclass
class Lowerer:
    program: mono.Program
    layouts: dict[mono.Type, Layout] = field(default_factory=dict)
    visiting: set[mono.Type] = field(default_factory=set)
    externs: list[ExternFunc] = field(default_factory=list)
    started: set[str] = field(default_factory=set)
    box_ids: dict[mono.Type, int] = field(default_factory=dict)
    pending_boxes: list[mono.Type] = field(default_factory=list)
    box_descs: dict[int, BoxDesc] = field(default_factory=dict)
    span_ids: dict[mono.Type, int] = field(default_factory=dict)
    pending_spans: list[mono.Type] = field(default_factory=list)
    span_descs: dict[int, SpanBufDesc] = field(default_factory=dict)

    def lower(self) -> Program:
        for extern in self.program.externs:
            try:
                self._declare_extern(extern)
            except ArrayTooLong as error:
                raise UserError(
                    extern.loc,
                    "array-too-long",
                    f"array {mono.describe(error.type)} exceeds 64-bit size limit",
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
                    f"array {mono.describe(error.type)} exceeds 64-bit size limit",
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
                    name=mono.describe(target),
                    payload=payload,
                    header=max(PTR_SIZE, payload.align),
                )
            while self.pending_spans:
                elem_ty = self.pending_spans.pop()
                elem = self.layout_of(elem_ty)
                sid = self.span_ids[elem_ty]
                self.span_descs[sid] = SpanBufDesc(
                    name=mono.describe(elem_ty),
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

    def box_id_of(self, target: mono.Type) -> int:
        if target not in self.box_ids:
            self.box_ids[target] = len(self.box_ids)
            self.pending_boxes.append(target)
        return self.box_ids[target]

    def span_id_of(self, element: mono.Type) -> int:
        if element not in self.span_ids:
            self.span_ids[element] = len(self.span_ids)
            self.pending_spans.append(element)
        return self.span_ids[element]

    def layout_of(self, type_: mono.Type) -> Layout:
        if type_ in self.layouts:
            return self.layouts[type_]
        match type_:
            case mono.PrimitiveType(name="unit" | "never"):
                lay = Layout(0, 1, None)
            case mono.PrimitiveType(name=name):
                vt, size, _ = PRIMITIVES[name]
                lay = Layout(size, size, vt, prim=name)
            case mono.BuiltinType(name=name, target=target):
                lay = self._builtin_layout(name, target)
            case mono.ArrayType(element=element, length=count):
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
            case mono.DataType(decl=mono.DataDecl(kind="extern")):
                lay = pointer_layout(RcHandle(0, "host_ref"))
            case mono.DataType(decl=decl):
                if type_ in self.visiting:
                    raise UserError(
                        decl.loc,
                        "infinite-size",
                        f"{mono.describe(type_)} has infinite size;"
                        f" break the cycle with Arc({mono.describe(type_)})",
                    )
                self.visiting.add(type_)
                try:
                    lay = self._data_layout(type_)
                finally:
                    self.visiting.discard(type_)
        self.layouts[type_] = lay
        return lay

    def _builtin_layout(self, name: mono.BuiltinName, target: mono.Type) -> Layout:
        match name:
            case "Span":
                sid = self.span_id_of(target)
                return Layout(PTR_SIZE * 3, PTR_SIZE, None, rc=RcSpan(0, sid))
            case "Arc":
                bid = self.box_id_of(target)
                return pointer_layout(RcArc(0, bid))
            case "Ptr":
                return pointer_layout()
            case "Cont":
                return pointer_layout(RcHandle(0, "cont"))

    def _pack_fields(
        self, field_types: Iterable[mono.Type], *, start: int = 0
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

    def _data_layout(self, type_: mono.DataType) -> Layout:
        cases = mono.cases_of(type_)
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
                        and isinstance(inner_lay.rc, RcArc | RcHandle)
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

    def _extern_abi(self, ty: mono.Type, loc: Loc) -> ExternAbi | None:
        lay = self.layout_of(ty)
        if lay.zero_size:
            return None
        # A struct whose one counted field is a handle has that field's plan,
        # and is still a struct: only a pointer is a handle.
        if (
            lay.scalar == "ptr"
            and isinstance(lay.rc, RcHandle)
            and lay.rc.kind == "host_ref"
        ):
            return ExternRef(lay.rc.nullable)
        if self._has_forbidden_extern_rc(ty, lay.rc):
            raise UserError(
                loc,
                "extern-signature",
                f"extern cannot pass or return {mono.describe(ty)} across the C ABI",
            )
        return ExternDirect(lay.scalar or "ptr", prim=lay.prim)

    def _has_forbidden_extern_rc(self, ty: mono.Type, plan: RcPlan | None) -> bool:
        if isinstance(ty, mono.BuiltinType) and ty.name == "Span":
            return self._has_forbidden_extern_rc(
                ty.target, self.layout_of(ty.target).rc
            )
        match plan:
            # A handle in a struct, an enum or a span goes to C as the address
            # of its `VoluteHostRef`, and comes back as one that
            # `volute_host_ref` made.
            case None | RcSpan():
                return False
            case RcHandle(kind=kind):
                return kind != "host_ref"
            case RcArc() | RcReuse():
                return True
            case RcFields(fields=fields):
                return any(
                    self._has_forbidden_extern_rc(mono.UNIT, child)
                    for _, child in fields
                )
            case RcArray(element=elem):
                return self._has_forbidden_extern_rc(mono.UNIT, elem)
            case RcCases(cases=cases):
                return any(
                    self._has_forbidden_extern_rc(mono.UNIT, child)
                    for _, child in cases
                )

    def _declare_extern(self, extern: mono.Extern) -> None:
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
                returns_never=extern.result == mono.NEVER,
            )
        )

    def _lower_function(self, function: mono.Function) -> Function:
        assert function.body is not None
        return FnLowerer(lowerer=self, loc=function.loc).lower_function(
            function.name,
            function.params,
            function.result,
            function.body,
            function.export,
        )


#
# Function-body lowering (`mono.Expr -> raw ANF anf.Function`)
#


class Diverged(Exception):
    """Unconditional control transfer inside `FnLowerer`."""


@dataclass
class ArrayTooLong(Exception):
    """An array type whose size does not fit; `Lowerer.lower` says where."""

    type: mono.Type


@dataclass
class FnLowerer:
    lowerer: Lowerer
    loc: Loc
    locals: list[LocalDecl] = field(default_factory=list)
    tir_locals: dict[int, int | None] = field(default_factory=dict)
    stmts: list[Stmt] = field(default_factory=list)

    def layout_of(self, type_: mono.Type) -> Layout:
        return self.lowerer.layout_of(type_)

    def new_local(self, name: str, layout: Layout, storage: Storage) -> int:
        lid = len(self.locals)
        self.locals.append(LocalDecl(lid, name, storage, layout))
        return lid

    def new_value_local(self, name: str, ty: mono.Type) -> int:
        lay = self.layout_of(ty)
        assert not lay.zero_size
        return self.new_local(name, lay, lay.storage)

    def emit(self, stmt: Stmt) -> None:
        self.stmts.append(stmt)

    def diverge(self) -> Never:
        """End the block: nothing after here is reached."""
        self.emit(Unreachable())
        raise Diverged

    def local_of(self, node: mono.Local) -> int | None:
        """The local that holds `node`, which none does where it has no size."""
        if node.type == mono.NEVER:
            self.diverge()
        return self.tir_locals[node.id]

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
        params: tuple[mono.Local, ...],
        res_ty: mono.Type,
        body: mono.Expr,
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
            returns_never=res_ty == mono.NEVER,
            result_rc=res_lay.rc,
        )

    def _lower_discarded(self, node: mono.Expr) -> None:
        if isinstance(node, mono.Local):
            src = self.local_of(node)
            if src is not None and self.locals[src].layout.has_rc:
                src_decl = self.locals[src]
                if src_decl.storage != "view":
                    tmp = self.new_local("$drop", src_decl.layout, src_decl.storage)
                    self.emit(Move(tmp, src))
            return
        self._lower_val(node, "$drop")

    def _lower_ref(self, node: mono.Expr, name: str) -> int | None:
        """A local to read `node` through. Where `node` is the aggregate payload
        of an `Arc(T)`, that is a view of it in its box, so that reading a field
        copies and counts that field alone."""
        if isinstance(node, mono.Local):
            return self.local_of(node)
        arc = arc_get_source(node)
        if arc is None or not self.layout_of(node.type).is_aggregate:
            return self._lower_val(node, name)
        return self._borrow_arc(self._lower_sized(arc), node.type, name)

    def _borrow_arc(self, arc: int, payload: mono.Type, name: str) -> int:
        view = self.new_local(name, self.layout_of(payload), "view")
        self.emit(BorrowArc(view, arc))
        return view

    def _lower_val(self, node: mono.Expr, name: str = "$v") -> int | None:
        if isinstance(node, mono.Local):
            src = self.local_of(node)
            if src is None or self.locals[src].storage != "view":
                return src
        lay = self.layout_of(node.type)
        if lay.zero_size:
            self._lower_into(node, None)
            return None
        tmp = self.new_value_local(name, node.type)
        self._lower_into(node, tmp)
        return tmp

    def _lower_sized(self, node: mono.Expr, name: str = "$s") -> int:
        """A local that holds the value of `node`, which has a size."""
        lid = self._lower_val(node, name)
        assert lid is not None
        return lid

    def _lower_into(self, node: mono.Expr, dst: int | None) -> None:
        match node:
            case mono.Const(value=None):
                return
            case mono.Const(value=bytes() as content):
                assert dst is not None
                self.emit(ConstBytes(dst, content))
            case mono.Const(value=value):
                assert (
                    dst is not None
                    and value is not None
                    and not isinstance(value, bytes)
                )
                self.emit(ConstScalar(dst, value))
            case mono.Local():
                src = self.local_of(node)
                if src is not None and dst is not None:
                    if self.locals[src].storage == "view":
                        self.emit(Project(dst, src, 0))
                    else:
                        self.emit(Move(dst, src))
            case mono.Var(local=local, init=init, rest=rest):
                if (
                    isinstance(init, mono.Local)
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
            case mono.Seq(first=first, rest=rest):
                self._lower_discarded(first)
                self._lower_into(rest, dst)
            case mono.If(condition=cond, then=then, otherwise=otherwise):
                self._lower_if(cond, then, otherwise, dst)
            case mono.Field():
                self._lower_field(node, dst)
            case mono.Tag(subject=subject):
                assert dst is not None
                self._lower_tag(subject, dst)
            case mono.Convert(value=value):
                assert dst is not None
                val = self._lower_sized(value)
                self.emit(Convert(dst, val))
            case mono.Unary(operator=op, operand=operand):
                assert dst is not None
                val = self._lower_sized(operand)
                self.emit(Unary(dst, op, val))
            case mono.Binary(operator=op, left=left, right=right):
                assert dst is not None
                lhs = self._lower_sized(left)
                rhs = self._lower_sized(right)
                self.emit(Binary(dst, op, lhs, rhs))
            case mono.Array():
                self._lower_array(node, dst)
            case mono.Build():
                self._lower_build(node, dst)
            case mono.Intrinsic():
                self._lower_intrinsic(node, dst)
            case (
                mono.Call(callee=callee, arguments=arguments)
                | mono.Await(callee=callee, arguments=arguments)
            ):
                made = Call if isinstance(node, mono.Call) else Await
                arg_ids = self._lower_arg_list(arguments)
                is_never = node.type == mono.NEVER
                self.emit(
                    made(
                        None if is_never else dst,
                        callee,
                        arg_ids,
                        returns_never=is_never,
                    )
                )
                if is_never:
                    raise Diverged

    def _lower_if(
        self, cond: mono.Expr, then: mono.Expr, otherwise: mono.Expr, dst: int | None
    ) -> None:
        cond_loc = self._lower_sized(cond)
        then_stmts, then_div = self.capture_block(lambda: self._lower_into(then, dst))
        else_stmts, else_div = self.capture_block(
            lambda: self._lower_into(otherwise, dst)
        )
        self.emit(If(cond_loc, then_stmts, else_stmts))
        if then_div and else_div:
            raise Diverged

    def _lower_field(self, node: mono.Field, dst: int | None) -> None:
        # Collapse nested inline field projections into a single byte offset.
        offset = 0
        cur: mono.Expr = node
        while isinstance(cur, mono.Field):
            recv_lay = self.layout_of(cur.receiver.type)
            offset += recv_lay.case_offsets[cur.tag][cur.index]
            cur = cur.receiver
        src = self._lower_ref(cur, "$recv")
        if node.type == mono.NEVER:
            self.diverge()
        if src is None or dst is None:
            return
        self.emit(Project(dst, src, offset))

    def _lower_index(
        self, receiver: mono.Expr, index: mono.Expr, dst: int | None
    ) -> None:
        recv_ty = receiver.type
        src = self._lower_ref(receiver, "$seq")
        idx = self._lower_sized(index)
        if isinstance(recv_ty, mono.BuiltinType):
            assert src is not None
            stride = self.layout_of(recv_ty.target).size
            self.emit(IndexLoad(dst, src, idx, stride))
            if recv_ty.target == mono.NEVER:
                self.diverge()
            return
        assert isinstance(recv_ty, mono.ArrayType)
        if recv_ty.length == 0:
            self.diverge()
        elem_lay = self.layout_of(recv_ty.element)
        if src is None:
            # Zero-size array (e.g. `Arr(unit, 2)`): still bounds-check!
            self.emit(IndexLoad(None, None, idx, 0, recv_ty.length))
            if recv_ty.element == mono.NEVER:
                self.diverge()
            return
        self.emit(IndexLoad(dst, src, idx, elem_lay.size, recv_ty.length))

    def _lower_bytes_of(self, value: mono.Expr, byte: mono.Type, dst: int) -> None:
        """A fresh span of the bytes that `value` is in memory: each part
        of it that holds no padding, copied to its place among zeros in a
        slot laid out as `value` is, so that each part is aligned as its
        type is."""
        layout = self.layout_of(value.type)
        parts = tuple(self._unpadded_parts(value.type, 0, value.type))
        src = self._lower_ref(value, "$plain")
        if src is None:
            self.emit(ConstBytes(dst, b""))
            return
        image = self.new_local("$bytes", layout, "slot")
        self.emit(InitBytes(image, bytes(layout.size)))
        placed = tuple((at, self._projected(src, at, part)) for at, part in parts)
        self.emit(Assemble(image, None, placed))
        self.emit(ArrayToSpan(dst, image, layout.size, self.lowerer.span_id_of(byte)))

    def _projected(self, src: int, at: int, part: mono.Type) -> int:
        """A local holding the part of type `part` that is `at` bytes into `src`."""
        lid = self.new_value_local("$part", part)
        self.emit(Project(lid, src, at))
        return lid

    def _unpadded_parts(
        self, type_: mono.Type, at: int, given: mono.Type
    ) -> Iterator[tuple[int, mono.Type]]:
        """The parts of a value that hold no padding, each by where it is:
        the whole value, where it holds none."""
        size = self.layout_of(type_).size
        if self._held_bytes(type_, given) == size:
            if size:
                yield at, type_
            return
        match type_:
            case mono.ArrayType(element=element, length=length):
                stride = self.layout_of(element).size
                for index in range(length):
                    yield from self._unpadded_parts(element, at + index * stride, given)
            case mono.DataType():
                offsets = self.layout_of(type_).case_offsets[0]
                for declared, offset in zip(
                    mono.case_fields_of(type_, 0), offsets, strict=True
                ):
                    yield from self._unpadded_parts(declared.type, at + offset, given)
            case _:
                pass

    def _held_bytes(self, type_: mono.Type, given: mono.Type) -> int:
        """How many of the bytes of a value of `type_` hold it: all but its
        padding. Only a number or `bool`, or an array or a struct of them,
        has bytes that a program may read. `bytes_of` is asked for the
        bytes of a `given`, which holds the value."""
        match type_:
            case mono.PrimitiveType():
                return self.layout_of(type_).size
            case mono.ArrayType(element=element, length=length):
                return length * self._held_bytes(element, given)
            case mono.DataType(decl=mono.DataDecl(kind="struct")):
                return sum(
                    self._held_bytes(declared.type, given)
                    for declared in mono.case_fields_of(type_, 0)
                )
            case _:
                held = "" if type_ == given else f", which holds {mono.describe(type_)}"
                raise UserError(
                    self.loc,
                    "invalid-conversion",
                    "bytes_of reads a number or `bool`, or an array or a"
                    f" struct of them, not {mono.describe(given)}{held}",
                )

    def _lower_tag(self, subject: mono.Expr, dst: int) -> None:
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
        items: Iterable[tuple[mono.Expr, mono.Type, int]],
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
        node: mono.Build | mono.Array,
        dst: int | None,
        tag: int | None,
        items: Iterable[tuple[mono.Expr, mono.Type, int]],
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

    def _lower_build(self, node: mono.Build, dst: int | None) -> None:
        lay = self.layout_of(node.type)
        declared = mono.case_fields_of(node.type, node.tag)
        offsets = lay.case_offsets[node.tag]
        self._lower_aggregate(
            node,
            dst,
            node.tag if lay.has_tag else None,
            ((expr, declared[idx].type, offsets[idx]) for idx, expr in node.fields),
        )

    def _lower_array(self, node: mono.Array, dst: int | None) -> None:
        element = node.type.element
        stride = self.layout_of(element).size
        self._lower_aggregate(
            node,
            dst,
            None,
            ((e, element, i * stride) for i, e in enumerate(node.elements)),
        )

    def _const_bytes(
        self, expr: mono.Expr, *, allow_enum_rc: bool = False
    ) -> bytes | None:
        lay = self.layout_of(expr.type)
        if lay.has_rc and not allow_enum_rc:
            return None
        match expr:
            case mono.Const(value=None):
                return b""
            case mono.Const(value=value, type=mono.PrimitiveType(name=name)) if (
                not isinstance(value, bytes)
            ):
                _, size, packed = PRIMITIVES[name]
                return struct.pack(packed, value)[-size:]
            case mono.Array(elements=elements):
                buf = bytearray()
                for element in elements:
                    raw = self._const_bytes(element)
                    if raw is None:
                        return None
                    buf.extend(raw)
                return bytes(buf)
            case mono.Build(tag=tag, fields=fields):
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

    def _lower_arg_list(self, arguments: tuple[mono.Expr, ...]) -> tuple[int, ...]:
        values = [self._lower_val(arg, "$arg") for arg in arguments]
        return tuple(value for value in values if value is not None)

    def _lower_intrinsic(self, node: mono.Intrinsic, dst: int | None) -> None:
        all_args = node.arguments
        match node.name:
            case "trap":
                self.diverge()
            case "arc_new":
                assert dst is not None and isinstance(node.type, mono.BuiltinType)
                bid = self.lowerer.box_id_of(node.type.target)
                const_data = self._const_bytes(all_args[0], allow_enum_rc=True)
                if const_data is not None:
                    self.emit(ConstArc(dst, const_data, bid))
                    return
                src = self._lower_val(all_args[0], "$box")
                self.emit(AllocArc(dst, src, bid))
            case "arc_get":
                src = self._lower_sized(all_args[0])
                if node.type == mono.NEVER:
                    self.diverge()
                if dst is not None:
                    view = self._borrow_arc(src, node.type, "$payload")
                    self.emit(Project(dst, view, 0))
            case "arc_ptr_eq":
                assert dst is not None
                lhs = self._lower_sized(all_args[0])
                rhs = self._lower_sized(all_args[1])
                self.emit(Binary(dst, "==", lhs, rhs))
            case "array_index" | "span_index":
                self._lower_index(all_args[0], all_args[1], dst)
            case "array_span":
                assert dst is not None
                src = self._lower_val(all_args[0], "$arr")
                arr_ty = all_args[0].type
                assert isinstance(arr_ty, mono.ArrayType)
                sid = self.lowerer.span_id_of(arr_ty.element)
                self.emit(ArrayToSpan(dst, src, arr_ty.length, sid))
            case "text_join":
                assert dst is not None
                parts = self._lower_val(all_args[0], "$parts")
                parts_ty = all_args[0].type
                assert isinstance(parts_ty, mono.ArrayType)
                if parts is None:
                    self.emit(ConstBytes(dst, b""))
                    return
                count = self.new_local("$count", self.layout_of(mono.USIZE), "scalar")
                self.emit(ConstScalar(count, parts_ty.length))
                callee = self.lowerer.text_join(self.loc)
                self.emit(Call(dst, callee, (parts, count)))
            case "text_join_span":
                assert dst is not None
                parts = self._lower_sized(all_args[0], "$parts")
                data = self.new_local("$parts_data", pointer_layout(), "scalar")
                count = self.new_local(
                    "$parts_len", self.layout_of(mono.USIZE), "scalar"
                )
                self.emit(SpanRaw(data, parts))
                self.emit(SpanLen(count, parts))
                callee = self.lowerer.text_join(self.loc)
                self.emit(Call(dst, callee, (data, count)))
            case "span_empty":
                assert dst is not None
                self.emit(ConstBytes(dst, b""))
            case "size_of":
                assert dst is not None and node.of is not None
                self.emit(ConstScalar(dst, self.layout_of(node.of).size))
            case "offset_of":
                assert dst is not None and node.of is not None
                match self.layout_of(node.of).case_offsets, all_args:
                    case (offsets,), (mono.Const(value=int() as at),) if at < len(
                        offsets
                    ):
                        self.emit(ConstScalar(dst, offsets[at]))
                    case _:
                        raise UserError(
                            self.loc,
                            "missing-field",
                            f"{mono.describe(node.of)} is no struct with a field"
                            " at the index asked",
                        )
            case "bytes_of":
                assert dst is not None and isinstance(node.type, mono.BuiltinType)
                self._lower_bytes_of(all_args[0], node.type.target, dst)
            case "span_alloc":
                assert dst is not None and isinstance(node.type, mono.BuiltinType)
                count = self._lower_sized(all_args[0])
                fill = self._lower_val(all_args[1], "$fill")
                sid = self.lowerer.span_id_of(node.type.target)
                self.emit(SpanAlloc(dst, count, fill, sid))
            case "span_len" | "span_raw":
                assert dst is not None
                made = SpanLen if node.name == "span_len" else SpanRaw
                self.emit(made(dst, self._lower_sized(all_args[0], "$span")))
            case "span_subspan":
                assert dst is not None and isinstance(node.type, mono.BuiltinType)
                src = self._lower_sized(all_args[0], "$span")
                start = self._lower_sized(all_args[1])
                length = self._lower_sized(all_args[2])
                sid = self.lowerer.span_id_of(node.type.target)
                self.emit(SpanSubspan(dst, src, start, length, sid))
            case "span_set":
                assert dst is not None and isinstance(node.type, mono.BuiltinType)
                src = self._lower_sized(all_args[0], "$span")
                idx = self._lower_sized(all_args[1])
                val = self._lower_val(all_args[2], "$val")
                sid = self.lowerer.span_id_of(node.type.target)
                self.emit(SpanSet(dst, src, idx, val, sid))
            case "task_start":
                assert dst is not None
                body_lid = self._lower_val(all_args[0], "$body")
                stack_lid = self._lower_sized(all_args[1])
                entry_fn = mono.closure_apply(all_args[0].type).name
                self.emit(TaskStart(dst, body_lid, stack_lid, entry_fn))
            case "task_run":
                task_lid = self._lower_sized(all_args[0])
                self.emit(TaskRun(task_lid))
            case "cont_resume":
                cont_lid = self._lower_sized(all_args[0])
                val_lid = self._lower_val(all_args[1], "$val")
                self.emit(ContResume(cont_lid, val_lid))
            case "cont_bind":
                assert dst is not None
                cont_lid = self._lower_sized(all_args[0])
                val_lid = self._lower_val(all_args[1], "$val")
                self.emit(ContBind(dst, cont_lid, val_lid))
            case name:
                raise InternalError(f"unknown intrinsic {name!r}")


#
# Shared layout helpers and constants
#


def arc_get_source(node: mono.Expr) -> mono.Expr | None:
    """The `Arc(T)` that `node` reads with `arc_get`, if `node` is such a call."""
    match node:
        case mono.Intrinsic(name="arc_get", arguments=(arc,)):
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


# The scalar that holds each primitive, its size, and how `struct` writes it:
# a `bf16` is the high half of the `f32` that it is.
PRIMITIVES: Mapping[vocab.PrimitiveType, tuple[ValType, int, str]] = {
    "bool": ("i1", 1, "<?"),
    "i8": ("i8", 1, "<b"),
    "u8": ("i8", 1, "<B"),
    "i16": ("i16", 2, "<h"),
    "u16": ("i16", 2, "<H"),
    "i32": ("i32", 4, "<i"),
    "u32": ("i32", 4, "<I"),
    "i64": ("i64", 8, "<q"),
    "u64": ("i64", 8, "<Q"),
    "usize": ("i64", 8, "<Q"),
    "f16": ("f16", 2, "<e"),
    "bf16": ("bf16", 2, "<f"),
    "f32": ("f32", 4, "<f"),
    "f64": ("f64", 8, "<d"),
}


def append_rc_field(items: list[tuple[int, RcPlan]], offset: int, plan: RcPlan) -> None:
    match plan:
        case RcArc() | RcSpan() | RcHandle():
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
