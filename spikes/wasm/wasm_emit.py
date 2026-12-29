"""SPIKE: `anf.Program` -> the bytes of a WebAssembly module, with no LLVM.

wasm32, 8-byte pointer slots in memory (so every layout is main's), `usize` an
i64. An aggregate of at most 16 leaves is a wasm local, parameter and result
for each leaf; any other lives in a frame on a shadow stack. Every tail call is
a `return_call`; one of a function by itself can be a `loop` (`self_loops`).
"""

import struct
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from volute import anf, vocab
from volute.anf_gen import LEAF_SIZE, leaves_of

I32, I64, F32, F64 = 0x7F, 0x7E, 0x7D, 0x7C
VT = {"bool": I32, "i8": I32, "u8": I32, "i16": I32, "u16": I32, "i32": I32, "ptr": I32,
      "i64": I64, "f16": F32, "bf16": F32, "f32": F32, "f64": F64}
LOAD = {"bool": 0x2D, "i8": 0x2C, "u8": 0x2D, "i16": 0x2E, "u16": 0x2F, "i32": 0x28, "ptr": 0x28,
        "i64": 0x29, "f32": 0x2A, "f64": 0x2B}
STORE = {"bool": 0x3A, "i8": 0x3A, "u8": 0x3A, "i16": 0x3B, "u16": 0x3B, "i32": 0x36, "ptr": 0x36,
         "i64": 0x37, "f32": 0x38, "f64": 0x39}

ATOMIC_LOAD, ATOMIC_ADD, ATOMIC_SUB = b"\xfe\x10\x02\x00", b"\xfe\x1e\x02\x00", b"\xfe\x25\x02\x00"

STACK_BASE = 1024
STACK_SIZE = 64 << 20
FREE_LISTS = 16  # 32 words of free-list heads, below the stack

MATH = {"sqrt": (0x9F, F64), "sqrtf": (0x91, F32), "floor": (0x9C, F64), "floorf": (0x8E, F32),
        "ceil": (0x9B, F64), "ceilf": (0x8D, F32)}


