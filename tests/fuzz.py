"""Random programs over texts, spans, lists and structs, each with what it must print.

Every expression is made together with its value, worked out here as the
language defines it, so a program is checked against no other compiler. Values
are shared, handed on, updated via COW `set`, sliced with `subspan`, taken
apart and rebuilt in every mix a few levels of nesting allow, which is where
a reference count is lost or taken twice.

    bazelisk run //tests:fuzz -- DIR SEED ROUNDS [COUNT] [--split]

writes ROUNDS programs of COUNT expressions from SEED on into DIR, each with
the .out file it must print, and `bazelisk test //tests/programs/...` runs
them when DIR is a directory there. With `--split`, each expression is a
program of its own, which names the one that prints something else, traps, or
leaves a block allocated.
"""

import os
import random
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from tests.helpers import main_program
from volute import formatter, source

__all__ = ["cases", "program", "program_of"]


#
# Public API
#


def program(seed: int, count: int) -> tuple[str, str, str]:
    """Declarations, `main`'s body and what it must print: `count` random
    expressions, each shown by a function of its own."""
    return program_of(cases(seed, count))


def cases(seed: int, count: int) -> list[Made[str]]:
    """Each expression that shows a text, and the text."""
    rng = random.Random(seed)
    return [case(rng) for _ in range(count)]


def program_of(made: list[Made[str]]) -> tuple[str, str, str]:
    defs = "\n".join(
        f"c{i} = lambda () {{IO}} => {source};" for i, (source, _) in enumerate(made)
    )
    calls = ";\n".join(f"c{i}()" for i in range(len(made)))
    expected = "".join(f"{text}\n" for _, text in made)
    return f"{DECLARATIONS}\n{defs}\n", f"(\n{calls}\n)", expected


# An expression's source, and its value.
type Made[V] = tuple[str, V]
type Span = tuple[str, ...]
type Struct = tuple[Span, str]


DECLARATIONS = """\
List = enum { Nil, Cons { head: Text, tail: Arc(List) } };

W = struct { n: i32, v: Span(Text), t: Text };

mk_fill = lambda (buf: Span(Text), i: usize, tag: i32) Span(Text) =>
  if (i >= span.len(buf))
    buf
  else
    mk_fill(span.set(buf, i, fmt("{}s{}", tag, i)), i + 1, tag);

mk = lambda (n: usize, tag: i32) Span(Text) => mk_fill(span.alloc(n, ""), 0, tag);

all = lambda (xs: Span(Text), i: usize, acc: Text) Text =>
  if (i == span.len(xs)) acc else all(xs, i + 1, text.concat(acc, xs[i]));

cat = lambda (a: Text, b: Text) Text => text.concat(a, b);

idt = lambda (a: Text) Text => a;

ids = lambda (a: Span(Text)) Span(Text) => a;

pick = lambda (c: bool, a: Span(Text), b: Span(Text)) Span(Text) => if (c) a else b;

pickt = lambda (c: bool, a: Text, b: Text) Text => if (c) b else a;

first = lambda (a: Span(Text)) Text => a[0];

eqt = lambda (a: Text, b: Text) bool => text.len(a) == text.len(b);

w = lambda (v: Span(Text), t: Text) W => W { n = 1, v = v, t = t };

wv = lambda (it: W) Span(Text) => it.v;

wt = lambda (it: W) Text => it.t;

sets = lambda (a: Span(Text), x: Text) Span(Text) => span.set(a, 0, x);

cons = lambda (h: Text, t: Arc(List)) Arc(List) =>
  arc.new(List.Cons { head = h, tail = t });

lcat = lambda (xs: Arc(List), acc: Text) Text =>
  match (arc.get(xs)) {
    List.Nil => acc,
    List.Cons { head, tail } => lcat(tail, text.concat(acc, head)),
  };

lmap = lambda (xs: Arc(List), x: Text) Arc(List) =>
  match (arc.get(xs)) {
    List.Nil => arc.new(List.Nil),
    List.Cons { head, tail } =>
      arc.new(List.Cons { head = text.concat(head, x), tail = lmap(tail, x) }),
  };

ltail = lambda (xs: Arc(List)) Arc(List) =>
  match (arc.get(xs)) {
    List.Nil => arc.new(List.Nil),
    List.Cons { head = _, tail } => tail,
  };
"""

# The variables every expression starts with.
BOUND = (
    't1 = fmt("a{}", 1); t2 = fmt("b{}", 2); '
    "s1 = mk(3, 1); s2 = mk(2, 2); "
    'l1 = cons(fmt("c{}", 3), cons(fmt("d{}", 4), arc.new(List.Nil))); '
    'w1 = w(mk(2, 3), fmt("w{}", 5)); '
)


