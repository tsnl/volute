# Volute

A proof assistant and pure functional language for everyday programs.

```volute
main () [io: IO] unit := put("Hello, world!\n");
```

A function that acts on the world says so, by asking for `IO`. One that does not
is pure: it gives equal results for equal arguments.

Volute is being rewritten from scratch in Rust. The compiler handles that
program, arithmetic on `i32` and `bool`, `if`, blocks, constants, functions,
structs, enums, `match`, types and functions that take types, typeclasses,
facts, lemmas, modules, and types that hold themselves so far.
Nothing can be done with a text yet but print it and pass it on:

```volute
Size := { width: i32, height: i32 };
limit: i32 := 6;
Shape := enum { Rect { size: Size }, Square { side: i32 }, Empty };
area (shape: Shape) i32 :=
  match (shape)
  { Shape.Rect { size } => size.width * size.height;
    Shape.Square { side } => side * side;
    Shape.Empty => 0; };
sum_to (n: i32, sum: i32) i32 := if (n == 0) sum else sum_to(n - 1, sum + n);
main () i32 := (
  x := limit;
  y := x + 1;
  if (y > x) area(Shape.Rect { size := { width := x, height := y } }) else sum_to(x, 0)
);
```

A type may take types, and `Option(i32)` is then the call that it looks like. So
may a function. What it takes in `{...}` no call writes, since it follows from
the arguments or from the type expected of the call:

```volute
Option (T: Type) Type := enum { None, Some { value: T } };
or_else (option: Option(T), fallback: T) {T: Type} T :=
  match (option)
  { Option.None => fallback;
    Option.Some { value } => value; };
main () i32 := or_else(Option.Some { value := 42 }, 0);
```

A typeclass is a struct of functions, and an `impl` makes one for a type. What
asks for it in `{...}` is given the one that fits. An operator is a function of
such a class, so a program may say what `+` is for a type of its own:

```volute
Point := { x: i32, y: i32 };
impl add_point: Add(Point, Point, Point) := { add (a, b) := { x := a.x + b.x, y := a.y + b.y } };
twice (it: T) {T: Type, a: Add(T, T, T)} T := it + it;
main () i32 := twice(Point { x := 1, y := 21 }).y + twice(0);
```

A function may also ask for a fact in `{...}`, and the compiler has to prove it
at each call, from the numbers or from the tests around the call. After a test
`a == b` of two numbers it takes either for the other. Here it knows that
`i >= n` came out false. Without the `if` the program does not compile:

```volute
below (i: i32, n: i32) {_: i < n} i32 := n - i;
room (i: i32, n: i32) i32 := if (i >= n) 0 else below(i, n);
main () i32 := room(3, 45);
```

Where the compiler finds no proof by itself, a program can help. A lemma is a
function that gives a fact. It is never run, and a call of it makes known what
it says. `laws` is a module of the library, with lemmas about the order of
numbers and about `+`:

```volute
import { laws }

within (i: i32, n: i32) {_: i < n} (i <= n) := laws.lt_le(i, n);
at_most (i: i32, n: i32) {_: i <= n} i32 := n - i;
room (i: i32, n: i32) i32 := if (i < n) (within(i, n); at_most(i, n)) else 0;
main () i32 := room(3, 45);
```

A fact may also be that two values of any type are one, `a = b`. Three signs
look alike:

| | | |
|---|---|---|
| `x := e` | defines | `x` is a name for `e` from here on |
| `a == b` | tests | a `bool` that the program works out. What it means is up to the type's `Eq` |
| `a = b` | states | the two are one value, so either may be put for the other |

A proof may state one on its way to another, as in `_: (a = b) := ();`. Below,
`chain` holds for every type, also for one without an `==`. That the two sums of
`exchanged` are one takes a law at each step, since the compiler does no
arithmetic with numbers that it does not know:

