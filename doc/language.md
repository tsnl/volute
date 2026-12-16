# The Volute Language

A reference for Volute's syntax, type system, memory model, and toolchain.

- [Bindings and values](#bindings-and-values)
- [Functions and function types](#functions-and-function-types)
- [Implicits and effects](#implicits-and-effects)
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
list of bindings, and `name = value;` is the one binding form. A function's
parameters may come [before its `=`](#functions-and-function-types):

```volute
answer = 42;
double (x: i32) i32 = x * 2;
Point = struct { x: i32, y: i32 };
Box (T: Type) = struct { value: T };
```

`double` is a function. `Point` is a type. `Box` is a function from a type to a
type, so `Box(i32)` is a type, written as the call it is. No syntax is special
to types: `Arr(f32, 3)` is an array type and `Fn (i32) i32` a function type.

A binding states no type. The value says what it is: a function by its
parameters and result type, a struct by `struct`, a value of a struct by the
type it names. Where a literal alone leaves its type open, the prelude's `the`
states it: `the(usize, 0)`.

A name has one binding in its module, and bindings may come in any order. A
top-level binding is worked out while compiling, so nothing in it requires
[`IO`](#implicits-and-effects). The program starts in the entry file's `main`, a
function of no arguments (`()` or `() {IO}`), whose result, if it gives one, is
dropped.

## Functions and function types

`lambda (x: T) T => x` is a function, and `Fn (T) T` (or `Fn (x: T) T`, when a
later type mentions `x`) is the type of one. The result type follows the
parameters, with no colon, and a function may leave it out to have it inferred
from the body. Parameter names in `Fn` are optional; write them when a later
parameter or the result type depends on them (`Fn (n: usize, T) Arr(T, n)`), or
for clarity.

A binding whose value is a function puts the function's packs and result type
before `=`, and leaves out `lambda` and `=>`:

```volute
factorial (n: i64) i64 = if (n <= 1) 1 else n * factorial(n - 1);
square (x: f64) = x * x;
```

`factorial (n: i64) i64 = ...` is `factorial = lambda (n: i64) i64 => ...`. This
form is written wherever `name = value` is: at the top of a file, in a block,
after `impl`, and for a field of a construction, as in
`impl _ = Shape(Square) { area (it) = it.side * it.side }`. The two forms differ
only [in a block](#blocks), where a function sees its own name. `lambda` is left
for a function given as a value: passed to a call, or what a function gives.

A function that calls itself states its result type, since its type must be
known from its first line.

A function may start with a **square pack** `[...]`, whose static arguments are
never written at a call, and may end its parameters with a **curly pack**
`{...}` for [implicits](#implicits-and-effects) (typeclass instances and effect
handlers), found by search:

```volute
identity [T: Type] (value: T) T = value;
show [T: Type] (value: T) {Display(T), IO} = print(fmt("{}\n", value));
```

`identity(3)` passes `i32` for `T`. After a square pack, a parenthesis opens
the round pack; after the round pack (or directly after the square pack when
there is no round pack), braces open the curly pack before the return type.
`show` needs a `Display(T)` instance and host `IO`.

A function with only a square pack (and optionally a curly pack) is a value for
each choice of its arguments: it is applied wherever it is named, and worked out
while compiling. Where it gives a function, a call's arguments are what its
square pack is inferred from, so a value can be given before the types and
instances that depend on it:

```volute
scaled (k: i32) = lambda [T: Type] {s: Scale(T, k)} => lambda (it: T) i32 => s.scaled(it);

six = scaled(3)(2);
```

A function is a value like any other. It can be passed, returned, and stored,
and it holds the names it mentions:

```volute
make_adder (n: i32) Fn (i32) i32 = lambda (x: i32) => x + n;
compose [A: Type, B: Type, C: Type] (
  f: Fn (A) B,
  g: Fn (B) C,
) Fn (A) C = lambda (a: A) => g(f(a));
```

Where the expected type gives a parameter's type, a function may leave it out:
`sum_with(lambda (x) => x * x, 4)`.

`x:f(a)` is `f(x, a)`, where `f` is the name of any function in scope:
`box:get()`, `shape:area()`. There are no methods, and no two functions share
a name.

A parameter named `_` is not bound. Every named parameter must be used in its
function's type or body (`unused-parameter`); discard an intentionally unused
runtime parameter with `_` or `_ = p;`, or carry an unused static parameter in
a `Phantom(p)` field.

## Implicits and effects

Typeclass instances and effect handlers are the same mechanism in Volute:
**implicits**. A function declares the implicits it needs in a curly pack
`{...}` before its result type, and a caller supplies them via `impl` bindings
or its own `{...}` parameters:

```volute
Log = struct { write: Fn (message: Text) unit };

greet (name: Text) {Log} unit = write(fmt("hello, {}\n", name));

console [A: Type, E: Type] (action: Fn () {E | Log} A) {E | IO} A = (
  impl _ = Log { write = print };
  action()
);
```

- **Host `IO` and `Pure`**: `IO` is a built-in, unconstructible, zero-sized
  capability type for host effects (printing, reading clocks, coroutines, GPU
  commands). `Pure` is an alias for `unit`. A function with no curly pack is
  pure (`{Pure}`).
- **Combining contexts with `|`**: on types, `A | B` combines two context types
  with rightward precedence and `Pure` as identity (`Pure | E == E | Pure == E`).
  Inside `{...}`, commas desugar to `|`, so `{A, B}` is `{A | B}`. Context
  bundles are ordinary type aliases (`App = Log | Clock | IO;`), and effect
  polymorphism uses an ordinary `E: Type` square parameter (`{E}`, `{E | Log}`).
- **Unqualified operations and optional second-class names**: a curly parameter
  or local `impl` brings its struct fields into unqualified scope (`write(...)`,
  `display(...)`). Naming it (`{outer: Log}`, `impl log = ...`) disambiguates
  when two capabilities share a field name (`outer.write(...)`). All implicits
  are **second-class**: they cannot be returned, stored, passed as explicit
  `(...)` arguments, or captured by closures. Taking an operation field as a
  value (`log.write` or bare `write`) lifts its type to keep `{Log}`, so the
  handler is always resolved at the call site.
- **Providing handlers with `impl`**: top-level `impl` bindings are pure,
  static, and global (visible inside closures, without polluting module scope
  with their field names). Local `impl _ = ...;` and `impl name = ...;`
  bindings are lexically scoped, may hold runtime values, shadow outer handlers
  of the same type, and are never captured by closures. Inside
  `impl _ = T { field = expr }`, direct function fields may use implicits from
  the enclosing scope (such as `Log { write = print }` in `console` above).
- **Subtyping**: a function needing fewer implicits (such as a pure `Fn (x: A) B`)
  fits wherever more implicits are available (such as `Fn (x: A) {E} B`), and
  inline lambdas without an explicit `{...}` pack inherit their expected
  context.
- **Compile-time purity**: nothing worked out while compiling (top-level
  bindings, types, functions with only a square pack, or functions returning
  types) may require `IO`. `main` may have type `Fn () R` or `Fn () {IO} R`.
- **Externs**: an `extern` function may require at most `{IO}`, and the compiler
  trusts that declaration as it trusts the rest of the signature.

### `trust`

Some functions have no observable host effect, yet are implemented with `IO`
operations (a sum computed on the GPU, a buffer filled in place).
`trust(action)` discharges **only** `IO` while forwarding any other implicits
`E`:

```volute
trust : Fn [T: Type, E: Type] (action: Fn () {E | IO} T) {E} T
```

```volute
squares (gpu: Gpu, values: Span(f32)) Span(f32) = trust(
  lambda () => (
    target = buffer(gpu, span.len(values));
    run(gpu, square_kernel, upload(gpu, values), target);
    download(gpu, target)
  ),
);
```

It is a promise the compiler does not check: only the result distinguishes one
run of `action` from zero or two. An `action` written inline at the call costs
nothing when `E` is `Pure`: its body is inlined. What is taken on trust never
runs while compiling.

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
is one type wherever it is written. A parameter that the type never mentions makes no new type:
`Id (T: Type) = struct { raw: u64 }` gives one type for every `T` (and
rejects the unused `T` parameter). Carry a phantom type or static value in a
zero-sized `Phantom(T)` / `Phantom(k)` field, constructed with the prelude's
`phantom`: `Id (T: Type) = struct { raw: u64, tag: Phantom(T) }`. The same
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
area (shape: Shape) f32 = match (shape) {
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
main () {IO} = (
  point = Point { x = 2, y = 3 };
  print(fmt("{}\n", point.x + point.y));
  point.x * point.y
);
```

A local binding sees the bindings before it, and may reuse a name. A function
defined in a block with the [short form](#functions-and-function-types) sees its
own name too, so it may call itself; it states its result type to do so. A value
binding does not see its own name, so `n = n + 1;` reads the `n` before it:

```volute
sum_below (limit: i32) i32 = (
  go (n: i32, total: i32) i32 = if (n >= limit) total else go(n + 1, total + n);
  go(0, 0)
);
```

An expression followed by `;` runs and its value is dropped at once.

### `if`, tail recursion, and `never`

`if (cond) a else b` is an expression and always has its `else`.

Volute has no loops; iteration is written with tail recursion. All internal
Volute functions use LLVM's `tailcc` calling convention, and calls in tail
position (including through `if`/`match` arms and across mutually recursive
functions of different arities) are promoted to `musttail call tailcc`, which
LLVM compiles to a jump or refuses to compile, for guaranteed O(1)-stack
execution even at `-O0`:

```volute
sum_up_to (n: i64, total: i64) i64 = if (n == 0) total else sum_up_to(n - 1, total + n);
```

`never` is the type of an expression that does not return, such as `trap()`.
It stands wherever any type is expected.

## Typeclasses and instances

A typeclass is a function from a type to a struct of functions, and an
instance is a value of that struct. Both are ordinary values; `impl` is the
only word they add.

```volute
Shape (T: Type) = struct { area: Fn (it: T) f64, name: Fn (it: T) Text };
Square = struct { side: f64 };

impl _ = Shape(Square) {
  area (it) = it.side * it.side,
  name (_) = "square",
};

describe [T: Type] (shape: T) {Shape(T)} Text = fmt(
  "{}: {}",
  name(shape),
  area(shape),
);
```

- `impl` in front of a binding offers its value to instance search. `impl _ =`
  makes an anonymous instance and `impl name =` a named one.
- A curly parameter `{Shape(T)}` (or named `{s: Shape(T)}`) asks search to fill
  it: `describe` receives the `Shape(T)` that search finds and calls its
  functions unqualified (`area(shape)`) or through its name (`s.area(shape)`).
  Two typeclasses may share a field name; naming one disambiguates.
- An instance for many types is a function with a square pack and optional
  curly pack, which search applies:

  ```volute
  Box (T: Type) = struct { value: T };

  impl _ [T: Type] {s: Shape(T)} = Shape(Box(T)) {
    area (it) = s.area(it.value),
    name (it) = s.name(it.value),
  };
  ```

- A field marked `impl` holds another instance, which is how one typeclass
  builds on another. Search looks inside it, and fills it when a construction
  leaves it out:

  ```volute
  Ord (T: Type) = struct { impl eq: Eq(T), lt: Fn (a: T, b: T) bool };

  impl _ = Ord(Score) { lt (a, b) = a.value < b.value };
  ```

  Wherever an `Ord(T)` parameter is in reach of search, its `eq` is too. An
  instance binding offers the instances it holds in the `impl` fields it
  writes. A field it leaves out is filled where it is written, by an instance
  found without it: the `Ord(Score)` above needs an `Eq(Score)` of its own.

### Typeclasses over type functions

A typeclass may take a function from a type to a type, such as `Box` or
`Option`, and its functions may have square packs of their own:

```volute
Functor (F: Fn (A: Type) Type) = struct {
  map: Fn [A: Type, B: Type] (xs: F(A), f: Fn (a: A) B) F(B),
};

impl _ = Functor(Box) {
  map [A: Type, B: Type] (xs, f) = Box(B) { value = f(xs.value) },
};

map [F: Fn (A: Type) Type, A: Type, B: Type] (
  xs: F(A),
  f: Fn (a: A) B,
) {functor: Functor(F)} F(B) = functor.map(xs, f);
```

`F` is inferred from an argument: `Box(i32)` is `Box` applied to `i32`, the
function that made the type and its last pack of arguments. A type of two
arguments takes them one at a time to be used this way:
`Either (E: Type) = lambda (A: Type) => enum { … }` makes `Either(Text)(i32)`
the function `Either(Text)` applied to `i32`.

### Where an instance is found

Search takes the nearest instance that fits, and it is an error when two at
the same distance do:

1. Curly parameters and local `impl` bindings in scope, innermost (and rightmost
   within a `{...}` / `|` context) first.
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
generic code can ask for them: `lambda [T: Type] (a: T, b: T) {Add(T, T, T)} …`. The
prelude adds `Eq` for `unit`, `Phantom`, `Text`, and arrays, spans and `Arc`s
of what has an `Eq`, plus `Ord` for `Text`.

An instance may settle a type that no argument does. With only
`Mul(Vec2, f32, Vec2)` and `Mul(Vec2, Vec2, f32)` for a `Vec2` on the left,
`v * 2.0` takes the first, which makes `2.0` an `f32`, and the result a `Vec2`.

`derive(Eq)` in front of a binding of a struct or enum writes its `Eq`
instance from the fields, or the case and then its fields. For a type that
takes arguments, the instance asks for an `Eq` of each `Type` argument.

```volute
derive(Eq)
Pair (A: Type, B: Type) = struct { first: A, second: B };
```

## Static values and copies

A type may mention values: `Arr(f32, 3)`, `Buf(i32, n)`. A value that a type
mentions is **static**: it is known while compiling. A parameter is static
when it is in a square pack, when its type is one that exists only while
compiling (`Type`, or a function that itself needs a static argument), when
the function's result is such a type, or when any type in the function
mentions it:

```volute
Buf (T: Type, n: usize) = struct { data: Arr(T, n) };

size [T: Type, n: usize] (buf: Buf(T, n)) usize = n;
ones (n: usize) Arr(i32, n) = array.fill(n, 1);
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
  Nest (n: usize) Type = if (n == 0) i32 else Box(Nest(n - 1));

  nest (n: usize, seed: i32) Nest(n) =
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
| `Arc(T)` | 1-word (8-byte) stb-style pointer directly to `T` (`rc` at `ptr - 8`, alloc base at `ptr - max(8, align_of(T))`) | `arc.new(v)` allocates; `arc.get(a)` reads `T`; `arc.ptr_eq(a, b)` tests pointer identity |
| `Span(T)` | 3-word (24-byte) `{ data, len, box }` where `box` points to `ArrayBuf(T)` (`backing_len` at `box - 16`, `rc` at `box - 8`) or `null` for static literals | `span.empty()`, `array.span(xs)`, `span.alloc(len, fill)`, `s[i]`, `span.len(s)`, `span.subspan(s, start, len)`, `span.set(s, i, v)` (COW), `span.raw(s)` |
| `Ptr(T)` | 1-word (8-byte) opaque raw FFI pointer | Returned by `span.raw(s)`; passed directly to an extern (no dereference or pointer arithmetic in Volute) |

A function value is an `Arc` of the names it holds, or static data when it
holds none.

### Perceus ownership

The compiler inserts exact Perceus reference counting (`src/volute/anf_perceus.py`)
and statically verifies balanced ownership on every control-flow path before
code generation:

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

Reference counts use atomic operations (`atomicrmw` with `release` decrements
and `acquire` fences before freeing or in-place reuse), and the native runtime's
allocator tracking, fiber stack pool, and thread-local coroutine state are
thread-safe.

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
add_one (x: i32, k: Cont(i32)) {IO} = cont.resume(k, x + 1);

work (seed: i32) {IO} = (
  v = await add_one(seed);
  print(fmt("{}\n", v))
);

main () {IO} = task.run(task.start(lambda () {IO} => work(5), task.default_stack_size));
```

Starting, running and resuming a task each require `{IO}`, as `await` does,
since a task is used once: `task.start`, `task.run`, `cont.resume` and
`cont.bind` require `{IO}`, and a function that awaits requires `{IO}`.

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
pages, above a guard page, with inline stack probing so even large (>4 KiB)
stack frames fault cleanly on overflow. The size is fixed when the task starts;
`task.default_stack_size` is 256 KiB. Tasks are cooperative and run on the
thread that resumes them.

## Primitives, arrays, spans, and text

### Primitives and conversions

| Category | Types |
| --- | --- |
| Signed integers | `i8`, `i16`, `i32`, `i64` |
| Unsigned integers | `u8`, `u16`, `u32`, `u64`, `usize` (64-bit) |
| Floating-point | `f16`, `bf16`, `f32`, `f64` |
| Other | `bool`, `unit`, `never`, `IO`, `Type` |

Literals default to `i32` and `f64` unless standing where a type is expected—a
return expression, an argument, a field, the other operand of a binary
operator, or inside a unary or binary expression that stands in such a place
(`the(f32, 1.0 / 3.0)` makes both literals `f32`). The type a call must have
counts too: in `Option(Arc(i64)).Some { value = arc.new(10) }` the `10` is an
`i64`. A leading sign is part of the literal, so `-128` fits `i8`. A float
literal is the double its digits are, rounded once to the nearest number of
its type (ties to even), and one that rounds to an infinity is an error:
`the(f16, 65519.0)` is 65504, and `the(f16, 65520.0)` is an error.

Integer `+`, `-`, and `*` wrap modulo bit width. `/` and `%` round toward zero
and trap on a zero divisor or `MIN / -1`. Shift counts (`<<`, `>>`) are taken
modulo the type's width. Unary `-` applies to signed integers and floats; `~` to
integers; `!` to `bool`. Apply a number type to convert explicitly
(`i64(n)`): float-to-int truncates toward zero and saturates; narrowing
integers drop high bits.

`f32` and `f64` are IEEE binary32 and binary64, `f16` is IEEE binary16 (11
bits of precision, up to 65504), and `bf16` is bfloat16 (8 bits of precision,
with the exponent of an `f32`); the four have the same arithmetic and
comparisons. Each operation on a float is rounded once to its type, ties to
even, overflowing to an infinity and keeping subnormals; on a machine with no
arithmetic of `f16` or `bf16`, LLVM computes in `f32` and rounds each result,
which gives the same number. A conversion between floats rounds once, `f16` to
`bf16` too. An integer becomes a `bf16` through `f32`: it is rounded to an
`f32`, and that to a `bf16`, as x86-64 converts it. An operation on known
numbers, worked out while compiling, gives the number that the running program
gives. `Display` writes 5 significant digits of an `f16` and 4 of a `bf16`,
enough to read back the same number; an `f32` gets 7 and an `f64` 15.
`std.reflect` names them `f16` and `bf16`, each 2 bytes.

### Arrays and spans

`Arr(T, n)` is a fixed-length array whose count `n`, a static `usize`, is part
of the type. `[a, b, c]` is an array of its elements, `xs[i]` reads one and
traps past the end, `array.len(xs)` is `n`, and `array.fill(n, value)` is `n`
copies of `value`.

`Span(T)` is a bounds-checked 3-word slice over an array buffer
(`span.empty()` creates an empty span without allocating, `array.span(xs)`
copies the array into an `ArrayBuf(T)`, `span.alloc(count, fill)` allocates a
runtime-sized buffer initialized from `fill`, `span.subspan(s, start, count)`
creates an O(1) zero-copy sub-slice trapping on overflow or out-of-bounds,
`span.set(s, index, value)` returns an updated span with O(1) in-place update
when uniquely owned and COW when shared, and `span.len(s)` returns its `usize`
length). Spans compare by element with `==`; compare arrays via
`array.span(a) == array.span(b)`.

An array is held inline, like a struct: binding, passing or returning one
copies all of it, and a call passes it one machine word at a time, which slows
a build once an array holds thousands of elements. Data that large belongs in a
`Span(T)`.

### Text and formatting

`Text` (defined in `src/volute/lib/prelude/text.volute`) is an immutable UTF-8
wrapper over `Span(u8)`. String literals live in static data with zero heap
allocation (`box = null`). `text.len(t)` and `text.byte(t, i)` inspect bytes
without copying, `text.concat(a, b)` joins two texts, `text.join([a, b, c])`
joins an array of them with one allocation, `text.join_span(parts)` joins a
`Span(Text)` in one allocation, and `print(t)` writes UTF-8 to stdout. Valid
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

Volute's grammar is LR(1) structured as a precedence ladder, with one conflict:
in a block, `f (x) ... = body;` defines a function and `f(x);` calls one, and
what follows the parentheses tells them apart. Binary operators are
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
| 8 | `\|` | Bitwise OR on values (`a \| b == c`), context combination on types (`Log \| IO`) |
| 9 | `<`, `<=`, `>`, `>=` | Relational |
| 10 | `==`, `!=` | Equality |
| 11 | `and` | Short-circuiting logical AND |
| 12 | `or` | Short-circuiting logical OR |

A function, a function type, an `if` and an extern run as far right as they
can, so none is an operand of an operator without parentheses. The condition
of an `if` and the subject of a `match` are in parentheses, since
`match x { … }` would read as a construction of `x`. A name starts with a letter or `_` (followed by letters, digits, or `_`);
bare `_` alone is a hole. A comment runs from `#` to the end of its line.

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
now = extern Fn () {IO} f64 from "linux_now";

cfg(os = macos)
now = extern Fn () {IO} f64 from "macos_now";
```

The parser parses every alternative, validates every `cfg(...)` predicate,
filters inactive bindings and imports, and loads only modules reachable through
active imports.

`extern <function type> from "<symbol>"` is a function that the host supplies:

```volute
print = extern Fn (text: Text) {IO} unit from "volute_runtime__print_utf8";
sqrt = extern Fn (x: f32) f32 from "sqrtf";
```

An extern has no square pack and may require at most `{IO}`; the compiler trusts
its type: `print` requires `{IO}`, and `sqrt` is promised to be pure. Either
runs only in the program, never while compiling.

A number passes to C as the C type of its width and kind: `i32` as `int32_t`,
`f32` as `float`, `f16` as `_Float16` and `bf16` as `__bf16`, which clang has
on every target.

Aggregate parameters are passed to C as `const` pointers (`const VoluteSpan *`
for `Span(T)`/`Text`, and for a struct a pointer to a C struct of the same
fields in order); `Ptr(T)` passes as `void *`; `VoluteHostRef` returns are
bridged via thin generated C wrappers in `<entry>_ffi.c`. An aggregate result
is written through a pointer that C takes first: a span in it is one that
`volute_alloc_span` made, and a handle in it one that `volute_host_ref` made.

An enum crosses as any aggregate does, and its layout is one that C can
write. It is a union of structs, one for each case in the order written: each
begins with a `uint32_t` that says which case it is, 0 for the first, and goes
on with the case's fields as a struct has them. An enum of one case has no
such number: it is laid out as a struct of that case's fields.
`volute_runtime.h` writes the layout for the prelude's two, `VOLUTE_OPTION(T)`
and `VOLUTE_RESULT(T, E)`:

```volute
divided = extern Fn (a: i32, b: i32) Result(i32, Text) from "host_divided";
```

```c
typedef VOLUTE_RESULT(int32_t, VoluteSpan) QuotientOrWhy;

void host_divided(QuotientOrWhy *out, uint32_t a, uint32_t b) {
    if (b == 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = why;
    } else {
        out->ok.tag = VOLUTE_OK;
        out->ok.value = (int32_t)a / (int32_t)b;
    }
}
```

An enum of the program's own is written the same way, by hand. The one-word
`Option` of the [memory model](#memory-model-perceus-rc-arct-spant-and-ptrt) is
the exception: an enum of one empty case and one case that holds a single
`Arc(T)`, handle or `Cont(T)` is that pointer, null for the empty case.

The C that defines an extern is not named in Volute. Bazel builds it: a
`cc_library` in the `deps` of the program's `volute_binary`, or of a
`volute_library` it imports, is compiled and linked into the program, and
`select()` chooses one for a platform. Its C can include `volute_runtime.h`
from the `//src/volute/runtime` target.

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

### Calling Volute from C

`volute_cc_library` in `//bazel:defs.bzl` builds a program as a library for a
C program that has a `main` of its own. Its header, `<name>_volute.h`,
declares the entry as `volute_main`, and a program links one such library.
That `main` hands the runtime its command line for `std.process` with
`volute_set_arguments(argc, argv)`; until it does, `arguments()` is empty.

An entry that gives an aggregate writes it through a pointer to
`volute_main_result`, storage of the size and alignment the result has, and
the C reads it as the type it is. What the entry gives is its caller's:
`volute_main_result_drop` lets go of it, once, and of every reference in it.

```volute
main () {IO} Result(Text, i32) = ...;
```

```c
typedef VOLUTE_RESULT(VoluteSpan, int32_t) Quotient;

union { volute_main_result storage; Quotient value; } given;
volute_main(&given.storage);
if (given.value.tag == VOLUTE_OK) volute_runtime__print_utf8(&given.value.ok.value);
volute_main_result_drop(&given.storage);
```

An entry that gives a scalar returns it. Where that is a reference, an
`Arc(T)` or a handle, the drop takes the pointer itself; a number has none.
`tests/c` is a C program that does this.

A locale that the C program sets changes no number in Volute's text: `fmt`
writes a number's point as `.`, and `text.parse_f64` reads it as one.

## Modules, exports, and imports

Each `.volute` file is a module:

- **Library modules** belong to a package, a directory under `packages/`. They
  are under the package's `src/`, named by path without `.volute`, and under
  the package's own name: in the package `geo`, `packages/geo/src/geo.volute`
  is `geo`, and `packages/geo/src/geo/points.volute` is `geo.points`.
- **Entry-point scripts** (such as `examples/*.volute` or
  `packages/graph/app/demo.volute`) are the `src` of a `volute_binary`, or
  passed by path to `volute compile`, and cannot be imported.
- **Standard library namespaces** (`prelude`, `std`, and their submodules) are
  reserved and loaded from `src/volute/lib/`. The prelude
  (`src/volute/lib/prelude.volute`) is imported automatically by every module.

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

- the types `Option`, `Result`, `Text`, `Task` and `Pure`;
- `the`, `trap`, `phantom`, `trust`, and `print`;
- the typeclasses `Eq`, `Ord`, `Display`, `Index`, and those of the operators
  (`Add`, `Sub`, `Mul`, `Div`, `Rem`, `Neg`, `Not`, `BitNot`, `BitAnd`,
  `BitOr`, `BitXor`, `Shl`, `Shr`);
- the modules `arc`, `array`, `cont`, `span`, `task` and `text`, whose
  functions are written `arc.new(v)`, `span.len(s)`, `task.run(t)`. `x:f(a)`
  takes a plain name, so to write `s:len()` or chain `s:set(0, a):set(1, b)`,
  import the names: `import { prelude.span { len, set } }`.

### The standard library: `std`

The rest of the standard library is under `std`, and a module imports what it
uses of it:

| Module | What it has |
| --- | --- |
| `std.span` | The prelude's `span`, and `only(it)`, a span of one value, `build(count, item)`, which makes a span from a function of the index, `map`, `fold`, `each`, `position`, `find`, `any`, `all`, `contains` and `appended` |
| `std.text` | The prelude's `text`, and `part`, `drop`, `starts_with`, `ends_with`, `find`, `find_from`, `contains`, `before`, `after`, `trimmed`, `split`, `lines`, `joined`, `lower`, `upper`, `parse_int`, `parse_base`, `parse_f64`, which reads a decimal number as the `f64` nearest it, and a `Builder` that a text is written into with `put`, `put_text` and `put_char` |
| `std.list` | `List(T)`, a list that is added to at its front: `empty`, `cons`, `of`, `to_span`, `is_empty`, `length`, `at`, `fold`, `map`, `keep`, `find`, `any`, `reversed` and `appended` |
| `std.option`, `std.result` | `unwrap`, `unwrap_or`, `map` and `then` for an `Option` and for a `Result`, with `is_some`, `is_ok`, `map_error`, and `result.all` for the values of a span of results |
| `std.math` | `min`, `max` and `clamp` of anything that has an `Ord`, the functions of C's `<math.h>` under its names (`sqrt` of an `f64`, `sqrtf` of an `f32`), and `f32_bits` and `f32_of_bits` |
| `std.ascii` | What character a byte is: `is_upper`, `is_lower`, `is_letter`, `is_digit`, `is_space`, `lower`, `upper` and `digit` |
| `std.map`, `std.hash` | `Map(K, V)`, a map from keys to values that is added to in place where nothing else holds it: `empty`, `put`, `get`, `has` and `len`. A key has an `Eq` and a `Hash`, which `u64`, `usize`, `u32`, `i64`, `i32` and `Text` have, and `hash.mix` makes one for a value of several parts, and `hash.of_bytes` one for a span of bytes |
| `std.reflect` | What a type is made of, below |
| `std.fs` | Files, below |
| `std.process` | `arguments()`, which needs `{IO}`: the command line the program was started with, its own name first, each as UTF-8 |

A module that imports `std.span` has it as `span`, with everything the
prelude's `span` has, and `std.text` likewise as `text`. A function that these
take may have an effect, which the call then has: `span.each(items, show)`
needs `{IO}` where `show` prints.

```volute
import {
  std.span
  std.text
}

# `1, 4, 9` for `[1, 2, 3]`.
squares (numbers: Span(i64)) Text = text.joined(span.map(numbers, lambda (n: i64) => fmt("{}", n * n)), ", ");
```

### What a type is made of: `std.reflect`

`reflect.of(T)` is an `Info`, a value that says what the type `T` is made of:

```volute
Info = enum {
  Number { name: Text, size: usize },
  Array { element: Arc(Info), count: usize, size: usize },
  Struct { name: Text, fields: List(Field), size: usize },
  Other { size: usize },
};

Field = struct { name: Text, offset: usize, info: Info };
```

A size and an offset are in bytes, as the type is laid out in memory, which is
as C lays it out. A library that is given a type can so lay out a buffer of
them, as `graph` does, or name a struct's fields to a shader, as
`graph_vulkan.raster` does:

```volute
Corner = struct { position: Arr(f32, 2), color: Arr(f32, 3) };

# 20: a corner is five `f32`s, and its `color` is 8 bytes into it.
stride = reflect.size_of(Corner);
```

The compiler says all of it. `of` is an ordinary function over a few
intrinsics, and is compiled once for each type it is asked about. The module
exports them too, to ask of a type a part at a time:

| Function | What it gives |
| --- | --- |
| `size_of(T)` | How many bytes a `T` takes |
| `kind_of(T)` | 0 for a number or `bool`, 1 for an array, 2 for a struct, 3 for any other type |
| `count_of(T)` | How many elements an array has, or fields a struct |
| `part_of(T, index)` | The type of an array's elements, or of a struct's field at `index` |
| `part_name(T, index)` | The name of a struct's field at `index`, a `Span(u8)` of UTF-8 |
| `offset_of(T, index)` | How many bytes into a struct its field at `index` is |
| `index_of(T, name)` | The index of a struct's field named `name` |

What each is asked must be known while compiling. All but `size_of` and
`offset_of` are worked out then too, so a type may be made of them, and a part
or a name that a type lacks is a `missing-field` error:

```volute
FieldOf (T: Type, name: Text) Type = reflect.part_of(T, reflect.index_of(T, name));

# A corner's `color`, an `Arr(f32, 3)`.
color_of (corner: Corner) FieldOf(Corner, "color") = corner.color;
```

`reflect.bytes_of(it)` is a new `Span(u8)` of the bytes that `it` is in
memory, as many as `size_of` says, for a host to hand a device as they are:
each field is where `offset_of` says, and the padding is zero. `it` is a number
or `bool`, or an array or a struct of them; any other value, which may hold a
pointer, is an `invalid-conversion` error.

### Files: `std.fs`

`std.fs` reads and writes a file whole, as an
[effect](#implicits-and-effects). `Files` is the capability: a function that
asks for `{Files}` calls `read_file(path)` for the bytes of a file and
`write_file(path, bytes)` to make them all that it holds, and each gives a
`Result` whose error says why the host refused:

```volute
import {
  std.fs { Files, on_disk }
  std.result
}

copied (source: Text, copy: Text) {Files} Result(unit, Text) = result.then(
  read_file(source),
  lambda (bytes: Span(u8)) => write_file(copy, bytes),
);

main () {IO} = (
  _ = on_disk(lambda () => copied("notes.txt", "notes.bak"));
);
```

Whoever calls such a function says what the files are. `on_disk(action)` runs
`action` with the host's files, which takes `{IO}`: a path is one the host
takes, in UTF-8, and a relative one is from the directory the program runs in.
A test hands the same function files of its own instead, with a local
`impl _ = Files { ... }`, and needs no `{IO}` to do it.

`bool`, the number types, `unit`, `never`, `IO`, `Type`, `Arr`, `Arc`, `Span`,
`Ptr`, `Cont`, `Phantom` and `And` are built in. A module does not bind one of
their names; a parameter or a local binding may take one, as it may take any
outer name.

### Packages

A package names the packages it depends on. Its modules import from those,
from one another and from the standard library, and from no other package: an
import from one is an `undeclared-dependency` error, even where a package that
is depended on reaches it. A program names the packages its entry imports
from in the same way. Every package is in the repository: none is fetched, and
none has a version.

Under Bazel a package is a `volute_library` of the package's name, in the
`BUILD.bazel` beside its `src/`, and what it depends on is its `deps`. A
program's are the `deps` of its `volute_binary`:

```starlark
volute_library(
    name = "xml",
    srcs = glob(["src/**/*.volute"]),
)

volute_binary(
    name = "write_module",
    src = "generate.volute",
    entry = "module",
    deps = ["//packages/xml"],
)
```

Bazel tells the compiler, which is what checks an import. `volute compile`
takes `--package NAME ROOT [DEPENDENCY ...]` for each package the program
reaches, where `ROOT` is the package's `src/`, and `--dependency NAME` for
each package the entry imports from.

## Compiler passes and runtime

### Compiler pipeline

Each stage of the compiler is a module that defines the tree it makes
(`src/volute/<stage>.py`), the module that makes it (`<stage>_gen.py`), and a
module for each part of that work (`<stage>_*.py`):

- `cst_gen` parses a module graph (including the prelude) into Tree-sitter
  trees (`cst.Program`), finding each imported module in its package.
- `formatter.py` formats `.volute` source from those trees, keeping comments and
  magic trailing commas.
- `ast_gen` lowers them to the syntax tree `ast.Program`, writing blocks as
  nested bindings, `x:f(a)` as a call, and each `derive` as the instance it
  stands for, and drops what the build's `cfg(...)` leaves out.
- `modules` resolves what each top-level name of each module means: its own
  bindings, what it imports, and the prelude (`modules.ModuleGraph`).
- `core_gen` elaborates `ast.Program -> core.Program`: resolves names and
  unqualified implicit operations, infers square arguments and open effect
  variables, searches for instances and handlers (`core_search`), enforces
  second-class context rules, compiles patterns to decision trees
  (`core_match`), and checks each binding once, evaluating types as it goes.
  It marks what is static and leaves each stuck comparison in the term.
  `core_nbe` is the evaluator it runs: normalization by evaluation, where a
  call unfolds, a binding substitutes, and an unknown is carried along.
  Comparing two values answers the same, different, or stuck.
- `mono_gen` writes one closed function for each copy
  (`core.Program -> mono.Program`): static code and static `impl`s specialize
  away, zero-sized `IO`/`Pure` context parameters are erased, and the rest is
  written down as a typed expression with every type closed. A function passed
  as a value becomes a case of an enum, one enum for each function type, and a
  call of such a value a match on the case.
- `anf_gen` computes natural C11-aligned layouts, structural `RcPlan`s, and
  resolved extern ABIs, and lowers function bodies to value-level ANF
  (`anf.Program`). `anf_perceus` then runs 2-fact backward liveness
  (`last` / `dead`), inserts exact Perceus `Retain`/`Drop` (keeping a `Span(T)`
  alive across uses of its `span.raw` pointer, and an `Arc(T)` across reads of
  its payload in place), infers borrowed parameters, pairs a dying `Arc(T)`
  with the allocation that can reuse it, promotes tail calls to `TailCall`, and
  annotates each call with the owned locals live across it (`live_rc`).
  `anf_trmc` splits tail-constructor recursion into an `$into` variant that
  fills its caller's box, and `anf_verify` statically verifies balanced
  ownership on every path.
- `llvm_gen` emits LLVM 18+ opaque-pointer IR (`<entry>.ll`) via `llvmlite.ir`
  using `tailcc` for internal functions and `ccc` for exports and externs,
  plus thin C FFI wrappers (`<entry>_ffi.c`) and a C ABI header (`<entry>.h`).
  A call that can suspend with owned locals live across it is an `invoke`
  whose landing pad drops them, which is what cancelling a task runs; calls to
  externs and to functions that never `await` need none.
- `src/volute/cli.py` — `volute compile` writes the program's syntax tree
  (`.ast`), `.ll`, `_ffi.c`, and `.h`.
- `bazel/defs.bzl` — `volute_library`, `volute_binary`, `volute_test`, and
  `volute_error_test`, which compiles a program when the test runs and passes
  where the compiler stops with the error it names, such as `missing-field`:
  a program that a `volute_test` runs must compile, or the build fails. Bazel
  runs `volute compile` with its own Python, compiles the `.ll` with
  the C toolchain's clang and its flags (`-c opt` gives `-O2`), and links it
  with `_ffi.c`, the runtime (`//src/volute/runtime`) and the C libraries in
  `deps`. The `.ll` is always compiled with `-mllvm -optimize-regalloc`: the
  register allocator that LLVM uses at `-O0` miscompiles, on aarch64, a
  `tailcc` call that passes arguments on the stack. The C toolchain is the
  hermetic clang of the `llvm` module, which
  brings each target's C library headers and runtimes and cross-compiles.
  `bazelisk build //examples:hello_world_volute --output_groups=ast,ll` shows
  a program's syntax tree and IR.

### C runtime

A single native C11 runtime lives under `src/volute/runtime/`:

- `volute_runtime.h` and `volute_runtime.c` provide tracked aligned heap
  allocation (`volute_alloc`, `volute_free`, `volute_report_leaks`), spans
  and handles for a host function to return (`volute_alloc_span`,
  `volute_host_ref`), the layout of an enum for one to read or write
  (`VOLUTE_OPTION`, `VOLUTE_RESULT`), standard input as a text, a file read
  and written whole for `std.fs`, the command line for `std.process`,
  `VoluteHostRef` release, `snprintf`-backed number formatting,
  `strtod`-backed number reading, UTF-8 text concatenation and stdout output.
- `main.c` is the `main()` of an executable, which a library for C has none
  of. It hands the runtime `argc` and `argv`. On Windows the runtime reads the
  UTF-16 command line instead, with `CommandLineToArgvW`, so that an argument
  that the ANSI code page cannot hold still reaches the program as UTF-8.
- `volute_fiber.h` and `volute_fiber.c` provide tasks and continuations: a pool
  of guard-paged stacks, the queue that runs resumed tasks in constant stack,
  and cancellation, which unwinds a suspended task's stack with
  `_Unwind_ForcedUnwind` so that its landing pads drop what it owns.
- `fcontext_<arch>_<abi>.S` switch stacks, one file for each of x86-64 and
  AArch64 under the System V / AAPCS64 and Windows ABIs.

CI runs every Bazel test, and the programs again optimized, on x86-64 Linux,
aarch64 Linux, aarch64 macOS and x86-64 Windows, and cross-compiles the runtime
for aarch64 Windows, where no program has run yet.