def case(rng: random.Random) -> Made[str]:
    scope = Scope(
        rng,
        texts={"t1": "a1", "t2": "b2"},
        spans={"s1": numbered(3, 1), "s2": numbered(2, 2)},
        lists={"l1": ("c3", "d4")},
        structs={"w1": (numbered(2, 3), "w5")},
    )
    depth = rng.choice((2, 3, 3, 4))
    match rng.choice("TSL"):
        case "T":
            source, text = scope.text(depth)
        case "S":
            source, text = shown('all({}, 0, "")', scope.span(depth))
        case _:
            source, text = shown('lcat({}, "")', scope.cells(depth))
    return f"({BOUND}show({source}))", text


def numbered(count: int, tag: int) -> Span:
    """What `mk(count, tag)` is."""
    return tuple(f"{tag}s{i}" for i in range(count))


#
# Expressions and their values
#


@dataclass(frozen=True)
class Scope:
    """The variables an expression may mention, by their types, with their
    values. Each method answers a random expression of one type."""

    rng: random.Random
    texts: dict[str, str]
    spans: dict[str, Span]
    lists: dict[str, Span]
    structs: dict[str, Struct]
    named: list[int] = field(default_factory=lambda: [0])

    def text(self, depth: int) -> Made[str]:
        found = self.variable(self.texts, depth)
        if found is not None:
            return found
        if depth <= 0:
            return '"k"', "k"
        d = depth - 1
        forms: tuple[Callable[[], Made[str]], ...] = (
            lambda: joined("cat({}, {})", self.text(d), self.text(d)),
            lambda: wrapped("idt({})", self.text(d)),
            lambda: joined("text.concat({}, {})", self.text(d), self.text(d)),
            lambda: joined('fmt("{{}}{{}}", {}, {})', self.text(d), self.text(d)),
            lambda: element("first({})", self.span(d), 0),
            lambda: self.indexed(d),
            lambda: shown('all({}, 0, "")', self.span(d)),
            lambda: chosen(self.truth(d), self.text(d), self.text(d)),
            lambda: self.let("T", lambda inner: inner.text(d), d),
            lambda: self.let("S", lambda inner: inner.text(d), d),
            lambda: self.let("L", lambda inner: inner.text(d), d),
            lambda: text_of("wt({})", self.struct(d)),
            lambda: text_of("({}).t", self.struct(d)),
            lambda: self.list_joined(d),
            lambda: self.picked_text(d),
            lambda: self.match(lambda inner: inner.text(d), d),
            lambda: self.dup_self(d),
        )
        return self.rng.choice(forms)()

    def span(self, depth: int) -> Made[Span]:
        found = self.variable(self.spans, depth)
        if found is not None:
            return found
        if depth <= 0:
            return "mk(2, 9)", numbered(2, 9)
        d = depth - 1
        forms: tuple[Callable[[], Made[Span]], ...] = (
            lambda: wrapped("ids({})", self.span(d)),
            lambda: self.picked_span(d),
            lambda: chosen(self.truth(d), self.span(d), self.span(d)),
            lambda: self.let("S", lambda inner: inner.span(d), d),
            lambda: self.let("T", lambda inner: inner.span(d), d),
            lambda: first_two(self.span(d)),
            lambda: sliced_tail(self.span(d)),
            lambda: span_of("wv({})", self.struct(d)),
            lambda: span_of("({}).v", self.struct(d)),
            lambda: repeated(self.text(d)),
            lambda: array_span(self.text(d), self.text(d)),
            lambda: self.set_one(d),
            lambda: replaced("sets({}, {})", self.span(d), 0, self.text(d)),
            lambda: empty_then_joined(self.text(d)),
        )
        return self.rng.choice(forms)()

    def cells(self, depth: int) -> Made[Span]:
        found = self.variable(self.lists, depth)
        if found is not None:
            return found
        if depth <= 0:
            return "arc.new(List.Nil)", ()
        d = depth - 1
        cell = "arc.new(List.Cons {{ head = {}, tail = {} }})"
        forms: tuple[Callable[[], Made[Span]], ...] = (
            lambda: consed("cons({}, {})", self.text(d), self.cells(d)),
            lambda: consed(cell, self.text(d), self.cells(d)),
            lambda: each_joined(self.cells(d), self.text(d)),
            lambda: rest("ltail({})", self.cells(d)),
            lambda: chosen(self.truth(d), self.cells(d), self.cells(d)),
            lambda: self.match(lambda inner: inner.cells(d), d),
            lambda: self.let("L", lambda inner: inner.cells(d), d),
        )
        return self.rng.choice(forms)()

    def struct(self, depth: int) -> Made[Struct]:
        found = self.variable(self.structs, depth)
        if found is not None:
            return found
        if depth <= 0:
            return 'w(mk(2, 8), "q")', (numbered(2, 8), "q")
        d = depth - 1
        forms: tuple[Callable[[], Made[Struct]], ...] = (
            lambda: paired("w({}, {})", self.span(d), self.text(d)),
            lambda: paired("W {{ n = 1, v = {}, t = {} }}", self.span(d), self.text(d)),
            lambda: arc_struct(self.struct(d)),
            lambda: self.let("T", lambda inner: inner.struct(d), d),
        )
        return self.rng.choice(forms)()

    def truth(self, depth: int) -> Made[bool]:
        if depth <= 0:
            return "true", True
        d = depth - 1
        forms: tuple[Callable[[], Made[bool]], ...] = (
            lambda: same_length(self.text(d), self.text(d)),
            lambda: both(self.truth(d), self.truth(d)),
            lambda: either(self.truth(d), self.truth(d)),
            lambda: longer_than_two(self.span(d)),
            lambda: self.rng.choice((("true", True), ("false", False))),
        )
        return self.rng.choice(forms)()

    def variable[V](self, among: dict[str, V], depth: int) -> Made[V] | None:
        if among and (depth <= 0 or self.rng.random() < 0.3):
            name = self.rng.choice(sorted(among))
            return name, among[name]
        return None

    def fresh(self, prefix: str) -> str:
        self.named[0] += 1
        return f"{prefix}{self.named[0]}"

    def indexed(self, depth: int) -> Made[str]:
        index = self.rng.choice((0, 1))
        return element("({})[" + str(index) + "]", self.span(depth), index)

    def set_one(self, depth: int) -> Made[Span]:
        index = self.rng.choice((0, 1))
        form = "span.set({}, " + str(index) + ", {})"
        return replaced(form, self.span(depth), index, self.text(depth))

    def list_joined(self, depth: int) -> Made[str]:
        (cells, values), (start, text) = self.cells(depth), self.text(depth)
        return f"lcat({cells}, {start})", text + "".join(values)

    def picked_text(self, depth: int) -> Made[str]:
        truth, a, b = self.truth(depth), self.text(depth), self.text(depth)
        return f"pickt({truth[0]}, {a[0]}, {b[0]})", b[1] if truth[1] else a[1]

    def picked_span(self, depth: int) -> Made[Span]:
        truth, a, b = self.truth(depth), self.span(depth), self.span(depth)
        return f"pick({truth[0]}, {a[0]}, {b[0]})", a[1] if truth[1] else b[1]

    def let[R](
        self, bound: str, result: Callable[[Scope], Made[R]], depth: int
    ) -> Made[R]:
        """`(x = e; body)`, where `e` is a text, a span or a list."""
        name = self.fresh("x")
        match bound:
            case "T":
                source, text = self.text(depth)
                inner = replace(self, texts={**self.texts, name: text})
            case "S":
                source, span = self.span(depth)
                inner = replace(self, spans={**self.spans, name: span})
            case _:
                source, cells = self.cells(depth)
                inner = replace(self, lists={**self.lists, name: cells})
        body, answer = result(inner)
        return f"({name} = {source}; {body})", answer

    def match[R](self, result: Callable[[Scope], Made[R]], depth: int) -> Made[R]:
        """A match on a list, whose arm for a cell names its head and tail."""
        head, tail = self.fresh("h"), self.fresh("r")
        subject, cells = self.cells(depth)
        nil, empty = result(self)
        texts = {**self.texts, head: cells[0] if cells else ""}
        inner = replace(self, texts=texts, lists={**self.lists, tail: cells[1:]})
        cons, full = result(inner)
        arm = f"List.Cons {{ head = {head}, tail = {tail} }} => {cons}"
        source = f"match (arc.get({subject})) {{ List.Nil => {nil}, {arm} }}"
        return source, full if cells else empty

    def dup_self(self, depth: int) -> Made[str]:
        """Duplicate-operand call on the same freshly bound text local."""
        name = self.fresh("d")
        source, text = self.text(depth)
        return f"({name} = {source}; cat({name}, {name}))", text + text