def uleb(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def sleb(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        done = (n == 0 and not b & 0x40) or (n == -1 and b & 0x40)
        out.append(b | (0 if done else 0x80))
        if done:
            return bytes(out)


def vec(items: list[bytes]) -> bytes:
    return uleb(len(items)) + b"".join(items)


def signed(value: int, bits: int) -> int:
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


#
# Function bodies, and where a value is
#


@dataclass
class Body:
    """The code of one function, whose calls name their callees."""

    params: list[int]
    results: list[int]
    locals: list[int] = field(default_factory=list)
    parts: list[bytes | str] = field(default_factory=list)
    depth: int = 0
    spare: dict[int, list[int]] = field(default_factory=dict)
    taken: list[tuple[int, int]] | None = None

    def op(self, *codes: int) -> None:
        self.parts.append(bytes(codes))

    def raw(self, data: bytes) -> None:
        self.parts.append(data)

    def new(self, vt: int) -> int:
        """A local of `vt`: one that is spare, or one more. While statements
        are emitted it goes back with the rest of its statement's."""
        if spare := self.spare.get(vt):
            i = spare.pop()
        else:
            self.locals.append(vt)
            i = len(self.params) + len(self.locals) - 1
        if self.taken is not None:
            self.taken.append((vt, i))
        return i

    def give(self, vt: int, i: int) -> None:
        self.spare.setdefault(vt, []).append(i)

    def get(self, i: int) -> None:
        self.raw(b"\x20" + uleb(i))

    def set(self, i: int) -> None:
        self.raw(b"\x21" + uleb(i))

    def tee(self, i: int) -> None:
        self.raw(b"\x22" + uleb(i))

    def gget(self, i: int) -> None:
        self.raw(b"\x23" + uleb(i))

    def gset(self, i: int) -> None:
        self.raw(b"\x24" + uleb(i))

    def i32(self, n: int) -> None:
        self.raw(b"\x41" + sleb(signed(n, 32)))

    def i64(self, n: int) -> None:
        self.raw(b"\x42" + sleb(signed(n, 64)))

    def const(self, kind: str, value: int | float | bool) -> None:
        match kind:
            case "f32" | "f16" | "bf16":
                self.raw(b"\x43" + f32_bytes(float(value)))
            case "f64":
                self.raw(b"\x44" + struct.pack("<d", float(value)))
            case "i64":
                self.i64(int(value))
            case "u8":
                self.i32(int(value) & 0xFF)
            case "u16":
                self.i32(int(value) & 0xFFFF)
            case _:
                self.i32(int(value))

    def mem(self, code: int, offset: int) -> None:
        self.raw(bytes((code, 0)) + uleb(offset))

    def call(self, name: str) -> None:
        self.op(0x10)
        self.parts.append(name)

    def tail(self, name: str) -> None:
        self.op(0x12)
        self.parts.append(name)

    def if_(self) -> None:
        self.op(0x04, 0x40)
        self.depth += 1

    def else_(self) -> None:
        self.op(0x05)

    def block(self) -> None:
        self.op(0x02, 0x40)
        self.depth += 1

    def loop(self) -> None:
        self.op(0x03, 0x40)
        self.depth += 1

    def end(self) -> None:
        self.op(0x0B)
        self.depth -= 1

    def br(self, depth: int) -> None:
        self.raw(b"\x0c" + uleb(depth))

    def br_if(self, depth: int) -> None:
        self.raw(b"\x0d" + uleb(depth))

    def trap_if(self) -> None:
        self.if_()
        self.op(0x00)
        self.end()


def f32_bytes(value: float) -> bytes:
    try:
        return struct.pack("<f", value)
    except OverflowError:
        return struct.pack("<f", float("inf") if value > 0 else float("-inf"))


@dataclass(frozen=True)
class Regs:
    """An aggregate or a number held in wasm locals, one for each leaf."""

    leaves: dict[int, tuple[str, int]]


@dataclass(frozen=True)
class Mem:
    """A value in memory, at an offset from the address in a wasm local."""

    base: int
    offset: int = 0


type Place = Regs | Mem


#
# The module
#


@dataclass
class Module:
    program: anf.Program
    self_loops: bool = True
    # Whether counts change atomically, as llvm_abi changes them, or as if there
    # were one thread. The instructions need no shared memory.
    atomic: bool = True
    imports: dict[str, tuple[tuple[int, ...], tuple[int, ...]]] = field(default_factory=dict)
    bodies: dict[str, Body] = field(default_factory=dict)
    data: bytearray = field(default_factory=bytearray)
    constants: dict[tuple[bytes, int], int] = field(default_factory=dict)
    stats: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.data_base = STACK_BASE + STACK_SIZE
        self.functions = {fn.name: fn for fn in self.program.functions}
        self.externs = {ext.name: ext for ext in self.program.externs}
        self.args_size = 0
        # Functions that a tail call hands an aggregate in memory: its frame
        # is gone by then, so such a callee copies it out of the shared area.
        self.copied = {
            stmt.callee
            for fn in self.program.functions
            for stmt in anf.statements(fn.body)
            if isinstance(stmt, anf.TailCall)
        }

    def count(self, what: str, n: int = 1) -> None:
        self.stats[what] = self.stats.get(what, 0) + n

    def constant(self, content: bytes, align: int) -> int:
        key = (content, align)
        if key not in self.constants:
            self.data += bytes(-len(self.data) % align)
            self.constants[key] = self.data_base + len(self.data)
            self.data += content
        return self.constants[key]

    def imported(self, name: str, params: Iterable[int], results: Iterable[int]) -> str:
        self.imports["@" + name] = (tuple(params), tuple(results))
        return "@" + name

    def emit(self) -> bytes:
        for fn in self.program.functions:
            FunctionEmitter(self, fn).emit()
        main = next(fn for fn in self.program.functions if fn.export == "main")
        self.runner(main)
        self.runtime()
        return self.encode()

    def runner(self, main: anf.Function) -> None:
        params, results = signature(main)
        b = self.bodies["$run"] = Body([], [])
        if params:
            size = main.locals[main.ret_slot].layout.size  # type: ignore[index]
            b.gget(0), b.i32(anf.align_up(size, 16)), b.op(0x6B), b.gset(0)
            b.gget(0)
        b.call(main.name)
        held = [b.new(vt) for vt in results]
        for i in reversed(held):
            b.set(i)
        if main.returns_never:
            return
        rc = main.result_rc if main.ret_slot is None else main.locals[main.ret_slot].layout.rc
        if rc is not None:
            if params:
                base = b.new(I32)
                b.gget(0), b.set(base)
                RcCode(self, b).apply(rc, Mem(base), retain=False)
            else:
                lay = main.locals[main.ret_slot].layout if main.ret_slot is not None else anf.pointer_layout(rc)
                place = Regs({off: (kind, i) for (off, kind), i in zip(leaves_of(lay) or (), held)})
                RcCode(self, b).apply(rc, place, retain=False)

    #
    # The runtime, written in wasm: an allocator of power-of-two blocks, and texts
    #

    def runtime(self) -> None:
        b = self.bodies["$alloc"] = Body([I32], [I32])  # size -> address, 8-aligned
        cls, p = b.new(I32), b.new(I32)
        b.i32(32), b.get(0), b.i32(7), b.op(0x6A), b.op(0x67), b.op(0x6B), b.tee(cls)
        b.i32(4), b.op(0x49), b.if_(), b.i32(4), b.set(cls), b.end()
        b.get(cls), b.i32(2), b.op(0x74), b.mem(0x28, FREE_LISTS), b.tee(p)
        b.if_()
        b.get(cls), b.i32(2), b.op(0x74), b.get(p), b.mem(0x28, 0), b.mem(0x36, FREE_LISTS)
        b.else_()
        b.gget(1), b.tee(p), b.i32(1), b.get(cls), b.op(0x74), b.op(0x6A), b.gset(1)
        b.gget(1), b.get(p), b.op(0x49), b.trap_if()  # past 4 GiB
        b.block()
        b.gget(1), b.op(0x3F, 0), b.i32(16), b.op(0x74), b.op(0x4D), b.br_if(0)
        # Grow by what is needed, or by a quarter of what there is.
        b.gget(1), b.op(0x3F, 0), b.i32(16), b.op(0x74), b.op(0x6B), b.i32(65535), b.op(0x6A), b.i32(16), b.op(0x76)
        need = b.new(I32)
        b.tee(need), b.op(0x3F, 0), b.i32(2), b.op(0x76), b.get(need), b.op(0x3F, 0), b.i32(2), b.op(0x76), b.op(0x4B), b.op(0x1B)
        b.op(0x40, 0), b.i32(-1), b.op(0x46), b.trap_if()
        b.end()
        b.end()
        b.get(p), b.get(cls), b.mem(0x36, 0)
        b.gget(2), b.i32(1), b.op(0x6A), b.gset(2)
        b.get(p), b.i32(8), b.op(0x6A)

        b = self.bodies["$free"] = Body([I32], [])
        slot = b.new(I32)
        b.get(0), b.i32(8), b.op(0x6B), b.tee(0), b.mem(0x28, 0), b.i32(2), b.op(0x74), b.set(slot)
        b.get(0), b.get(slot), b.mem(0x28, FREE_LISTS), b.mem(0x36, 0)
        b.get(slot), b.get(0), b.mem(0x36, FREE_LISTS)
        b.gget(2), b.i32(1), b.op(0x6B), b.gset(2)

        b = self.bodies["$alloc_text"] = Body([I32], [I32])  # what the host fills a text with
        p = b.new(I32)
        b.get(0), b.i32(16), b.op(0x6A), b.call("$alloc"), b.tee(p), b.get(0), b.op(0xAD), b.mem(0x37, 0)
        b.get(p), b.i64(1), b.mem(0x37, 8)
        b.get(p), b.i32(16), b.op(0x6A)

        # (data, len, box) twice -> whether the bytes are equal
        b = self.bodies["$text_eq"] = Body([I32, I64, I32, I32, I64, I32], [I32])
        n = b.new(I32)
        b.get(1), b.get(4), b.op(0x52), b.if_(), b.i32(0), b.op(0x0F), b.end()
        b.get(1), b.op(0xA7), b.set(n)
        b.block(), b.loop()
        b.get(n), b.i32(8), b.op(0x49), b.br_if(1)
        b.get(0), b.mem(0x29, 0), b.get(3), b.mem(0x29, 0), b.op(0x52), b.if_(), b.i32(0), b.op(0x0F), b.end()
        for at, step in ((0, 8), (3, 8), (n, -8)):
            b.get(at), b.i32(step), b.op(0x6A), b.set(at)
        b.br(0), b.end(), b.end()
        b.block(), b.loop()
        b.get(n), b.op(0x45), b.br_if(1)
        b.get(0), b.mem(0x2D, 0), b.get(3), b.mem(0x2D, 0), b.op(0x47), b.if_(), b.i32(0), b.op(0x0F), b.end()
        for at, step in ((0, 1), (3, 1), (n, -1)):
            b.get(at), b.i32(step), b.op(0x6A), b.set(at)
        b.br(0), b.end(), b.end()
        b.i32(1)

        b = self.bodies["$text_lt"] = Body([I32, I64, I32, I32, I64, I32], [I32])
        i, x, y = b.new(I64), b.new(I32), b.new(I32)
        b.block(), b.loop()
        b.get(i), b.get(1), b.op(0x5A), b.br_if(1)
        b.get(i), b.get(4), b.op(0x5A), b.br_if(1)
        b.get(0), b.get(i), b.op(0xA7), b.op(0x6A), b.mem(0x2D, 0), b.set(x)
        b.get(3), b.get(i), b.op(0xA7), b.op(0x6A), b.mem(0x2D, 0), b.set(y)
        b.get(x), b.get(y), b.op(0x47), b.if_(), b.get(x), b.get(y), b.op(0x49), b.op(0x0F), b.end()
        b.get(i), b.i64(1), b.op(0x7C), b.set(i), b.br(0), b.end(), b.end()
        b.get(1), b.get(4), b.op(0x54)

        # (out, parts, count): the texts at `parts`, one after another
        b = self.bodies["$text_join"] = Body([I32, I32, I64], [])
        at, end, total, buf, n = b.new(I32), b.new(I32), b.new(I32), b.new(I32), b.new(I32)
        b.get(1), b.get(2), b.op(0xA7), b.i32(24), b.op(0x6C), b.op(0x6A), b.set(end)
        b.get(1), b.set(at), b.block(), b.loop(), b.get(at), b.get(end), b.op(0x46), b.br_if(1)
        b.get(total), b.get(at), b.mem(0x28, 8), b.op(0x6A), b.set(total)
        b.get(at), b.i32(24), b.op(0x6A), b.set(at), b.br(0), b.end(), b.end()
        b.get(total), b.if_(), b.get(total), b.call("$alloc_text"), b.set(buf), b.end()
        b.get(0), b.get(buf), b.mem(0x36, 0), b.get(0), b.get(total), b.op(0xAD), b.mem(0x37, 8), b.get(0), b.get(buf), b.mem(0x36, 16)
        b.get(1), b.set(at), b.block(), b.loop(), b.get(at), b.get(end), b.op(0x46), b.br_if(1)
        b.get(at), b.mem(0x28, 8), b.tee(n), b.if_(), b.get(buf), b.get(at), b.mem(0x28, 0), b.get(n), b.raw(b"\xfc\x0a\x00\x00"), b.end()
        b.get(buf), b.get(n), b.op(0x6A), b.set(buf)
        b.get(at), b.i32(24), b.op(0x6A), b.set(at), b.br(0), b.end(), b.end()

        # (out, magnitude, negative): a number in decimal
        b = self.bodies["$decimal"] = Body([I32, I64, I32], [])
        n, v, buf = b.new(I32), b.new(I64), b.new(I32)
        b.get(2), b.set(n), b.get(1), b.set(v)
        b.loop(), b.get(n), b.i32(1), b.op(0x6A), b.set(n), b.get(v), b.i64(10), b.op(0x80), b.tee(v), b.op(0x50), b.op(0x45), b.br_if(0), b.end()
        b.get(n), b.call("$alloc_text"), b.set(buf)
        b.get(0), b.get(buf), b.mem(0x36, 0), b.get(0), b.get(n), b.op(0xAD), b.mem(0x37, 8), b.get(0), b.get(buf), b.mem(0x36, 16)
        b.get(2), b.if_(), b.get(buf), b.i32(45), b.mem(0x3A, 0), b.end()
        b.loop(), b.get(buf), b.get(n), b.i32(1), b.op(0x6B), b.tee(n), b.op(0x6A)
        b.get(1), b.get(1), b.i64(10), b.op(0x80), b.tee(v), b.i64(10), b.op(0x7E), b.op(0x7D), b.op(0xA7), b.i32(48), b.op(0x6A), b.mem(0x3A, 0)
        b.get(v), b.tee(1), b.op(0x50), b.op(0x45), b.br_if(0), b.end()
        b = self.bodies["$format_u64"] = Body([I32, I64], [])
        b.get(0), b.get(1), b.i32(0), b.tail("$decimal")
        b = self.bodies["$format_i64"] = Body([I32, I64], [])
        b.get(0), b.i64(0), b.get(1), b.op(0x7D), b.get(1), b.get(1), b.i64(0), b.op(0x53), b.op(0x1B), b.get(1), b.i64(0), b.op(0x53), b.tail("$decimal")

    #
    # Encoding
    #

    def encode(self) -> bytes:
        # Only what `$run` reaches, and what the host calls.
        reached, todo = set[str](), ["$run", "$alloc_text", "$free"]
        while todo:
            name = todo.pop()
            if name in reached or name in self.imports:
                continue
            reached.add(name)
            todo += [part for part in self.bodies[name].parts if isinstance(part, str)]
        bodies = {name: body for name, body in self.bodies.items() if name in reached}
        used = {part for body in bodies.values() for part in body.parts if isinstance(part, str)}
        imports = {name: sig for name, sig in self.imports.items() if name in used}
        index = {name: i for i, name in enumerate((*imports, *bodies))}
        types: dict[bytes, int] = {}

        def type_index(params: Iterable[int], results: Iterable[int]) -> bytes:
            key = b"\x60" + vec([bytes((p,)) for p in params]) + vec([bytes((r,)) for r in results])
            return uleb(types.setdefault(key, len(types)))

        import_entries = [name_bytes("env") + name_bytes(name[1:]) + b"\x00" + type_index(*sig) for name, sig in imports.items()]
        function_entries = [type_index(body.params, body.results) for body in bodies.values()]
        codes: list[bytes] = []
        self.sizes: dict[str, int] = {}
        for name, body in bodies.items():
            code = b"".join(uleb(index[part]) if isinstance(part, str) else part for part in body.parts)
            runs: list[list[int]] = []
            for vt in body.locals:
                if runs and runs[-1][1] == vt:
                    runs[-1][0] += 1
                else:
                    runs.append([1, vt])
            whole = vec([uleb(n) + bytes((vt,)) for n, vt in runs]) + code + b"\x0b"
            self.sizes[name] = len(whole)
            codes.append(uleb(len(whole)) + whole)
        heap = anf.align_up(self.data_base + len(self.data) + self.args_size, 16)
        self.args_base = anf.align_up(self.data_base + len(self.data), 16)
        heap = anf.align_up(self.args_base + self.args_size, 16)
        pages = (heap + 65535 >> 16) + 16
        global_of = lambda v: bytes((I32, 1, 0x41)) + sleb(signed(v, 32)) + b"\x0b"  # noqa: E731
        sections = [
            (1, vec([*types])),
            (2, vec(import_entries)),
            (3, vec(function_entries)),
            (5, vec([b"\x00" + uleb(pages)])),
            (6, vec([global_of(self.data_base), global_of(heap), global_of(0), global_of(self.args_base)])),
            (7, vec([
                name_bytes("memory") + b"\x02\x00",
                name_bytes("live") + b"\x03\x02",
                name_bytes("run") + b"\x00" + uleb(index["$run"]),
                name_bytes("alloc_text") + b"\x00" + uleb(index["$alloc_text"]),
            ])),
            (10, vec(codes)),
            (11, vec([b"\x00\x41" + sleb(self.data_base) + b"\x0b" + uleb(len(self.data)) + bytes(self.data)] if self.data else [])),
        ]
        names = b"\x01" + sized(vec([uleb(i) + name_bytes(name) for name, i in index.items()]))
        return (
            b"\x00asm\x01\x00\x00\x00"
            + b"".join(bytes((sid,)) + sized(payload) for sid, payload in sections)
            + b"\x00" + sized(name_bytes("name") + names)
        )


def sized(payload: bytes) -> bytes:
    return uleb(len(payload)) + payload


def name_bytes(text: str) -> bytes:
    return sized(text.encode())


#
# How a function is called
#


def kind_of(lay: anf.Layout) -> str:
    leaves = leaves_of(lay)
    assert leaves is not None and len(leaves) == 1
    return leaves[0][1]


def in_memory(lay: anf.Layout) -> bool:
    return leaves_of(lay) is None


def signature(fn: anf.Function) -> tuple[list[int], list[int]]:
    params: list[int] = []
    results: list[int] = []
    if fn.ret_slot is not None:
        lay = fn.locals[fn.ret_slot].layout
        if in_memory(lay):
            params.append(I32)
        else:
            results = [VT[kind] for _, kind in leaves_of(lay) or ()]
    elif fn.result_scalar is not None:
        results = [{"i1": I32, "i8": I32, "i16": I32, "i32": I32, "ptr": I32, "i64": I64, "f16": F32, "bf16": F32, "f32": F32, "f64": F64}[fn.result_scalar]]
    for pid in fn.param_locals:
        lay = fn.locals[pid].layout
        params += [I32] if in_memory(lay) else [VT[kind] for _, kind in leaves_of(lay) or ()]
    return params, results


#
# Reference counts
#


@dataclass
class RcCode:
    """Retains and drops, by the plan of what is counted, wherever it is."""

    m: Module
    b: Body

    def load(self, place: Place, off: int, kind: str = "ptr") -> None:
        load(self.b, place, off, kind)

    def apply(self, plan: anf.RcPlan, place: Place, *, retain: bool, at: int = 0, tail: bool = False) -> None:
        """One more, or one fewer, of each reference in the value at `at` in `place`."""
        b = self.b
        call = b.tail if tail else b.call
        match plan:
            case anf.RcArc(offset=off, box_id=bid):
                self.load(place, at + off)
                call(self.retain_arc() if retain else self.drop_arc(bid))
            case anf.RcHandle(offset=off):
                self.load(place, at + off)
                call(self.retain_arc(False) if retain else self.drop_handle())
            case anf.RcReuse(box_id=bid):
                self.load(place, at)
                call(self.drop_reuse(self.m.program.boxes[bid].header))
            case anf.RcSpan(offset=off, span_id=sid):
                self.load(place, at + off + 16)
                call(self.retain_arc(False) if retain else self.drop_span(sid))
            case anf.RcFields(fields=fields):
                for i, (off, child) in enumerate(fields):
                    self.apply(child, place, retain=retain, at=at + off, tail=tail and i == len(fields) - 1)
            case anf.RcArray(length=n, stride=stride, element=child):
                if isinstance(place, Regs) or n <= 4:
                    for i in range(n):
                        self.apply(child, place, retain=retain, at=at + i * stride)
                else:
                    ptr, end = b.new(I32), b.new(I32)
                    b.get(place.base), b.i32(place.offset + at), b.op(0x6A), b.tee(ptr), b.i32(n * stride), b.op(0x6A), b.set(end)
                    b.loop()
                    self.of_memory(child, ptr, retain=retain)
                    b.get(ptr), b.i32(stride), b.op(0x6A), b.tee(ptr), b.get(end), b.op(0x47), b.br_if(0)
                    b.end()
            case anf.RcCases(cases=cases):
                for tag, child in cases:
                    self.load(place, at, "i32"), b.i32(tag), b.op(0x46)
                    b.if_()
                    self.apply(child, place, retain=retain, at=at, tail=tail)
                    if tail and not isinstance(child, anf.RcArray):
                        pass
                    b.end()

    def of_memory(self, plan: anf.RcPlan, ptr: int, *, retain: bool, tail: bool = False) -> None:
        """The same of the value at the address in the local `ptr`, by a helper."""
        name = f"${'retain' if retain else 'drop'}:{self.plan_id(plan)}"
        if name not in self.m.bodies:
            body = self.m.bodies[name] = Body([I32], [])
            RcCode(self.m, body).apply(plan, Mem(0), retain=retain, tail=True)
        self.b.get(ptr)
        (self.b.tail if tail else self.b.call)(name)

    plan_ids: dict[anf.RcPlan, int] = field(default_factory=dict)

    def plan_id(self, plan: anf.RcPlan) -> int:
        ids = self.m.__dict__.setdefault("plan_ids", {})
        return ids.setdefault(plan, len(ids))

    def retain_arc(self, immortal: bool = True) -> str:
        """One more reference, unless it is null or lives forever."""
        name = "$retain" if immortal or not self.m.atomic else "$retain_counted"
        if name not in self.m.bodies:
            b = self.m.bodies[name] = Body([I32], [])
            rc = b.new(I32)
            b.get(0), b.op(0x45), b.if_(), b.op(0x0F), b.end()
            b.get(0), b.i32(8), b.op(0x6B), b.set(0)
            if not self.m.atomic:
                b.get(0), b.mem(0x28, 0), b.tee(rc), b.i32(0), b.op(0x4A)
                b.if_(), b.get(0), b.get(rc), b.i32(1), b.op(0x6A), b.mem(0x36, 0), b.end()
            elif name == "$retain_counted":
                b.get(0), b.i32(1), b.raw(ATOMIC_ADD), b.op(0x1A)
            else:
                b.get(0), b.raw(ATOMIC_LOAD), b.i32(0), b.op(0x4A)
                b.if_(), b.get(0), b.i32(1), b.raw(ATOMIC_ADD), b.op(0x1A), b.end()
        return name

    def released(self, b: Body, ptr: int, immortal: bool = True) -> None:
        """Return where the reference at `ptr` was null, immortal or not the last."""
        rc, atomic = b.new(I32), self.m.atomic
        b.get(ptr), b.op(0x45), b.if_(), b.op(0x0F), b.end()
        if atomic and not immortal:
            b.get(ptr), b.i32(8), b.op(0x6B), b.i32(1), b.raw(ATOMIC_SUB), b.i32(1), b.op(0x47), b.if_(), b.op(0x0F), b.end()
            return
        b.get(ptr), b.i32(8), b.op(0x6B), b.raw(ATOMIC_LOAD if atomic else b"\x28\x00\x00"), b.tee(rc), b.i32(1), b.op(0x47)
        b.if_()
        if not atomic:
            b.get(rc), b.i32(1), b.op(0x4A), b.if_(), b.get(ptr), b.i32(8), b.op(0x6B), b.get(rc), b.i32(1), b.op(0x6B), b.mem(0x36, 0), b.end()
            b.op(0x0F)
        else:
            b.get(rc), b.i32(1), b.op(0x48), b.if_(), b.op(0x0F), b.end()
            # Another holder may have let go since: only the count taken says who is last.
            b.get(ptr), b.i32(8), b.op(0x6B), b.i32(1), b.raw(ATOMIC_SUB), b.i32(1), b.op(0x47), b.if_(), b.op(0x0F), b.end()
        b.end()

    def drop_arc(self, bid: int) -> str:
        name = f"$drop_arc:{bid}"
        if name not in self.m.bodies:
            desc = self.m.program.boxes[bid]
            b = self.m.bodies[name] = Body([I32], [])
            self.released(b, 0)
            RcCode(self.m, b).drop_then_free(desc.payload.rc, desc.header)
        return name

    def drop_then_free(self, plan: anf.RcPlan | None, header: int) -> None:
        """Drop what the box at local 0 holds and free it, the last `Arc` in it
        dropped by a tail call, so that a list of any length takes no stack."""
        b = self.b

        def free() -> None:
            b.get(0), b.i32(header), b.op(0x6B), b.call("$free")

        match plan:
            case None:
                free()
            case anf.RcArc(offset=off, box_id=child):
                kept = b.new(I32)
                b.get(0), b.mem(0x28, off), b.set(kept)
                free()
                b.get(kept), b.tail(self.drop_arc(child))
            case anf.RcFields(fields=fields) if (last := self.tail_field(fields)) is not None:
                off, child = fields[last]
                assert isinstance(child, anf.RcArc)
                for i, (at, other) in enumerate(fields):
                    if i != last:
                        self.apply(other, Mem(0), retain=False, at=at)
                kept = b.new(I32)
                b.get(0), b.mem(0x28, off + child.offset), b.set(kept)
                free()
                b.get(kept), b.tail(self.drop_arc(child.box_id))
            case anf.RcCases(cases=cases):
                tag = b.new(I32)
                b.get(0), b.mem(0x28, 0), b.set(tag)
                for case_tag, child in cases:
                    b.get(tag), b.i32(case_tag), b.op(0x46), b.if_()
                    self.drop_then_free(child, header)
                    b.op(0x0F)
                    b.end()
                free()
            case _:
                self.apply(plan, Mem(0), retain=False)
                free()

    def tail_field(self, fields: tuple[tuple[int, anf.RcPlan], ...]) -> int | None:
        for i in range(len(fields) - 1, -1, -1):
            if isinstance(fields[i][1], anf.RcArc):
                return i
            if self.has_effect(fields[i][1], set()):
                return None
        return None

    def has_effect(self, plan: anf.RcPlan | None, seen: set[tuple[str, int]]) -> bool:
        match plan:
            case anf.RcHandle():
                return True
            case anf.RcArc(box_id=i) if ("box", i) not in seen:
                seen.add(("box", i))
                return self.has_effect(self.m.program.boxes[i].payload.rc, seen)
            case anf.RcSpan(span_id=i) if ("span", i) not in seen:
                seen.add(("span", i))
                return self.has_effect(self.m.program.span_bufs[i].element.rc, seen)
            case anf.RcFields(fields=parts) | anf.RcCases(cases=parts):
                return any(self.has_effect(child, seen) for _, child in parts)
            case anf.RcArray(element=child):
                return self.has_effect(child, seen)
            case _:
                return False

    def drop_span(self, sid: int) -> str:
        name = f"$drop_span:{sid}"
        if name not in self.m.bodies:
            desc = self.m.program.span_bufs[sid]
            b = self.m.bodies[name] = Body([I32], [])
            self.released(b, 0, immortal=False)
            inner = RcCode(self.m, b)
            if desc.element.rc is not None and desc.element.size:
                at, end = b.new(I32), b.new(I32)
                b.get(0), b.tee(at), b.get(0), b.i32(16), b.op(0x6B), b.mem(0x28, 0), b.i32(desc.element.size), b.op(0x6C), b.op(0x6A), b.set(end)
                b.block(), b.loop()
                b.get(at), b.get(end), b.op(0x46), b.br_if(1)
                inner.of_memory(desc.element.rc, at, retain=False)
                b.get(at), b.i32(desc.element.size), b.op(0x6A), b.set(at)
                b.br(0), b.end(), b.end()
            b.get(0), b.i32(desc.header), b.op(0x6B), b.call("$free")
        return name

    def drop_handle(self) -> str:
        name = "$drop_handle"
        if name not in self.m.bodies:
            b = self.m.bodies[name] = Body([I32], [])
            self.released(b, 0, immortal=False)
            b.get(0), b.mem(0x28, 0), b.call(self.m.imported("release", [I32], []))
            b.get(0), b.i32(8), b.op(0x6B), b.call("$free")
        return name

    def drop_reuse(self, header: int) -> str:
        name = f"$drop_reuse:{header}"
        if name not in self.m.bodies:
            b = self.m.bodies[name] = Body([I32], [])
            b.get(0), b.if_(), b.get(0), b.i32(header), b.op(0x6B), b.call("$free"), b.end()
        return name


#
# Loads, stores and copies
#


def load(b: Body, place: Place, off: int, kind: str) -> None:
    if isinstance(place, Regs):
        held, local = place.leaves[off]
        assert held == kind or {held, kind} <= {"i32", "ptr"}, (held, kind)
        b.get(local)
    elif kind in ("f16", "bf16"):
        b.get(place.base), b.mem(0x2F, place.offset + off), b.call(f"@{kind}_of_bits")
    else:
        b.get(place.base), b.mem(LOAD[kind], place.offset + off)


def store(b: Body, place: Place, off: int, kind: str, push: Callable[[], None]) -> None:
    if isinstance(place, Regs):
        push()
        b.set(place.leaves[off][1])
    elif kind in ("f16", "bf16"):
        b.get(place.base), push(), b.call(f"@{kind}_bits"), b.mem(0x3B, place.offset + off)
    else:
        b.get(place.base), push(), b.mem(STORE[kind], place.offset + off)


def copy(b: Body, dst: Place, dst_off: int, src: Place, src_off: int, lay: anf.Layout, *, padding: bool = False) -> None:
    """The value of `lay` at `src_off` in `src`, to `dst_off` in `dst`."""
    leaves = None if padding else leaves_of(lay)
    if leaves is not None and (isinstance(dst, Regs) or isinstance(src, Regs) or len(leaves) <= 2):
        for off, kind in leaves:
            store(b, dst, dst_off + off, kind, lambda off=off, kind=kind: load(b, src, src_off + off, kind))
        return
    assert isinstance(dst, Mem) and isinstance(src, Mem)
    if lay.size <= 64:
        at = 0
        while at < lay.size:
            size, get, put = next(c for c in ((8, 0x29, 0x37), (4, 0x28, 0x36), (2, 0x2F, 0x3B), (1, 0x2D, 0x3A)) if at + c[0] <= lay.size)
            b.get(dst.base), b.get(src.base), b.mem(get, src.offset + src_off + at), b.mem(put, dst.offset + dst_off + at)
            at += size
        return
    push_address(b, dst, dst_off), push_address(b, src, src_off), b.i32(lay.size), b.raw(b"\xfc\x0a\x00\x00")


def push_address(b: Body, place: Mem, off: int = 0) -> None:
    b.get(place.base)
    if place.offset + off:
        b.i32(place.offset + off), b.op(0x6A)


#
# One function
#


INT = {  # operator -> the i32 opcode, and the i64 one: (signed, unsigned)
    "+": ((0x6A, 0x6A), (0x7C, 0x7C)), "-": ((0x6B, 0x6B), (0x7D, 0x7D)), "*": ((0x6C, 0x6C), (0x7E, 0x7E)),
    "/": ((0x6D, 0x6E), (0x7F, 0x80)), "%": ((0x6F, 0x70), (0x81, 0x82)),
    "&": ((0x71, 0x71), (0x83, 0x83)), "|": ((0x72, 0x72), (0x84, 0x84)), "^": ((0x73, 0x73), (0x85, 0x85)),
    "<<": ((0x74, 0x74), (0x86, 0x86)), ">>": ((0x75, 0x76), (0x87, 0x88)),
    "==": ((0x46, 0x46), (0x51, 0x51)), "!=": ((0x47, 0x47), (0x52, 0x52)),
    "<": ((0x48, 0x49), (0x53, 0x54)), ">": ((0x4A, 0x4B), (0x55, 0x56)),
    "<=": ((0x4C, 0x4D), (0x57, 0x58)), ">=": ((0x4E, 0x4F), (0x59, 0x5A)),
}
FLOAT = {"+": (0x92, 0xA0), "-": (0x93, 0xA1), "*": (0x94, 0xA2), "/": (0x95, 0xA3),
         "==": (0x5B, 0x61), "!=": (0x5C, 0x62), "<": (0x5D, 0x63), ">": (0x5E, 0x64), "<=": (0x5F, 0x65), ">=": (0x60, 0x66)}


@dataclass
class FunctionEmitter:
    m: Module
    fn: anf.Function

    def emit(self) -> None:
        fn, m = self.fn, self.m
        params, results = signature(fn)
        b = self.b = m.bodies[fn.name] = Body(params, results)
        self.rc = RcCode(m, b)
        self.frame_size = 0
        self.free_slots: dict[int, list[Mem]] = {}
        self.places: dict[int, Place] = {}
        dynamic = {
            stmt.src
            for stmt in anf.statements(fn.body)
            if isinstance(stmt, anf.IndexLoad) and stmt.array_len is not None
        }
        # What `reflect.bytes_of` reads as bytes, whose padding is zeros.
        zeroed = {stmt.dst for stmt in anf.statements(fn.body) if isinstance(stmt, anf.InitBytes)}
        dynamic |= {stmt.src for stmt in anf.statements(fn.body) if isinstance(stmt, anf.ArrayToSpan) and stmt.src in zeroed}
        # The frame's address is known to be needed only once a slot is; ask
        # for the local first, and leave the prologue to the end.
        fp = b.new(I32)
        next_param = 0
        entry: list[tuple[Place, int | Regs, anf.Layout]] = []
        if fn.ret_slot is not None and in_memory(fn.locals[fn.ret_slot].layout):
            self.places[fn.ret_slot] = Mem(0)
            next_param = 1
        for pid in fn.param_locals:
            lay = fn.locals[pid].layout
            if in_memory(lay):
                if fn.name in m.copied:
                    self.places[pid] = self.slot(fp, lay)
                    entry.append((self.places[pid], next_param, lay))
                else:
                    self.places[pid] = Mem(next_param)
                next_param += 1
            else:
                regs = Regs({off: (kind, next_param + i) for i, (off, kind) in enumerate(leaves_of(lay) or ())})
                next_param += len(regs.leaves)
                if pid in dynamic:
                    self.places[pid] = self.slot(fp, lay)
                    entry.append((self.places[pid], regs, lay))
                else:
                    self.places[pid] = regs
        self.fp = fp
        self.dynamic = dynamic
        self.last: dict[int, int] = {}
        self.at = 0
        for at, stmt in enumerate(anf.statements(fn.body)):
            for lid in stmt_locals(stmt):
                self.last[lid] = at
        if fn.ret_slot is not None:
            self.last[fn.ret_slot] = 1 << 60
            self.placed(fn.ret_slot)
        # A parameter that the function's loop starts again with stays put.
        for pid in fn.param_locals:
            self.last[pid] = 1 << 60
        self.ending: dict[int, list[int]] = {}
        for lid, at in self.last.items():
            self.ending.setdefault(at, []).append(lid)
        for place, source, lay in entry:
            copy(b, place, 0, source if isinstance(source, Regs) else Mem(source), 0, lay)
        loops = m.self_loops and any(
            isinstance(s, anf.TailCall) and s.callee == fn.name for s in anf.statements(fn.body)
        )
        self.loop_depth: int | None = None
        if loops:
            b.loop()
            self.loop_depth = b.depth
        ended = self.statements(fn.body)
        if not ended:
            if fn.returns_never or (fn.result_scalar is not None):
                b.op(0x00)
            else:
                self.leave(None)
        if loops:
            b.end()
        b.op(0x00) if ended or loops else None
        size = anf.align_up(self.frame_size, 16)
        if size:
            head = Body(params, results)
            head.gget(0), head.i32(size), head.op(0x6B), head.tee(fp), head.gset(0)
            b.parts[:0] = head.parts
            b.parts = [self.epilogue(size) if part == "$leave" else part for part in b.parts]
            m.count("functions with a frame")
        else:
            b.parts = [part for part in b.parts if part != "$leave"]
        m.count("functions")

    def epilogue(self, size: int) -> bytes:
        return b"\x20" + uleb(self.fp) + b"\x41" + sleb(size) + b"\x6a\x24\x00"

    def slot(self, fp: int, lay: anf.Layout) -> Mem:
        if self.free_slots.get(max(lay.size, 1)):
            return self.free_slots[max(lay.size, 1)].pop()
        at = anf.align_up(self.frame_size, max(lay.align, 8))
        self.frame_size = at + max(lay.size, 1)
        return Mem(fp, at)

    def temp(self, size: int) -> Mem:
        return self.slot(self.fp, anf.Layout(size, 8, None))

    def leave(self, value: int | None) -> None:
        """Push the result, pop the frame and return."""
        fn, b = self.fn, self.b
        if value is not None:
            self.push(value)
        elif fn.ret_slot is not None and isinstance(place := self.places[fn.ret_slot], Regs):
            for _, local in place.leaves.values():
                b.get(local)
        b.parts.append("$leave")
        b.op(0x0F)

    def push(self, lid: int) -> None:
        """A scalar local, or each leaf of an aggregate, or its address."""
        lay = self.fn.locals[lid].layout
        place = self.places[lid]
        leaves = leaves_of(lay)
        if leaves is None:
            assert isinstance(place, Mem)
            push_address(self.b, place)
        else:
            for off, kind in leaves:
                load(self.b, place, off, kind)

    def pop(self, lid: int) -> None:
        """What a call left on the stack, into `lid`."""
        lay = self.fn.locals[lid].layout
        place, leaves = self.places[lid], leaves_of(lay) or ()
        if isinstance(place, Regs):
            for off, _ in reversed(leaves):
                self.b.set(place.leaves[off][1])
            return
        temps = [self.b.new(VT[kind]) for _, kind in leaves]
        for t in reversed(temps):
            self.b.set(t)
        for (off, kind), t in zip(leaves, temps, strict=True):
            store(self.b, place, off, kind, lambda t=t: self.b.get(t))

    def kind(self, lid: int) -> str:
        return kind_of(self.fn.locals[lid].layout)

    def put(self, lid: int, push: Callable[[], None]) -> None:
        store(self.b, self.places[lid], 0, self.kind(lid), push)

    def statements(self, stmts: tuple[anf.Stmt, ...]) -> bool:
        """Emit each, and say whether control never gets past them."""
        for stmt in stmts:
            at, self.at = self.at, self.at + 1
            for lid in stmt_locals(stmt):
                self.placed(lid)
            if isinstance(stmt, anf.If):
                ended = self.statement(stmt)
            else:
                self.b.taken = []
                ended = self.statement(stmt)
                for vt, i in self.b.taken:
                    self.b.give(vt, i)
                self.b.taken = None
            for lid in self.ending.get(at, ()):
                self.freed(lid)
            if ended:
                # What was not written still had places in the order.
                rest = stmts[stmts.index(stmt) + 1 :]
                self.at += sum(1 for _ in anf.statements(rest))
                return True
        return False

    def placed(self, lid: int) -> None:
        """Give the local `lid` its place, the first time it is met."""
        if lid in self.places:
            return
        b, decl = self.b, self.fn.locals[lid]
        leaves = leaves_of(decl.layout)
        if decl.storage == "view":
            self.places[lid] = Mem(b.new(I32))
        elif leaves is None or lid in self.dynamic:
            self.places[lid] = self.slot(self.fp, decl.layout)
            self.m.count("slots in memory")
        else:
            self.places[lid] = Regs({off: (kind, b.new(VT[kind])) for off, kind in leaves})
            if decl.storage == "slot":
                self.m.count("slots in registers")

    def freed(self, lid: int) -> None:
        place = self.places[lid]
        if isinstance(place, Regs):
            for kind, i in place.leaves.values():
                self.b.give(VT[kind], i)
        elif self.fn.locals[lid].storage == "view":
            self.b.give(I32, place.base)
        elif place.base == self.fp:
            self.free_slots.setdefault(max(self.fn.locals[lid].layout.size, 1), []).append(place)

    def statement(self, stmt: anf.Stmt) -> bool:
        b, loc, places = self.b, self.fn.locals, self.places
        match stmt:
            case anf.ConstScalar(d, value):
                self.put(d, lambda: b.const(self.kind(d), value))
            case anf.ConstBytes(d, content):
                data = self.m.constant(content, 1) if content else 0
                self.span(d, lambda: b.i32(data), lambda: b.i64(len(content)), lambda: b.i32(0))
            case anf.ConstArc(d, content, box_id):
                header = self.m.program.boxes[box_id].header
                at = self.m.constant(bytes(header - 8) + struct.pack("<q", -1) + content, max(header, 8))
                self.put(d, lambda: b.i32(at + header))
            case anf.InitBytes(d, data):
                self.init(d, data)
            case anf.Move(d, s):
                copy(b, places[d], 0, places[s], 0, loc[d].layout)
            case anf.Retain(s):
                self.count_all(s, retain=True)
            case anf.Drop(s):
                self.count_all(s, retain=False)
            case anf.Unary(d, op, s):
                self.put(d, lambda: self.unary(op, s))
            case anf.Binary(d, op, left, right):
                self.binary(d, op, left, right)
            case anf.Convert(d, s):
                self.put(d, lambda: self.convert(self.kind(s), self.kind(d), loc[s].layout.prim or "bool", loc[d].layout.prim or "bool", lambda: self.push(s)))
            case anf.LoadTag(d, s):
                null_tag = loc[s].layout.nullable_null_tag
                if null_tag is None:
                    self.put(d, lambda: load(b, places[s], 0, "i32"))
                else:
                    self.put(d, lambda: (self.push(s), b.op(0x45), *([b.op(0x45)] if null_tag == 0 else [])))  # type: ignore[arg-type]
            case anf.Project(d, s, off):
                if d is not None:
                    copy(b, places[d], 0, places[s], off if loc[s].storage != "scalar" else 0, loc[d].layout)
                    self.count_all(d, retain=True)
            case anf.IndexLoad(d, s, idx, stride, arr_len):
                self.index(d, s, idx, stride, arr_len)
            case anf.Assemble(d, tag, fields):
                null_tag = loc[d].layout.nullable_null_tag
                if null_tag is not None:
                    self.put(d, (lambda: b.i32(0)) if tag == null_tag else (lambda: self.push(fields[0][1])))
                else:
                    if tag is not None:
                        store(b, places[d], 0, "i32", lambda: b.i32(tag))
                    for off, src in fields:
                        copy(b, places[d], off, places[src], 0, loc[src].layout)
            case anf.AllocArc(d, src, box_id, reuse):
                box = self.box(box_id, reuse)
                if src is not None:
                    copy(b, Mem(box), 0, places[src], 0, loc[src].layout)
                self.put(d, lambda: b.get(box))
            case anf.BorrowArc(d, src):
                place = places[d]
                assert isinstance(place, Mem)
                self.push(src), b.set(place.base)
            case anf.DropReuse(tok, src, box_id):
                self.drop_reuse(tok, src, box_id)
            case anf.ArrayToSpan(d, src, length, span_id):
                desc = self.m.program.span_bufs[span_id]
                if length == 0 or desc.element.size == 0 or src is None:
                    self.span(d, lambda: b.i32(0), lambda: b.i64(length), lambda: b.i32(0))
                else:
                    box = self.buffer(lambda: b.i64(length), desc)
                    copy(b, Mem(box), 0, places[src], 0, loc[src].layout, padding=isinstance(places[src], Mem))
                    self.span(d, lambda: b.get(box), lambda: b.i64(length), lambda: b.get(box))
            case anf.SpanAlloc(d, count, fill, span_id):
                self.span_alloc(d, count, fill, span_id)
            case anf.SpanLen(d, s):
                self.put(d, lambda: load(b, places[s], 8, "i64"))
            case anf.SpanRaw(d, s):
                self.put(d, lambda: load(b, places[s], 0, "ptr"))
            case anf.SpanSubspan(d, s, start, length, span_id):
                self.subspan(d, s, start, length, span_id)
            case anf.SpanSet(d, s, idx, val, span_id):
                self.span_set(d, s, idx, val, span_id)
            case anf.Call(d, callee, args, _, returns_never):
                self.call(d, callee, args)
                if returns_never:
                    b.op(0x00)
                    return True
            case anf.TailCall(callee, args):
                self.tail_call(callee, args)
                return True
            case anf.WriteArcHole(next_out, out_ptr, box_id, tag, fields, hole, reuse):
                box = self.box(box_id, reuse)
                if tag is not None:
                    b.get(box), b.i32(tag), b.mem(0x36, 0)
                for off, src in fields:
                    copy(b, Mem(box), off, places[src], 0, loc[src].layout)
                b.get(box), b.i32(0), b.mem(0x36, hole)
                self.push(out_ptr), b.get(box), b.mem(0x36, 0)
                self.put(next_out, lambda: (b.get(box), b.i32(hole), b.op(0x6A)))  # type: ignore[arg-type,return-value]
            case anf.StoreArc(out_ptr, src):
                self.push(out_ptr), self.push(src), b.mem(0x36, 0)
            case anf.CallInto(dst=d, callee=callee, args=args):
                out = self.temp(8)
                b.get(out.base), b.i32(0), b.mem(0x36, out.offset)
                push_address(b, out)
                for a in args:
                    self.push(a)
                b.call(callee)
                self.put(d, lambda: load(b, out, 0, "ptr"))
            case anf.If(cond, yes, no):
                self.push(cond)
                b.if_()
                yes_ended = self.statements(yes)
                no_ended = False
                if no:
                    b.else_()
                    no_ended = self.statements(no)
                b.end()
                if yes_ended and no_ended:
                    return True
            case anf.Return(value):
                self.leave(value)
                return True
            case anf.Unreachable():
                b.op(0x00)
                return True
            case _:
                raise NotImplementedError(type(stmt).__name__)
        return False

    def span(self, d: int, data: Callable[[], None], length: Callable[[], None], box: Callable[[], None]) -> None:
        store(self.b, self.places[d], 0, "ptr", data)
        store(self.b, self.places[d], 8, "i64", length)
        store(self.b, self.places[d], 16, "ptr", box)

    def count_all(self, lid: int, *, retain: bool) -> None:
        plan = self.fn.locals[lid].layout.rc
        if plan is None:
            return
        place = self.places[lid]
        if isinstance(place, Mem):
            address = self.b.new(I32)
            push_address(self.b, place), self.b.set(address)
            self.rc.of_memory(plan, address, retain=retain)
        else:
            self.rc.apply(plan, place, retain=retain)

    def init(self, d: int, data: bytes) -> None:
        b, place = self.b, self.places[d]
        if isinstance(place, Regs):
            for off, (kind, local) in place.leaves.items():
                raw = data[off : off + LEAF_SIZE[kind]]
                match kind:
                    case "f32" | "f64":
                        b.raw((b"\x43" if kind == "f32" else b"\x44") + raw)
                    case "f16":
                        b.const(kind, struct.unpack("<e", raw)[0])
                    case "bf16":
                        b.const(kind, struct.unpack("<f", b"\0\0" + raw)[0])
                    case _:
                        b.const(kind, int.from_bytes(raw, "little", signed=kind in ("i8", "i16")))
                b.set(local)
        elif not any(data):
            push_address(b, place), b.i32(0), b.i32(len(data)), b.raw(b"\xfc\x0b\x00")
        else:
            push_address(b, place), b.i32(self.m.constant(data, 8)), b.i32(len(data)), b.raw(b"\xfc\x0a\x00\x00")

    #
    # The heap
    #

    def box(self, box_id: int, reuse: int | None) -> int:
        """A local with the address of a box to fill, whose count is 1."""
        b, desc = self.b, self.m.program.boxes[box_id]
        box = b.new(I32)

        def fresh() -> None:
            b.i32(desc.header + desc.payload.size), b.call("$alloc"), b.i32(desc.header), b.op(0x6A), b.set(box)

        if reuse is None:
            fresh()
        else:
            self.push(reuse), b.tee(box), b.op(0x45), b.if_(), fresh(), b.end()
        b.get(box), b.i32(8), b.op(0x6B), b.i32(1), b.mem(0x36, 0)
        return box

    def drop_reuse(self, tok: int, src: int, box_id: int) -> None:
        b, payload = self.b, self.m.program.boxes[box_id].payload.rc
        p, rc = b.new(I32), b.new(I32)
        atomic = self.m.atomic
        self.push(src), b.tee(p), b.i32(8), b.op(0x6B), b.raw(ATOMIC_LOAD) if atomic else b.mem(0x28, 0), b.tee(rc)
        if atomic:
            # The last holder: the only one there is, or the one that takes the count from 1.
            last = b.new(I32)
            b.i32(1), b.op(0x46), b.tee(last), b.op(0x45), b.get(rc), b.i32(1), b.op(0x4A), b.op(0x71), b.if_()
            b.get(p), b.i32(8), b.op(0x6B), b.i32(1), b.raw(ATOMIC_SUB), b.i32(1), b.op(0x46), b.set(last), b.end()
            b.get(last)
        else:
            b.i32(1), b.op(0x46)
        b.if_()
        if payload is not None:
            self.rc.of_memory(payload, p, retain=False)
        b.else_()
        if not atomic:
            b.get(rc), b.i32(1), b.op(0x4A), b.if_(), b.get(p), b.i32(8), b.op(0x6B), b.get(rc), b.i32(1), b.op(0x6B), b.mem(0x36, 0), b.end()
        b.i32(0), b.set(p)
        b.end()
        self.put(tok, lambda: b.get(p))

    def buffer(self, count: Callable[[], None], desc: anf.SpanBufDesc) -> int:
        """A local with the address of a fresh buffer of `count` elements."""
        b, size = self.b, desc.element.size
        box = b.new(I32)
        count(), b.i64(((1 << 31) - 64 - desc.header) // size), b.op(0x56), b.trap_if()
        count(), b.op(0xA7), b.i32(size), b.op(0x6C), b.i32(desc.header), b.op(0x6A), b.call("$alloc")
        b.i32(desc.header), b.op(0x6A), b.tee(box)
        b.i32(16), b.op(0x6B), count(), b.mem(0x37, 0)
        b.get(box), b.i32(8), b.op(0x6B), b.i32(1), b.mem(0x36, 0)
        return box

    def span_alloc(self, d: int, count: int, fill: int | None, span_id: int) -> None:
        b, desc = self.b, self.m.program.span_bufs[span_id]
        size = desc.element.size
        if size == 0 or fill is None:
            self.span(d, lambda: b.i32(0), lambda: self.push(count), lambda: b.i32(0))
            return
        out, at, end = b.new(I32), b.new(I32), b.new(I32)
        b.i32(0), b.set(out)
        self.push(count), b.op(0x50), b.op(0x45), b.if_()
        box = self.buffer(lambda: self.push(count), desc)
        b.get(box), b.tee(out), b.tee(at), self.push(count), b.op(0xA7), b.i32(size), b.op(0x6C), b.op(0x6A), b.set(end)
        b.loop()
        copy(b, Mem(at), 0, self.places[fill], 0, desc.element)
        if desc.element.rc is not None:
            self.count_all(fill, retain=True)
        b.get(at), b.i32(size), b.op(0x6A), b.tee(at), b.get(end), b.op(0x47), b.br_if(0)
        b.end()
        b.end()
        self.span(d, lambda: b.get(out), lambda: self.push(count), lambda: b.get(out))

    def subspan(self, d: int, s: int, start: int, length: int, span_id: int) -> None:
        b, src, size = self.b, self.places[s], self.m.program.span_bufs[span_id].element.size
        self.push(start), load(b, src, 8, "i64"), b.op(0x56), b.trap_if()
        self.push(length), load(b, src, 8, "i64"), self.push(start), b.op(0x7D), b.op(0x56), b.trap_if()
        if size == 0:
            self.span(d, lambda: b.i32(0), lambda: self.push(length), lambda: b.i32(0))
            return
        data, box, n = b.new(I32), b.new(I32), b.new(I64)
        load(b, src, 0, "ptr"), self.push(start), b.op(0xA7), b.i32(size), b.op(0x6C), b.op(0x6A), b.set(data)
        load(b, src, 16, "ptr"), b.set(box), self.push(length), b.tee(n), b.op(0x50)
        b.if_(), b.get(box), b.call(self.rc.drop_span(span_id)), b.i32(0), b.set(data), b.i32(0), b.set(box), b.end()
        self.span(d, lambda: b.get(data), lambda: b.get(n), lambda: b.get(box))

    def span_set(self, d: int, s: int, idx: int, val: int | None, span_id: int) -> None:
        b, src, desc = self.b, self.places[s], self.m.program.span_bufs[span_id]
        size, rc = desc.element.size, desc.element.rc
        self.push(idx), load(b, src, 8, "i64"), b.op(0x5A), b.trap_if()
        if size == 0 or val is None:
            self.span(d, lambda: b.i32(0), lambda: load(b, src, 8, "i64"), lambda: b.i32(0))
            return
        data, box, n, at = b.new(I32), b.new(I32), b.new(I64), b.new(I32)
        load(b, src, 0, "ptr"), b.set(data), load(b, src, 8, "i64"), b.set(n), load(b, src, 16, "ptr"), b.set(box)
        # Written in place where nothing else holds it, and into a copy otherwise.
        b.block(), b.block()
        b.get(box), b.op(0x45), b.br_if(0)
        b.get(box), b.i32(8), b.op(0x6B), b.raw(ATOMIC_LOAD) if self.m.atomic else b.mem(0x28, 0), b.i32(1), b.op(0x47), b.br_if(0)
        b.get(data), self.push(idx), b.op(0xA7), b.i32(size), b.op(0x6C), b.op(0x6A), b.set(at)
        if rc is not None:
            self.rc.of_memory(rc, at, retain=False)
        b.br(1), b.end()
        fresh = self.buffer(lambda: b.get(n), desc)
        b.get(fresh), b.get(data), b.get(n), b.op(0xA7), b.i32(size), b.op(0x6C), b.raw(b"\xfc\x0a\x00\x00")
        b.get(fresh), self.push(idx), b.op(0xA7), b.i32(size), b.op(0x6C), b.op(0x6A), b.set(at)
        if rc is not None:
            each, end = b.new(I32), b.new(I32)
            b.get(fresh), b.tee(each), b.get(n), b.op(0xA7), b.i32(size), b.op(0x6C), b.op(0x6A), b.set(end)
            b.loop(), b.get(each), b.get(at), b.op(0x47), b.if_()
            self.rc.of_memory(rc, each, retain=True)
            b.end(), b.get(each), b.i32(size), b.op(0x6A), b.tee(each), b.get(end), b.op(0x47), b.br_if(0), b.end()
        b.get(box), b.call(self.rc.drop_span(span_id))
        b.get(fresh), b.tee(data), b.set(box)
        b.end()
        copy(b, Mem(at), 0, self.places[val], 0, desc.element)
        self.span(d, lambda: b.get(data), lambda: b.get(n), lambda: b.get(box))

    def index(self, d: int | None, s: int | None, idx: int, stride: int, arr_len: int | None) -> None:
        b = self.b
        self.push(idx)
        if arr_len is None:
            assert s is not None
            load(b, self.places[s], 8, "i64")
        else:
            b.i64(arr_len)
        b.op(0x5A), b.trap_if()
        if d is None or s is None:
            return
        at = b.new(I32)
        if arr_len is None:
            load(b, self.places[s], 0, "ptr")
        else:
            place = self.places[s]
            assert isinstance(place, Mem)
            push_address(b, place)
        self.push(idx), b.op(0xA7)
        if stride != 1:
            b.i32(stride), b.op(0x6C)
        b.op(0x6A), b.set(at)
        copy(b, self.places[d], 0, Mem(at), 0, self.fn.locals[d].layout)
        self.count_all(d, retain=True)

    #
    # Calls
    #

    def call(self, d: int | None, callee: str, args: tuple[int, ...]) -> None:
        b = self.b
        if callee in self.m.externs:
            self.extern(d, self.m.externs[callee], args)
            return
        target = self.m.functions[callee]
        ret = target.ret_slot
        if ret is not None and in_memory(target.locals[ret].layout):
            assert d is not None
            place = self.places[d]
            assert isinstance(place, Mem)
            push_address(b, place)
            for a in args:
                self.push(a)
            b.call(callee)
            return
        for a in args:
            self.push(a)
        b.call(callee)
        results = signature(target)[1]
        if d is not None and results:
            self.pop(d)
        else:
            for _ in results:
                b.op(0x1A)

    def tail_call(self, callee: str, args: tuple[int, ...]) -> None:
        b, fn = self.b, self.fn
        target = self.m.functions[callee]
        itself = callee == fn.name and self.loop_depth is not None
        if not itself and target.ret_slot is not None and in_memory(target.locals[target.ret_slot].layout):
            b.get(0)
        area = 0
        for a, pid in zip(args, target.param_locals, strict=True):
            lay = fn.locals[a].layout
            if in_memory(lay):
                if itself and a == pid:
                    continue
                # What is in memory goes through the shared area, since this
                # frame is gone when the callee reads it.
                base = b.new(I32)
                b.gget(3), b.set(base)
                copy(b, Mem(base, area), 0, self.places[a], 0, lay)
                b.get(base), b.i32(area), b.op(0x6A)
                area += anf.align_up(lay.size, 8)
            elif not (itself and a == pid):
                self.push(a)
        self.m.args_size = max(self.m.args_size, area)
        if not itself:
            b.parts.append("$leave")
            b.tail(callee)
            return
        for a, pid in reversed(list(zip(args, target.param_locals, strict=True))):
            if a == pid:
                continue
            lay = fn.locals[a].layout
            if in_memory(lay):
                base = b.new(I32)
                b.set(base)
                copy(b, self.places[pid], 0, Mem(base), 0, lay)
            else:
                self.pop(pid)
        assert self.loop_depth is not None
        b.br(b.depth - self.loop_depth)

    def extern(self, d: int | None, ext: anf.ExternFunc, args: tuple[int, ...]) -> None:
        b, loc = self.b, self.fn.locals
        name = ext.link_name
        match name:
            case "volute_text_eq" | "volute_text_lt":
                for a in args:
                    self.push(a)
                b.call("$" + name.removeprefix("volute_"))
                self.pop(d) if d is not None else b.op(0x1A)
                return
            case "volute_f32_bits" | "volute_f32_of_bits":
                assert d is not None
                self.put(d, lambda: (self.push(args[0]), b.op(0xBC if name == "volute_f32_bits" else 0xBE)))  # type: ignore[arg-type,return-value]
                return
            case _ if name in MATH:
                assert d is not None
                self.put(d, lambda: (self.push(args[0]), b.op(MATH[name][0])))  # type: ignore[arg-type,return-value]
                return
            case _:
                pass
        # The host is handed an aggregate by its address, and fills one in.
        out: Mem | None = None
        if ext.returns_aggregate:
            assert d is not None
            place = self.places[d]
            out = place if isinstance(place, Mem) else self.temp(loc[d].layout.size)
            push_address(b, out)
        params = [I32] if ext.returns_aggregate else []
        for a, abi in zip(args, ext.params, strict=True):
            lay, place = loc[a].layout, self.places[a]
            if isinstance(abi, anf.ExternRef):
                box = b.new(I32)
                self.push(a), b.tee(box), b.mem(0x28, 0)  # address 0 holds 0
                params.append(I32)
            elif lay.is_aggregate:
                spilled = place if isinstance(place, Mem) else self.temp(lay.size)
                if spilled is not place:
                    before = len(b.parts)
                    copy(b, spilled, 0, place, 0, lay)
                    assert len(b.parts) > before
                push_address(b, spilled)
                params.append(I32)
            else:
                self.push(a)
                params.append(VT[self.kind(a)])
        results: list[int] = []
        if isinstance(ext.result, anf.ExternRef):
            results = [I32]
        elif ext.result is not None:
            results = [{"i1": I32, "i8": I32, "i16": I32, "i32": I32, "ptr": I32, "i64": I64, "f16": F32, "bf16": F32, "f32": F32, "f64": F64}[ext.result.valtype]]
        inside = {"volute_text_join": "$text_join", "volute_format_u64": "$format_u64", "volute_format_i64": "$format_i64"}
        b.call(inside[name] if name in inside else self.m.imported(name, params, results))
        if isinstance(ext.result, anf.ExternRef):
            assert d is not None
            handle, box = b.new(I32), b.new(I32)
            b.set(handle)
            if ext.result.nullable:
                b.i32(0), b.set(box), b.get(handle), b.if_()
            else:
                b.get(handle), b.op(0x45), b.trap_if()
            b.i32(16), b.call("$alloc"), b.tee(box), b.i32(1), b.mem(0x36, 0)
            b.get(box), b.i32(8), b.op(0x6A), b.tee(box), b.get(handle), b.mem(0x36, 0)
            if ext.result.nullable:
                b.end()
            self.put(d, lambda: b.get(box))
        elif ext.returns_aggregate:
            assert d is not None and out is not None
            if out is not self.places[d]:
                copy(b, self.places[d], 0, out, 0, loc[d].layout)
        elif results:
            self.pop(d) if d is not None else b.op(0x1A)

    #
    # Numbers. A narrow integer is held extended as its type says.
    #

    def wrap(self, kind: str) -> None:
        b = self.b
        match kind:
            case "i8":
                b.op(0xC0)
            case "i16":
                b.op(0xC1)
            case "u8":
                b.i32(0xFF), b.op(0x71)
            case "u16":
                b.i32(0xFFFF), b.op(0x71)
            case "f16" | "bf16":
                b.op(0xBB), b.call(self.m.imported(f"{kind}_round", [F64], [F32]))
            case _:
                pass

    def unary(self, op: str, s: int) -> None:
        b, kind = self.b, self.kind(s)
        if op == "!":
            self.push(s), b.op(0x45)
        elif op == "-" and kind in ("f16", "bf16", "f32", "f64"):
            self.push(s), b.op(0x9A if kind == "f64" else 0x8C)
        elif op == "-":
            b.const(kind, 0), self.push(s), b.op(0x7D if kind == "i64" else 0x6B), self.wrap(kind)
        else:
            self.push(s), b.const("i64" if kind == "i64" else "i32", -1), b.op(0x85 if kind == "i64" else 0x73), self.wrap(kind)

    def binary(self, d: int, op: vocab.BinaryOperator, left: int, right: int) -> None:
        b, kind = self.b, self.kind(left)
        prim = self.fn.locals[left].layout.prim
        if kind in ("f16", "bf16", "f32", "f64"):
            def number() -> None:
                self.push(left), self.push(right), b.op(FLOAT[op][kind == "f64"])
                if op in "+-*/":
                    self.wrap(kind)
            self.put(d, number)
            return
        wide = kind == "i64"
        is_signed = prim in vocab.SIGNED
        bits = LEAF_SIZE[kind] * 8 if kind != "bool" else 1

        def integer() -> None:
            self.push(left), self.push(right)
            if op in ("<<", ">>") and bits < 32:
                b.i32(bits - 1), b.op(0x71)
            b.op(INT[op][wide][not is_signed])
            if op in ("+", "-", "*", "<<"):
                self.wrap(kind)

        if op == "/" and is_signed and bits < 32:
            # MIN / -1 does not fit, where wasm divides in 32 bits.
            quotient = b.new(I32)
            self.push(left), self.push(right), b.op(0x6D), b.tee(quotient), b.i32(1 << (bits - 1)), b.op(0x46), b.trap_if()
            self.put(d, lambda: b.get(quotient))
            return
        self.put(d, integer)

    def convert(self, source: str, target: str, src: str, dst: str, push: Callable[[], None]) -> None:
        b = self.b
        push()
        floats = ("f16", "bf16", "f32", "f64")
        if src == dst:
            return
        if source in floats and target in floats:
            if target == "f64":
                b.op(0xBB)
            elif target == "f32":
                if source == "f64":
                    b.op(0xB6)
            else:
                if source != "f64":
                    b.op(0xBB)
                b.call(self.m.imported(f"{target}_round", [F64], [F32]))
        elif source in floats:
            is_signed, wide, double = dst in vocab.SIGNED, target == "i64", source == "f64"
            b.raw(b"\xfc" + bytes((4 * wide + 2 * double + (not is_signed),)))
            if target in ("i8", "i16", "u8", "u16"):
                low, high = vocab.limits(dst)  # type: ignore[arg-type]
                v = b.new(I32)
                less, more = (0x48, 0x4A) if is_signed else (0x49, 0x4B)
                b.set(v)
                b.get(v), b.i32(high), b.get(v), b.i32(high), b.op(less), b.op(0x1B), b.set(v)
                b.get(v), b.i32(low), b.get(v), b.i32(low), b.op(more), b.op(0x1B)
        elif target in floats:
            is_signed, wide = src in vocab.SIGNED, source == "i64"
            to_double = target != "f32"
            b.op((0xB7 if to_double else 0xB2) + 2 * wide + (not is_signed))
            if target in ("f16", "bf16"):
                b.call(self.m.imported(f"{target}_round", [F64], [F32]))
        elif source == "i64" and target != "i64":
            b.op(0xA7), self.wrap(target)
        elif target == "i64" and source != "i64":
            b.op(0xAC if src in vocab.SIGNED else 0xAD)
        else:
            self.wrap(target)


def stmt_locals(stmt: anf.Stmt) -> tuple[int, ...]:
    """Every local that `stmt` itself reads or writes."""
    match stmt:
        case anf.ConstScalar(d) | anf.ConstBytes(d) | anf.ConstArc(d) | anf.InitBytes(d):
            found = (d,)
        case anf.Move(d, s) | anf.Convert(d, s) | anf.LoadTag(d, s) | anf.BorrowArc(d, s) | anf.SpanLen(d, s) | anf.SpanRaw(d, s) | anf.StoreArc(d, s) | anf.DropReuse(d, s):
            found = (s, d)
        case anf.Unary(d, _, s) | anf.Project(d, s, _) | anf.ArrayToSpan(d, s):
            found = (s, d)
        case anf.Retain(s) | anf.Drop(s) | anf.Return(s):
            found = (s,)
        case anf.Binary(d, _, x, y):
            found = (x, y, d)
        case anf.IndexLoad(d, s, i):
            found = (s, i, d)
        case anf.Assemble(d, _, fields):
            found = (*(x for _, x in fields), d)
        case anf.AllocArc(d, s, _, r):
            found = (s, r, d)
        case anf.SpanAlloc(d, n, f):
            found = (n, f, d)
        case anf.SpanSubspan(d, s, x, y) | anf.SpanSet(d, s, x, y):
            found = (s, x, y, d)
        case anf.Call(d, _, args) | anf.CallInto(dst=d, args=args):
            found = (*args, d)
        case anf.TailCall(_, args):
            found = args
        case anf.WriteArcHole(d, o, _, _, fields, _, r):
            found = (o, r, *(x for _, x in fields), d)
        case anf.If(c):
            found = (c,)
        case _:
            found = ()
    return tuple(x for x in found if x is not None)


def emit(program: anf.Program, *, self_loops: bool = True, atomic: bool = True) -> tuple[bytes, Module]:
    module = Module(program, self_loops, atomic)
    for kind in ("f16", "bf16"):
        module.imported(f"{kind}_of_bits", [I32], [F32])
        module.imported(f"{kind}_bits", [F32], [I32])
        module.imported(f"{kind}_round", [F64], [F32])
    return module.emit(), module
