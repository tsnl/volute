# The Volute Language

A reference for Volute's syntax, type system, memory model, and toolchain.

- [Bindings and values](#bindings-and-values)
- [Functions and function types](#functions-and-function-types)
- [Effects](#effects)
- [Structs and enums](#structs-and-enums)
- [Pattern matching, blocks, and control flow](#pattern-matching-blocks-and-control-flow)
- [Typeclasses and instances](#typeclasses-and-instances)
- [Static values and copies](#static-values-and-copies)
- [Memory model: Perceus RC, `Arc(T)`, `Span(T)`, and `Ptr(T)`](#memory-model-perceus-rc-arct-spant-and-ptrt)
- [Coroutines: `Task`, `Cont(T)`, and `await`](#coroutines-task-contt-and-await)
- [Primitives, arrays, spans, and text](#primitives-arrays-spans-and-text)
- [Grammar and operator precedence](#grammar-and-operator-precedence)
- [Externs and host interop](#externs-and-host-interop)
- [Modules, exports, and imports](#modules-exports-and-imports)
- [Compiler passes and runtime](#compiler-passes-and-runtime)

## Bindings and values

Volute is a pure functional, immutable, value-oriented language targeting 64-bit
native platforms (`x86_64` and `aarch64` on Linux, macOS, and Windows).

Everything is a value: a number, a function, a type, a typeclass. A file is a
list of bindings, and `name = value;` is the one binding form:

```volute
answer = 42;
double = λ (x: i32) i32 => x * 2;
Point = struct { x: i32, y: i32 };
Box = λ (T: Type) => struct { value: T };
```

`double` is a function. `Point` is a type. `Box` is a function from a type to a
type, so `Box(i32)` is a type, written as the call it is. No syntax is special
to types: `Arr(f32, 3)` is an array type and `Π (x: i32) i32` a function type.

A binding states no type. The value says what it is: a function by its
parameters and result type, a struct by `struct`, a value of a struct by the
type it names. Where a literal alone leaves its type open, the prelude's `the`
states it: `the(usize, 0)`.

A name has one binding in its module, and bindings may come in any order. A
top-level binding is worked out while compiling, so nothing in it has an
[effect](#effects). The program starts in the entry file's `main`, a function
of no arguments, whose result, if it gives one, is dropped.

## Functions and function types

`λ (x: T) T => x` is a function, and `Π (x: T) T` is the type of one. The
result type follows the parameters, with no colon, and a function may leave it
out to have it inferred from the body:

```volute
factorial = λ (n: i64) i64 => if (n <= 1) 1 else n * factorial(n - 1);
square = λ (x: f64) => x * x;
```

A function that calls itself states its result type, since its type must be
known from its first line.

A function may start with a **square pack**, whose arguments are never written
at a call. Each is inferred from the other arguments and their types, or, when
marked `impl`, found by [instance search](#typeclasses-and-instances):

```volute
identity = λ [T: Type] (value: T) T => value;
show = λ! [T: Type, impl d: Display(T)] (value: T) => print(fmt("{}\n", value));
```

`identity(3)` passes `i32` for `T`. After a square pack, a parenthesis opens
the round pack. `show` prints, so it is a `λ!`: a function with an
[effect](#effects).

A function with only a square pack is a value for each choice of its
arguments: it is applied wherever it is named, and worked out while compiling.
Where it gives a function, a call's arguments are what its square pack is
inferred from, so a value can be given before the types and instances that
depend on it:

```volute
scaled = λ (k: i32) => λ [T: Type, impl s: Scale(T, k)] => λ (it: T) i32 => s.scaled(it);

six = scaled(3)(2);
```

A function is a value like any other. It can be passed, returned, and stored,
and it holds the names it mentions:

```volute
make_adder = λ (n: i32) Π (x: i32) i32 => λ (x: i32) => x + n;
compose = λ [A: Type, B: Type, C: Type] (
  f: Π (a: A) B,
  g: Π (b: B) C,
) Π (a: A) C => λ (a: A) => g(f(a));
```

Where the expected type gives a parameter's type, a function may leave it out:
`sum_with(λ (x) => x * x, 4)`.

`x:f(a)` is `f(x, a)`, where `f` is the name of any function in scope:
`box:get()`, `shape:area()`. There are no methods, and no two functions share
a name.

A parameter named `_` is not bound.

## Effects

A function has an **effect** when a call of it does what its result does not
show: it prints, reads a clock, or changes something the host holds. Such a
function says so on its first line. `λ!` is a function with an effect, and
`Π!` is the type of one:

```volute
print = extern Π! (text: Text) unit from "volute_runtime__print_utf8";

greet = λ! (name: Text) => print(fmt("hello, {}\n", name));

each = λ! (names: Span(Text), index: usize, f: Π! (name: Text) unit) unit =>
  if (index >= span.len(names))
    ()
  else (
    f(names[index]);
    each(names, index + 1, f)
  );
```

A `λ` has none. What it gives depends on its arguments alone, so a call of it
may run while compiling, or be made twice or not at all, and nothing but time
tells.

- A `λ` calls no function that has an effect: not an extern, not a function
  it is handed, as `f` above, and not a function of an instance. It does not
  `await`. A call that breaks this is an error where it is written, which
  says to write the function `λ!`.
- The effect is in the type, not in the name: `Π (x: i32) i32` and
  `Π! (x: i32) i32` are two types. A typeclass says which its functions are,
  for every instance.
- A function with no effect goes where one that may have one is wanted: as an
  argument, in a field, as a result. `each(names, 0, quiet)` takes a `quiet`
  that is a `Π (name: Text) unit`. The other way is an error, and so is one
  type that holds a `Π` where one that holds a `Π!` is wanted.
- An effect happens while the program runs. Nothing that is worked out while
  compiling has one: a top-level binding, what a type mentions, a function
  with only a square pack, and a function that gives a type.
- Making a function is not calling it. A `λ` may make a `λ!`, hold one in a
  struct, and pass one on:

  ```volute
  logger = λ (prefix: Text) Π! (line: Text) unit => λ! (line: Text) => print(fmt("{}: {}\n", prefix, line));
  ```

- A `λ!` need not have an effect, and a program's `main` may be either.
- An extern is what its type says, and the compiler trusts that as it trusts
  the rest of the type: `extern Π` is a promise that the host's function has
  no effect.

### `trust`

Some functions have no effect that their caller could see, and are written
with ones that do: a sum worked out on the GPU, a table filled in place.
`trust(action)` calls `action`, a `Π! () T`, where no effect is allowed, and
gives its `T`:

```volute
squares = λ (gpu: Gpu, values: Span(f32)) Span(f32) => trust(
  λ! () => (
    target = buffer(gpu, span.len(values));
    run(gpu, square_kernel, upload(gpu, values), target);
    download(gpu, target)
  ),
);
```

It is a promise the compiler does not check: only the result tells a run of
`action` from no run, or from two. Here the buffers are made inside and never
seen outside, and the same values always give the same squares. An `action`
that is written at the call, as this one is, costs nothing: its body is the
call. What is taken on trust does not run while compiling.

## Structs and enums

Structs, enums, and fixed arrays are value types laid out with natural C11
alignment. A type that contains itself directly has infinite size and is
rejected: a type holds itself, or two types each other, through an `Arc(T)`.
Zero-sized types—`unit`, empty
structs, or arrays of zero-sized elements—are erased from storage and ABI
signatures, though expressions that produce them still run.

`struct { … }` is a type with named fields, and a value of it names its type
and gives each field:

```volute
Vec2 = struct { x: f32, y: f32 };
Marker = struct {};

origin = Vec2 { x = 0.0, y = 0.0 };
```

There are no tuples and no anonymous records.

`enum { … }` lists cases, each optionally holding named fields. A case is
always written with its enum, in expressions and in patterns:

```volute
Shape = enum {
  Circle { radius: f32 },
  Rect { width: f32, height: f32 },
  Empty,
};

unit_circle = Shape.Circle { radius = 1.0 };
nothing = Shape.Empty;
```

A type that takes arguments is a function, so its cases carry them:
`Option(i32).Some { value = 1 }`, `Option(i32).None`. A local name shortens
that: `Maybe = Option(i32);`.

`struct` and `enum` are expressions. Each makes the same type whenever it is
evaluated with the same values for the outer names it mentions, so `Box(i32)`
is one type wherever it is written. A parameter that the type never mentions
makes no new type: `Id = λ (T: Type) => struct { raw: u64 }` gives one type for
every `T`. A field that mentions it tells them apart, and one that takes no
room costs nothing: `tag: Arr(T, 0)` for a type, or for a number `k` an array
of `k` units, `tag: Arr(unit, k)`, which `array.fill(k, ())` makes. The same
holds for a typeclass, which is a struct: `Scale(T, 3)` and `Scale(T, 7)` are
two typeclasses only if a field of `Scale` mentions the number.

## Pattern matching, blocks, and control flow

### `match`

`match (value) { pattern => result, … }` tests literals, enum cases
(`List(i64).Cons { head, tail }`), and struct fields (`Point { x, y = 0 }`). In
a pattern a bare name binds, `_` matches anything, `field` alone binds the
field to its own name, and `field = pattern` tests it. A field left out is
ignored, so `Shape.Circle` matches any circle. Matches must be exhaustive, and
any arm made unreachable by earlier arms is an error.

```volute
area = λ (shape: Shape) f32 => match (shape) {
  Shape.Circle { radius } => 3.14159 * radius * radius,
  Shape.Rect { width, height } => width * height,
  Shape.Empty => 0.0,
};
```

### Blocks

Parentheses make a block. Bindings and expressions run in order, each ended by
`;`, and the block's value is its last expression. A block that ends in `;`,
like the empty pair `()`, is the unit value:

```volute
main = λ! () => (
  point = Point { x = 2, y = 3 };
  print(fmt("{}\n", point.x + point.y));
  point.x * point.y
);
```

A local binding sees the bindings before it, and may reuse a name. An
expression followed by `;` runs and its value is dropped at once.

### `if`, tail recursion, and `never`

`if (cond) a else b` is an expression and always has its `else`.

Volute has no loops; iteration is written with tail recursion. All internal
Volute functions use LLVM's `tailcc` calling convention, and calls in tail
position (including through `if`/`match` arms and across mutually recursive
functions of different arities) are promoted to `musttail call tailcc`, which
LLVM compiles to a jump or refuses to compile, for guaranteed O(1)-stack
execution even at `-O0`:

```volute
sum_up_to = λ (n: i64, total: i64) i64 => if (n == 0) total else sum_up_to(n - 1, total + n);
```

`never` is the type of an expression that does not return, such as `trap()`.
It stands wherever any type is expected.

## Typeclasses and instances

A typeclass is a function from a type to a struct of functions, and an
instance is a value of that struct. Both are ordinary values; `impl` is the
only word they add.

```volute
Shape = λ (T: Type) => struct { area: Π (it: T) f64, name: Π (it: T) Text };
Square = struct { side: f64 };

impl _ = Shape(Square) {
  area = λ (it) => it.side * it.side,
  name = λ (_) => "square",
};

describe = λ [T: Type, impl s: Shape(T)] (shape: T) Text => fmt(
  "{}: {}",
  s.name(shape),
  s.area(shape),
);
```

- `impl` in front of a binding offers its value to instance search. `impl _ =`
  makes an anonymous instance and `impl name =` a named one.
- `impl` in front of a square parameter asks search to fill it: `describe`
  receives the `Shape(T)` that search finds, and calls its functions as
  `s.area(shape)`. Two typeclasses may share a field name.
- An instance for many types is a function with only a square pack, which
  search applies:

  ```volute
  Box = λ (T: Type) => struct { value: T };

  impl _ = λ [T: Type, impl s: Shape(T)] => Shape(Box(T)) {
    area = λ (it) => s.area(it.value),
    name = λ (it) => s.name(it.value),
  };
  ```

- A field marked `impl` holds another instance, which is how one typeclass
  builds on another. Search looks inside it, and fills it when a construction
  leaves it out:

  ```volute
  Ord = λ (T: Type) => struct { impl eq: Eq(T), lt: Π (a: T, b: T) bool };

  impl _ = Ord(Score) { lt = λ (a, b) => a.value < b.value };
  ```

  Wherever an `Ord(T)` parameter is in reach of search, its `eq` is too. An
  instance binding offers the instances it holds in the `impl` fields it
  writes. A field it leaves out is filled where it is written, by an instance
  found without it: the `Ord(Score)` above needs an `Eq(Score)` of its own.

### Typeclasses over type functions

A typeclass may take a function from a type to a type, such as `Box` or
`Option`, and its functions may have square packs of their own:

```volute
Functor = λ (F: Π (A: Type) Type) => struct {
  map: Π [A: Type, B: Type] (xs: F(A), f: Π (a: A) B) F(B),
};

impl _ = Functor(Box) {
  map = λ [A: Type, B: Type] (xs, f) => Box(B) { value = f(xs.value) },
};

map = λ [
  F: Π (A: Type) Type,
  A: Type,
  B: Type,
  impl functor: Functor(F),
] (xs: F(A), f: Π (a: A) B) F(B) => functor.map(xs, f);
```

`F` is inferred from an argument: `Box(i32)` is `Box` applied to `i32`, the
function that made the type and its last pack of arguments. A type of two
arguments takes them one at a time to be used this way:
`Either = λ (E: Type) => λ (A: Type) => enum { … }` makes `Either(Text)(i32)`
the function `Either(Text)` applied to `i32`.

### Where an instance is found

Search takes the nearest instance that fits, and it is an error when two at
the same distance do:

1. `impl` parameters and local `impl` bindings in scope, innermost first.
2. Named instances whose name is in scope in the module.
3. Anonymous instances, from every module.

Within one of these, an instance itself comes before one that another
instance holds in an `impl` field.

An anonymous instance must be written in the module of its typeclass or of a
type it is for, so no two modules can offer the same one. A named instance may
be written anywhere, and is found only where its name is in scope.

### Operators, equality, and `derive`

An operator on two operands of one number type, or on `bool`, is a single
instruction. On any other operands it calls the function of a prelude
typeclass, for the instance that the operand types select:

- `+`, `-`, `*`, `/`, `%`, `&`, `|`, `^`, `<<`, `>>` are `Add.add`, `Sub.sub`,
  `Mul.mul`, `Div.div`, `Rem.rem`, `BitAnd.bit_and`, `BitOr.bit_or`,
  `BitXor.bit_xor`, `Shl.shl`, and `Shr.shr`. Each typeclass takes the left
  type, the right type and the result type, so `Mul(Vec2, f32, Vec2)` and
  `Mul(f32, Vec2, Vec2)` are both instances.
- Unary `-`, `!`, `~` are `Neg.neg`, `Not.not`, and `BitNot.bit_not`, which
  take the operand type and the result type.
- `==` is `Eq.eq`, and `!=` is its opposite. Nothing compares by identity.
- `<` is `Ord.lt`. `a > b` is `b < a`, and `a <= b` and `a >= b` also hold
  where `a == b` does.
- `c[key]` is `Index.index`, for an instance of `Index(C, K, O)`.

The compiler supplies these instances for the number types and `bool`, so
generic code can ask for them: `λ [T: Type, impl a: Add(T, T, T)] …`. The
prelude adds `Eq` for `unit`, `Text`, and arrays, spans and `Arc`s of what has
an `Eq`.

An instance may settle a type that no argument does. With only
`Mul(Vec2, f32, Vec2)` and `Mul(Vec2, Vec2, f32)` for a `Vec2` on the left,
`v * 2.0` takes the first, which makes `2.0` an `f32`, and the result a `Vec2`.

`derive(Eq)` in front of a binding of a struct or enum writes its `Eq`
instance from the fields, or the case and then its fields. For a type that
takes arguments, the instance asks for an `Eq` of each `Type` argument.

```volute
derive(Eq)
Pair = λ (A: Type, B: Type) => struct { first: A, second: B };
```

## Static values and copies

A type may mention values: `Arr(f32, 3)`, `Buf(i32, n)`. A value that a type
mentions is **static**: it is known while compiling. A parameter is static
when it is in a square pack, when its type is one that exists only while
compiling (`Type`, or a function that itself needs a static argument), when
the function's result is such a type, or when any type in the function
mentions it:

```volute
Buf = λ (T: Type, n: usize) => struct { data: Arr(T, n) };

size = λ [T: Type, n: usize] (buf: Buf(T, n)) usize => n;
ones = λ (n: usize) Arr(i32, n) => array.fill(n, 1);
```

`ones` takes `n` in its round pack, and `n` is static because the result type
mentions it. An argument for a static parameter must itself be worked out
while compiling: from literals, operators, static names, and calls. A value
that only the running program knows, such as one the host returns, cannot be
in a type.

A function is compiled once for each combination of static arguments it is
called with. Each such **copy** knows its static values, so `ones(5)` and
`ones(7)` are two functions. Inside a copy:

- A call whose result is a type runs while compiling: `Box(i32)`,
  `Nest(n - 1)`.
- Any other call stays a call, to the copy for its own static arguments, even
  when every argument is known.
- An operator on known numbers is worked out as the running program would
  work it out, so integer arithmetic wraps there too, and an `if` or `match`
  on a known value keeps only the arm taken. A function can therefore recurse
  on a static number and end:

  ```volute
  Nest = λ (n: usize) Type => if (n == 0) i32 else Box(Nest(n - 1));

  nest = λ (n: usize, seed: i32) Nest(n) =>
    if (n == 0)
      seed
    else Box(Nest(n - 1)) {
      value = nest(n - 1, seed),
    };
  ```

A function is checked once, where it is written, against its parameters as
unknowns. Comparing two types then has three answers: the same, different, or
stuck on a static value that is not known yet. `Arr(i32, n)` against
`Span(i32)` is different, and an error where the function is written.
`Arr(i32, n + n)` against `Arr(i32, 2 * n)` is stuck: the comparison is kept
with the function and asked again in each copy, where both sides are numbers.
One that fails is reported for the values of that copy. A type parameter is
never stuck: `T` is the same as `T` and different from every other type, so
generic code is held to what its `impl` parameters give it.

In a function that calls itself, a parameter is static only when the first
line shows it: by a later parameter's type or by the result type.

## Memory model: Perceus RC, `Arc(T)`, `Span(T)`, and `Ptr(T)`

### Built-in reference types

| Type | Layout | Construction / operations |
| --- | --- | --- |
| `Arc(T)` | 1-word (8-byte) stb-style pointer directly to `T` (`rc` at `ptr - 8`, alloc base at `ptr - max(8, align_of(T))`) | `arc.new(v)` allocates; `arc.get(a)` reads `T` |
| `Span(T)` | 3-word (24-byte) `{ data, len, box }` where `box` points to `ArrayBuf(T)` (`backing_len` at `box - 16`, `rc` at `box - 8`) or `null` for static literals | `array.span(xs)`, `span.alloc(len, fill)`, `s[i]`, `span.len(s)`, `span.subspan(s, start, len)`, `span.set(s, i, v)` (COW), `span.raw(s)` |
| `Ptr(T)` | 1-word (8-byte) opaque raw FFI pointer | Returned by `span.raw(s)`; passed directly to an extern (no dereference or pointer arithmetic in Volute) |

A function value is an `Arc` of the names it holds, or static data when it
holds none.

### Perceus ownership

The compiler inserts exact Perceus reference counting (`volute/perceus.py`) and
statically verifies balanced ownership on every control-flow path before code
generation:

- **Move-by-default**: a local's last use moves ownership without touching the
  reference count; an earlier use takes a reference of its own first
  (`Retain`).
- **Eager drops**: dead owned locals are dropped immediately on branch entry
  and before calls (not deferred to lexical scope exit). Backing `Span(T)`
  locals of `Ptr(T)` values from `span.raw` are kept alive across uses of
  the raw pointer.
- **Copy-on-write `span.set`**: when `box != null` and `rc == 1`,
  `span.set(s, i, v)` drops the replaced element and updates `data[i]` in place
  in O(1); when shared or static, it allocates a fresh tightly sized buffer.
- **Constant-stack drops**: static `volute_drop_arc_<id>` helpers free the
  current box *before* tail-calling (`musttail call tailcc`) the drop helper of a
  trailing `Arc(U)` field, so arbitrarily deep self- and mutually-recursive
  structures drop in O(1) stack space at `-O0`.
- **No destructors**: a value's death frees memory and runs no Volute code,
  so nothing a program computes depends on when or how often the compiler
  copies and drops. A resource that needs cleanup is a host handle
  (`extern struct`): the runtime calls its `release` once, when the last
  reference dies.
- **Leak detection**: the native runtime tracks all heap allocations and reports
  any leaks on exit (returning exit code 2 from standalone executables if any
  blocks remain live).

Reference counts are not atomic: a program runs on one thread.

The compiler removes counting and allocation where the program cannot tell:

- **Borrowed parameters**: a parameter that a function only reads is passed
  without handing over ownership, and the caller drops it, unless that would
  cost the function a tail call or an in-place reuse.
- **Reading in place**: `arc.get(a).field` and `match (arc.get(a)) { … }` read
  the payload where it is, so only the fields a program takes are copied and
  counted.
- **In-place reuse**: when an `Arc(T)` that nothing else holds dies, the next
  `arc.new` of a box of the same size in that function takes over its
  allocation.
- **Tail recursion modulo cons**: a function that answers
  `arc.new(Node { …, rest = recurse(…) })`, as `map` over a list does,
  runs in O(1) stack: the box is allocated first and the callee fills the
  field in.
- **One-word `Option`**: an enum of one empty case and one case holding a
  single `Arc(T)`, host handle or `Cont(T)` is a nullable pointer.
- **Static constants**: `arc.new` of a compile-time constant with no heap
  reference inside is static data, never counted or freed.

## Coroutines: `Task`, `Cont(T)`, and `await`

A task is a stackful coroutine: code that runs on a stack of its own and can
suspend from any depth of calls. `task.start(body, stack_size)` makes a task
from a function of no arguments, and `task.run(t)` runs it until it finishes or
suspends:

```volute
add_one = λ! (x: i32, k: Cont(i32)) => cont.resume(k, x + 1);

work = λ! (seed: i32) => (
  v = await add_one(seed);
  print(fmt("{}\n", v))
);

main = λ! () => task.run(task.start(λ! () => work(5), task.default_stack_size));
```

Starting, running and resuming a task each have an [effect](#effects), as
`await` does, since a task is used once: `task.start`, `task.run`,
`cont.resume` and `cont.bind` are `Π!`, and a function that awaits is a `λ!`.

`await f(args...)` suspends the running task and calls `f(args..., k)`, where
`k: Cont(T)` is the task's continuation. `f` is a function whose last parameter
is a `Cont(T)` and whose result is unit, and the `await` expression has type
`T`. `f` runs on the stack of whoever ran the task: the main program, or
another task, in which case `f` may itself `await`.

A continuation is used once:

- `cont.resume(k, value)` resumes the task with `value` as the result of its
  `await`.
- `cont.bind(k, value)` answers a `Task` that does the same when it is run.
- Dropping a continuation, or the task `bind` made of it, without resuming
  cancels the suspended task: its stack is unwound, dropping every value it
  still owns, and released.

Inside an `await` callee, `resume` and `run` queue their task, which runs once
the callee returns, so two tasks hand control back and forth in constant
stack. Anywhere else they run it at once, nested on the current stack, until
it finishes or suspends again.

Resuming or binding a continuation a second time aborts the program, as do
running a task a second time and an `await` outside any task. An extern cannot
take or return a `Cont(T)`.

A task's stack is `stack_size` bytes, at least 64 KiB and rounded up to whole
pages, above a guard page, so running off its end faults. The size is fixed
when the task starts; `task.default_stack_size` is 256 KiB. Tasks are
cooperative and run on the thread that resumes them.

## Primitives, arrays, spans, and text

### Primitives and conversions

| Category | Types |
| --- | --- |
| Signed integers | `i8`, `i16`, `i32`, `i64` |
| Unsigned integers | `u8`, `u16`, `u32`, `u64`, `usize` (64-bit) |
| Floating-point | `f32`, `f64` |
| Other | `bool`, `unit`, `never`, `Type` |

Literals default to `i32` and `f64` unless standing where a type is expected—a
return expression, an argument, a field, the other operand of a binary
operator, or inside a unary or binary expression that stands in such a place
(`the(f32, 1.0 / 3.0)` makes both literals `f32`). The type a call must have
counts too: in `Option(Arc(i64)).Some { value = arc.new(10) }` the `10` is an
`i64`. A leading sign is part of the literal, so `-128` fits `i8`.

Integer `+`, `-`, and `*` wrap modulo bit width. `/` and `%` round toward zero
and trap on a zero divisor or `MIN / -1`. Shift counts (`<<`, `>>`) are taken
modulo the type's width. Unary `-` applies to signed integers and floats; `~` to
integers; `!` to `bool`. Apply a number type to convert explicitly
(`i64(n)`): float-to-int truncates toward zero and saturates; narrowing
integers drop high bits.

### Arrays and spans

`Arr(T, n)` is a fixed-length array whose count `n`, a static `usize`, is part
of the type. `[a, b, c]` is an array of its elements, `xs[i]` reads one and
traps past the end, `array.len(xs)` is `n`, and `array.fill(n, value)` is `n`
copies of `value`.

`Span(T)` is a bounds-checked 3-word slice over an array buffer
(`array.span(xs)` copies the array into an `ArrayBuf(T)`, `span.alloc(count,
fill)` allocates a runtime-sized buffer initialized from `fill`,
`span.subspan(s, start, count)` creates an O(1) zero-copy sub-slice trapping on
overflow or out-of-bounds, `span.set(s, index, value)` returns an updated span
with O(1) in-place update when uniquely owned and COW when shared, and
`span.len(s)` returns its `usize` length). Spans compare by element with `==`;
compare arrays via `array.span(a) == array.span(b)`.

An array is held inline, like a struct: binding, passing or returning one
copies all of it, and a call passes it one machine word at a time, which slows
a build once an array holds thousands of elements. Data that large belongs in a
`Span(T)`.

### Text and formatting

`Text` (defined in `volute/lib/prelude/text.volute`) is an immutable UTF-8
wrapper over `Span(u8)`. String literals live in static data with zero heap
allocation (`box = null`). `text.len(t)` and `text.byte(t, i)` inspect bytes
without copying, `text.concat(a, b)` joins two texts, and
`text.join([a, b, c])` joins an array of them with one allocation. Valid
escapes are `\n`, `\r`, `\t`, `\0`, `\\`, `\"`, and `\u{1F41A}` for Unicode
scalar values.

`fmt("first {}, total {}\n", first, total)` requires a string literal format
(`{{` and `}}` escape braces), checks argument count at compile time, formats
values via `Display.display` (which numbers have through C11 `snprintf`, as
do `bool`, `Text`, and `Arc(T)` of a type that has it), and joins the pieces
with `text.join`.

`include_str("shader.wgsl")` reads a UTF-8 file relative to the including source
file at compile time and embeds its contents as a static `Text` value with zero
heap allocation. `include_bytes("kernel.spv")` embeds any file, as it is, as a
static `Span(u8)`.

## Grammar and operator precedence

Volute's grammar is conflict-free LR(1) structured as a precedence ladder (like
ANSI C's yacc grammar; see `doc/c-grammar/`). Binary operators are
left-associative:

| Tier | Operators | Notes |
| --- | --- | --- |
| 1 (tightest) | `.`, `:`, `[]`, `()`, `{}` | Fields, calls, indexing and construction |
| 2 | `-`, `!`, `~`, `await` | Unary prefix (`await` applies to a call) |
| 3 | `*`, `/`, `%` | Multiplicative |
| 4 | `+`, `-` | Additive |
| 5 | `<<`, `>>` | Bitwise shift |
| 6 | `&` | Bitwise AND (tighter than comparison: `x & 1 == 0`) |
| 7 | `^` | Bitwise XOR |
| 8 | `\|` | Bitwise OR (`a \| b == c`) |
| 9 | `<`, `<=`, `>`, `>=` | Relational |
| 10 | `==`, `!=` | Equality |
| 11 | `and` | Short-circuiting logical AND |
| 12 | `or` | Short-circuiting logical OR |

A function, a function type, an `if` and an extern run as far right as they
can, so none is an operand of an operator without parentheses. The condition
of an `if` and the subject of a `match` are in parentheses, since
`match x { … }` would read as a construction of `x`. A name holds a letter;
`_` alone is a hole. A comment runs from `#` to the end of its line.

## Externs and host interop

Use prefix `cfg(...)` attributes before a top-level binding or an `import`
group to select it for a build. `os` (`linux`, `macos`, or `windows`) and
`arch` (`x86_64` or `aarch64`; macOS is `aarch64` only) are derived from the
Bazel platform a program is built for (or from `volute compile --target
<triple>`, defaulting to the host machine's 64-bit triple). Comma-separated
predicates (and multiple stacked `cfg(...)` attributes) must all match. A name
may be bound once for each build:

```volute
cfg(os = linux)
now = extern Π! () f64 from "linux_now";

cfg(os = macos)
now = extern Π! () f64 from "macos_now";
```

The parser parses every alternative, and elaboration validates every
`cfg(...)` predicate before filtering and dropping modules unreachable through
active imports.

`extern <function type> from "<symbol>"` is a function that the host supplies:

```volute
print = extern Π! (text: Text) unit from "volute_runtime__print_utf8";
sqrt = extern Π (x: f32) f32 from "sqrtf";
```

An extern has no square pack, and the compiler trusts its type, with what it
says of the function's [effect](#effects): `print` has one, and `sqrt` is
promised to have none. Either runs only in the program, never while compiling.

Aggregate parameters are passed to C as `const` pointers (`const VoluteSpan *`
for `Span(T)`/`Text`, and for a struct a pointer to a C struct of the same
fields in order); `Ptr(T)` passes as `void *`; `VoluteHostRef` returns are
bridged via thin generated C wrappers in `<entry>_ffi.c`. An aggregate result
is written through a pointer that C takes first: a span in it is one that
`volute_alloc_span` made, and a handle in it one that `volute_host_ref` made.
For tagged unions, see [results and options in C](#results-and-options-in-c).
The Vulkan bridge returns a `Result` and the Volute wrapper adds the command
name to failures to form a `vulkan.Outcome`.

The C that defines an extern is not named in Volute. Bazel builds it: a
`cc_library` in the `deps` of the program's `volute_binary`, or of a
`volute_library` it imports, is compiled and linked into the program, and
`select()` chooses one for a platform. Its C can include `volute_runtime.h`
from the `//volute/runtime` target.

Compiler-supplied intrinsics use the parallel `intrinsic <function type> from
"<name>"` form (allowed only in the standard library namespaces `prelude` and
`std`), which may have a square pack and binds to built-in compiler lowering
rather than a host import.

Opaque host handles—represented in the C ABI as `VoluteHostRef` (`{ void *value; void (*release)(void *); }`) with stb-style Perceus lifetime tracking—are
made by `extern struct`: `GpuBuffer = extern struct;`. They have no fields,
cannot be constructed in Volute, and pass their `void *` handle directly
across extern calls. A handle held in a struct or a span that C is passed is
the address of its `VoluteHostRef`. An enum of one empty case and one case holding a handle,
such as `Option(GpuBuffer)`, bridges to a nullable `void *` in parameters and
a nullable `VoluteHostRef` in results.

### Results and options in C

The prelude defines `Result(T, E)` as
`enum { Ok { value: T }, Err { error: E } }`. To exchange it with C, include
`volute_runtime.h` and give the concrete representation a name.

```c
typedef VOLUTE_RESULT(uint64_t, int32_t) Number;

void increment(Number *out, const Number *input) {
    if (input->tag == VOLUTE_OK) {
        *out = (Number){ .ok = { VOLUTE_OK, input->ok.value + 1 } };
    } else {
        *out = (Number){ .err = { VOLUTE_ERR, input->err.error } };
    }
}
```

```volute
Number = Result(u64, i32);
increment = extern Π (input: Number) Number from "increment";
```

The ABI uses a `uint32_t` tag at byte zero. Each case lays out its fields
in declaration order starting immediately after the tag, padding each field
to its own alignment. The whole value has the largest case alignment and
the largest case size rounded up to that alignment. In `Number`, the value
starts at byte 8 and the error at byte 4. Read only the active case.

| Volute | C11 representation | Tags |
| --- | --- | --- |
| `Result(T, E)` | `VOLUTE_RESULT(T, E)` with `.ok.value` or `.err.error` | `VOLUTE_OK` (0), `VOLUTE_ERR` (1) |
| `Result(unit, E)` | `VOLUTE_RESULT_UNIT(E)` with `.error` on failure | same |
| `Option(T)` | `VOLUTE_OPTION(T)` with `.value` when present | `VOLUTE_NONE` (0), `VOLUTE_SOME` (1) |

Supply C types for nonempty payloads, such as `VoluteSpan` for `Text` and
`VoluteHostRef *` for a handle inside an aggregate. Zero-size fields take
no storage. The [one-word optimization](#perceus-ownership) still applies
to an empty case paired with a single non-null reference. In particular,
`Option(Handle)` uses the nullable handle convention above. The macros cover
tagged values only.

C borrows its arguments for the duration of the call. A value it returns
transfers ownership. Use `volute_host_ref(value, release)` to put a new
owned handle in a result or span. Its `value` must be non-null. The runtime
calls `release` once at the last use. Copying a borrowed pointer or span from
an input into a result would leave two owners of one reference.

### Calling Volute from C

`volute_cc_library(name = "answer", src = "answer.volute")` in
`//bazel:defs.bzl` builds a library for a C caller that supplies its own
`main`. It exports one function of no arguments as `volute_main`. Choose
the Volute binding with `entry` (default `main`). Link one such library per
program. The generated `answer_volute.h` declares the entry and the storage
for an aggregate result. For a return type of `Result(Text, i32)` a caller
can use the following code.

```c
typedef VOLUTE_RESULT(VoluteSpan, int32_t) Answer;
_Static_assert(sizeof(Answer) == sizeof(volute_main_result), "check the result type");

volute_main_result storage;
volute_main(&storage);
Answer answer;
memcpy(&answer, storage.bytes, sizeof answer);
if (answer.tag == VOLUTE_OK) {
    volute_runtime__print_utf8(&answer.ok.value);
}
volute_main_result_drop(&storage);
```

The copy borrows the result until the caller drops the original once. The
generated drop function uses the compiler's knowledge of the active case
and its nested owned values. For a reference returned as a scalar, pass the
returned pointer itself to the drop function. See the [C and Volute
round trip](../tests/abi/result.c) for a complete example.

## Modules, exports, and imports

Each `.volute` file is a module:

- **Library modules** live under `src/` relative to the current working
  directory (the workspace root, under Bazel), named by path without
  `.volute`: `src/geo/points.volute` is `geo.points`, and `src/geo.volute` is
  `geo` (with submodules under `src/geo/`). Under Bazel, a `volute_library`
  lists each module, and the libraries it imports in its `deps`.
- **Entry-point scripts** (such as `examples/*.volute` or `app/*.volute`) are
  the `src` of a `volute_binary`, or passed by path to `volute compile`, and
  cannot be imported.
- **Standard library namespaces** (`prelude`, `std`, and their submodules) are
  reserved and loaded from `volute/lib/`. The prelude
  (`volute/lib/prelude.volute`) is imported automatically by every module.

A file begins with an optional `export` list (which may re-export imported
names), an optional `import` block, and then its bindings:

```volute
export { Point, area }
import {
  geo.shapes { Circle, area }
  geo.units
}
```

An import group with names brings those names in. A module written alone is
brought in under its last name, and what it exports is reached through it:
`units.meters(3.0)`. A module's own bindings and imports come before the
prelude's names, so a module may bind a name that the prelude also has.

The prelude gives every module:

- the types `Option`, `Result`, `Text` and `Task`;
- `the`, `trap` and `trust`;
- the typeclasses `Eq`, `Ord`, `Display`, `Index`, and those of the operators
  (`Add`, `Sub`, `Mul`, `Div`, `Rem`, `Neg`, `Not`, `BitNot`, `BitAnd`,
  `BitOr`, `BitXor`, `Shl`, `Shr`);
- the modules `arc`, `array`, `cont`, `span`, `task` and `text`, whose
  functions are written `arc.new(v)`, `span.len(s)`, `task.run(t)`. `x:f(a)`
  takes a plain name, so to write `s:len()` or chain `s:set(0, a):set(1, b)`,
  import the names: `import { prelude.span { len, set } }`.

`bool`, the number types, `unit`, `never`, `Type`, `Arr`, `Arc`, `Span`, `Ptr`
and `Cont` are built in. A module does not bind one of their names; a
parameter or a local binding may take one, as it may take any outer name.

## Compiler passes and runtime

### Compiler pipeline

- `volute/parser.py` — parses a module graph (including the prelude) from
  Tree-sitter parse trees into the syntax tree `ast.Program` (`volute/ast.py`),
  writing blocks as nested bindings, `x:f(a)` as a call, and each `derive` as
  the instance it stands for.
- `volute/formatter.py` — formats `.volute` source directly from Tree-sitter
  CSTs, preserving comments and magic trailing commas without polluting `ast.py`.
- `volute/core.py` — core terms and values, and the evaluator that the next
  two passes run: normalization by evaluation, where a call unfolds, a binding
  substitutes, and an unknown is carried along. Comparing two values answers
  the same, different, or stuck.
- `volute/elaborator.py` — elaborates `ast.Program -> core.Program`: resolves
  names, infers square arguments, searches for instances, compiles patterns to
  decision trees, and checks each binding once, evaluating types as it goes.
  It marks what is static, marks each call that has an effect and holds a
  function to the effect it states, and leaves each stuck comparison in the
  term.
- `volute/tir.py` — writes one closed function for each copy
  (`core.Program -> tir.Program`): static code runs, and the rest is written
  down as a typed expression with every type closed. A function passed as a
  value becomes a case of an enum, one enum for each function type, and a call
  of such a value a match on the case. An effect leaves nothing here: `Π` and
  `Π!` of the same parameters and result are one enum, and `trust` is a call.
- `volute/mir.py` — computes natural C11-aligned layouts, structural
  `RcPlan`s, and resolved extern ABIs, and lowers function bodies to raw
  value-level ANF MIR (`mir.Program`, no RC ops).
- `volute/perceus.py` — runs 2-fact backward liveness (`last` / `dead`), inserts
  exact Perceus `Retain`/`Drop` (keeping a `Span(T)` alive across uses of its
  `span.raw` pointer, and an `Arc(T)` across reads of its payload in place),
  infers borrowed parameters, pairs a dying `Arc(T)` with the allocation
  that can reuse it, promotes tail calls to `TailCall`, splits tail-constructor
  recursion into an `$into` variant that fills its caller's box, annotates each
  call with the owned locals live across it (`live_rc`), and statically verifies
  balanced ownership on every path (`perceus.verify`).
- `volute/llvm.py` — emits LLVM 18+ opaque-pointer IR (`<entry>.ll`) via
  `llvmlite.ir` using `tailcc` for internal functions and `ccc` for exports and
  externs, plus thin C FFI wrappers (`<entry>_ffi.c`) and a C ABI header
  (`<entry>.h`). A call that can suspend with owned locals live across it is an
  `invoke` whose landing pad drops them, which is what cancelling a task runs;
  calls to externs and to functions that never `await` need none.
- `volute/cli.py` — `volute compile` writes the program's syntax tree
  (`.ast`), `.ll`, `_ffi.c`, and `.h`.
- `bazel/defs.bzl` — `volute_library`, `volute_binary` and `volute_test`. Bazel
  runs `volute compile` with its own Python, compiles the `.ll` with
  the C toolchain's clang and its flags (`-c opt` gives `-O2`), and links it
  with `_ffi.c`, the runtime (`//volute/runtime`) and the C libraries in
  `deps`. The `.ll` is always compiled with `-mllvm -optimize-regalloc`: the
  register allocator that LLVM uses at `-O0` miscompiles, on aarch64, a
  `tailcc` call that passes arguments on the stack. The C toolchain is the
  hermetic clang of the `llvm` module, which
  brings each target's C library headers and runtimes and cross-compiles.
  `bazelisk build //examples:hello_world_volute --output_groups=ast,ll` shows
  a program's syntax tree and IR.

### C runtime

A single native C11 runtime lives under `volute/runtime/`:

- `volute_runtime.h` and `volute_runtime.c` provide tracked aligned heap
  allocation (`volute_alloc`, `volute_free`, `volute_report_leaks`), spans
  and handles for a host function to return (`volute_alloc_span`,
  `volute_host_ref`), standard input as a text,
  `VoluteHostRef` release, `snprintf`-backed number formatting, UTF-8 text
  concatenation and stdout output.
- `main.c` supplies the standalone entry point for a Volute executable.
- `volute_fiber.h` and `volute_fiber.c` provide tasks and continuations: a pool
  of guard-paged stacks, the queue that runs resumed tasks in constant stack,
  and cancellation, which unwinds a suspended task's stack with
  `_Unwind_ForcedUnwind` so that its landing pads drop what it owns.
- `fcontext_<arch>_<abi>.S` switch stacks, one file for each of x86-64 and
  AArch64 under the System V / AAPCS64 and Windows ABIs.

CI runs every Bazel test, and the programs again optimized, on x86-64 Linux,
aarch64 Linux and aarch64 macOS, and cross-compiles the runtime for the Windows
targets, where no program has run yet.