def joined(form: str, a: Made[str], b: Made[str]) -> Made[str]:
    return form.format(a[0], b[0]), a[1] + b[1]


def wrapped[V](form: str, a: Made[V]) -> Made[V]:
    return form.format(a[0]), a[1]


def shown(form: str, cells: Made[Span]) -> Made[str]:
    return form.format(cells[0]), "".join(cells[1])


def element(form: str, span: Made[Span], index: int) -> Made[str]:
    return form.format(span[0]), span[1][index]


def span_of(form: str, struct: Made[Struct]) -> Made[Span]:
    return form.format(struct[0]), struct[1][0]


def text_of(form: str, struct: Made[Struct]) -> Made[str]:
    return form.format(struct[0]), struct[1][1]


def chosen[V](truth: Made[bool], then: Made[V], other: Made[V]) -> Made[V]:
    source = f"(if ({truth[0]}) {then[0]} else {other[0]})"
    return source, then[1] if truth[1] else other[1]


def first_two(span: Made[Span]) -> Made[Span]:
    return f"span.subspan({span[0]}, 0, 2)", span[1][:2]


def sliced_tail(span: Made[Span]) -> Made[Span]:
    """Slice at a non-zero offset (always >= 1 element so `span` stays non-empty)."""
    if len(span[1]) >= 2:
        return f"span.subspan({span[0]}, 1, {len(span[1]) - 1})", span[1][1:]
    return first_two(span)