```volute
import { laws }

chain (a: T, b: T, c: T) {T: Type, _: a = b, _: b = c} (a = c) := ();
exchanged (a: i32, b: i32, c: i32) (a + (b + c) = b + (a + c)) :=
  (laws.add_assoc(a, b, c); laws.add_comm(a, b); laws.add_assoc(b, a, c));
below (i: i32, n: i32) {_: i < n} i32 := n - i;
room (a: i32, b: i32, c: i32, n: i32) i32 :=
  if (b + (a + c) < n) (exchanged(a, b, c); below(a + (b + c), n)) else 0;
main () i32 := room(1, 1, 1, 45);
```

A program may be several files. `import { geometry }` reads `geometry.volute`,
beside the file that is built, and `import { geo.shapes, laws }` reads
`geo/shapes.volute` and the library's `laws`. What a module binds is named
through it, but an `impl` is found in whichever module of the program it stands.
With

```volute
Size := { width: i32, height: i32 };
area (size: Size) i32 := size.width * size.height;
```

in `geometry.volute`, this gives 42:

```volute
import { geometry }

main () i32 := geometry.area({ width := 6, height := 7 });
```

A type may hold itself through an `Arc`, a box that counts who holds it.
`arc.new` makes a box and `arc.get` reads one. Nothing frees one by hand: it is
gone as soon as nothing needs it. This builds a list of a million numbers in one
loop and adds them up in another, each in constant stack:

```volute
import { arc }

List (T: Type) Type := enum { Nil, Cons { head: T, tail: Arc(List(T)) } };

upto (n: i32, list: List(i32)) List(i32) :=
  if (n == 0) list else upto(n - 1, List.Cons { head := n, tail := arc.new(list) });

sum (list: List(i32), total: i32) i32 :=
  match (list)
  { List.Nil => total;
    List.Cons { head, tail } => sum(arc.get(tail), total + head); };

main () i32 := sum(upto(1000000, List.Nil), 0) - 1784293622;
```

A function is known to end if it calls itself only on parts of one of its
parameters, which a `match` binds, at the same types, as `length` does here on
the tail of its list. So a fact may be about what it gives, and `first` asks for
a list that is not empty:

```volute
import { arc }

List (T: Type) Type := enum { Nil, Cons { head: T, tail: Arc(List(T)) } };

length (list: List(T)) {T: Type} i32 :=
  match (list)
  { List.Nil => 0;
    List.Cons { tail } => 1 + length(arc.get(tail)); };

first (list: List(i32)) {_: 0 < length(list)} i32 :=
  match (list)
  { List.Nil => 0;
    List.Cons { head } => head; };

main () i32 := first(List.Cons { head := 42, tail := arc.new(List.Nil) });
```

Any other function may call itself too, as `upto` does, but nothing is known of
what it gives until a program tests it.

Each of these programs becomes an npm package that exits with what `main` gives,
42 in all but the first, where that is an exit status (0 to 255). A `main` that
gives `unit`, as the first does, exits with 0. Arithmetic wraps and never traps:
`x / 0` is `0`, and `x % 0` is `x`. Functions may call themselves and each other,
and a call that is a function's result uses no stack, so a loop is written as
one. On the way, a kernel for Lean 4's logic,
[nanoda](https://github.com/ammkrn/nanoda_lib), checks what the compiler made of
it, so that a proof rests on the kernel and not on the compiler.

[`TOUR.md`](TOUR.md) is a guided reading of the compiler. The parser is ahead
of it and takes the new language whole:
[`tests/syntax/every_form.volute`](tests/syntax/every_form.volute) has one of
each form. The previous compiler, its libraries and its language reference are
on the branch `archive/main-v9`.

## Build and test

You need [rustup](https://rustup.rs/), a C compiler and
[Node](https://nodejs.org/) 24 or later. On NixOS, `nix-shell` has all three.

```sh
cargo test
cargo run -- build tests/programs/hello_world.volute target/out
node target/out/main.mjs
cargo run -- parse FILE.volute
```

`build FILE DIRECTORY` writes the package into `DIRECTORY`, over files of the
same names, and what the kernel was asked to check into `DIRECTORY.ndjson`
beside it.

`parse` prints a file's syntax tree, or where its first syntax error is.