def empty_then_joined(text: Made[str]) -> Made[Span]:
    """Exercise `span.empty()` and `text.join_span` while keeping span length >= 2."""
    return (
        f"array.span([text.join_span(span.empty()), {text[0]}])",
        ("", text[1]),
    )


def repeated(text: Made[str]) -> Made[Span]:
    return f"span.alloc(2, {text[0]})", (text[1], text[1])


def array_span(a: Made[str], b: Made[str]) -> Made[Span]:
    return f"array.span([{a[0]}, {b[0]}])", (a[1], b[1])


def arc_struct(struct: Made[Struct]) -> Made[Struct]:
    return f"arc.get(arc.new({struct[0]}))", struct[1]


def replaced(form: str, span: Made[Span], index: int, text: Made[str]) -> Made[Span]:
    values = span[1]
    changed = (*values[:index], text[1], *values[index + 1 :])
    return form.format(span[0], text[0]), changed


def consed(form: str, head: Made[str], tail: Made[Span]) -> Made[Span]:
    return form.format(head[0], tail[0]), (head[1], *tail[1])


def each_joined(cells: Made[Span], text: Made[str]) -> Made[Span]:
    source = f"lmap({cells[0]}, {text[0]})"
    return source, tuple(head + text[1] for head in cells[1])


def rest(form: str, cells: Made[Span]) -> Made[Span]:
    return form.format(cells[0]), cells[1][1:]


def paired(form: str, span: Made[Span], text: Made[str]) -> Made[Struct]:
    return form.format(span[0], text[0]), (span[1], text[1])


def same_length(a: Made[str], b: Made[str]) -> Made[bool]:
    return f"eqt({a[0]}, {b[0]})", len(a[1]) == len(b[1])


def both(a: Made[bool], b: Made[bool]) -> Made[bool]:
    return f"({a[0]} and {b[0]})", a[1] and b[1]


def either(a: Made[bool], b: Made[bool]) -> Made[bool]:
    return f"({a[0]} or {b[0]})", a[1] or b[1]


def longer_than_two(span: Made[Span]) -> Made[bool]:
    return f"(span.len({span[0]}) > 2)", len(span[1]) > 2


#
# Writing many
#


def main() -> None:
    split = "--split" in sys.argv
    directory, seed, rounds, *rest = (a for a in sys.argv[1:] if a != "--split")
    count = int(rest[0]) if rest else 40
    root = Path(os.environ.get("BUILD_WORKSPACE_DIRECTORY", ".")) / directory
    root.mkdir(parents=True, exist_ok=True)
    for at in range(int(seed), int(seed) + int(rounds)):
        made = cases(at, count)
        groups = [[one] for one in made] if split else [made]
        for index, group in enumerate(groups):
            name = f"{at:04d}_{index:02d}" if split else f"{at:04d}"
            write(root / name, *program_of(group))


def write(stem: Path, declarations: str, body: str, expected: str) -> None:
    path = stem.with_suffix(".volute")
    text = main_program(body, declarations)
    path.write_text(
        formatter.format_source(source.File(path, text)),
        encoding="utf-8",
        newline="\n",
    )
    stem.with_suffix(".out").write_text(expected, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
