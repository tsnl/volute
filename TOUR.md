# A guided reading

The compiler is small enough to read from start to finish. This is the order: the order in which a program goes
through it, with each form of the program before the code that makes it. A stop is added with the code it is about.

## 0. Run it

```sh
cargo run -- build tests/programs/hello_world.volute target/out
node target/out/main.mjs
```

`target/out` is an npm package. Beside it is `target/out.ndjson`, what the kernel was asked to check.

## 1. The map

```text
text ──modules──► trees ──elab──► core ──┬──lean──► export ──kernel──► yes / no
                                         └─specialize─► ir ─perceus─► ir ─emit─► module ─wasm─► bytes ─package─► DIRECTORY
                                                        └─layout─► leaves and memory, for perceus and emit
```

[src/main.rs](src/main.rs) is this picture as code: `build` has a line for each arrow.

- **The trees** are tree-sitter's own, one for each file. Nothing of ours is built on top of them.
- **Core** has one kind of term for values and types. Everything that the programmer left out is written there.
- **The export** is core again, as declarations of Lean 4, for a checker that this repository does not contain.
- **`ir`** is what is left to run: no proofs, no types to work out, and a name for every result.
- **The module** is WebAssembly's, as data. Only its encoder knows how the standard spells it.

A mistake in a program is a `Diagnostic`, with an id, a place and a message: [src/report.rs](src/report.rs).

## 2. Text to tree

[tree-sitter-volute/grammar.js](tree-sitter-volute/grammar.js) is the whole syntax of the language, more than the
compiler handles yet. tree-sitter generates a parser in C from it, which [src/syntax.rs](src/syntax.rs) binds. The
grammar's names for the nodes that the compiler asks for are written once, there.

A program is one file or many. `import { geo.shapes }` reads `geo/shapes.volute`, and `shapes.area` is then what `area`
is in there. [src/modules.rs](src/modules.rs) starts at the file that the compiler is given and follows the imports of
each file, depth first, before it adds the file itself. So a module comes once, however many files import it, and after
all that it names. One that is met again while it is still being read reaches itself, which is the error `import-cycle`.
Every import starts from the directory of the given file, so a path means the same module wherever it is written. The
prelude comes first, and is the one module whose names need no prefix. Where the program has no file for an import, the
compiler's own *library* may have the module, and `import { arc }` finds [library/arc.volute](library/arc.volute).

## 3. What a term is, and what it evaluates to

[src/core.rs](src/core.rs). It holds data and no behaviour, as every file of a form does. A variable is a number, how
many binders lie between it and its own, so nothing is ever renamed (de Bruijn, "Lambda calculus notation with nameless
dummies", 1972).

A `match` has an arm for each case of an enum, which binds the case's fields. The arm `_` is kept once, for all the
cases it takes. An `if` is a match on a `bool`, as `and` and `or` are, and each arm binds the fact that the test came
out its way. Stop 5 is about facts.

A definition is a function if its type is an `Fn`, even one of no parameters, and a constant otherwise. Its parameters
are all bound in one list, whichever brackets they were written in, and each after those that its type names. A binder
says how a call fills it, and whether the argument is known while compiling, as a type is. A call names the function and
has an argument for each binder.

An enum is a definition too, of its cases, and a struct is one of a single case. A type is the definition's number, so
two structs of the same fields are two types. One with parameters is a function from types to a type, and `Option(i32)`
is a call of it. In `Twice (T: Type) Type := Pair(T, T);` the function's body is another call.

So one type can be written in many ways: `Twice(i32)` is `Pair(i32, i32)`. To find out whether two terms are one type,
we run both and compare what comes out. What comes out is a value, of [src/value.rs](src/value.rs): in it no call is
left to do, only structs and enums at their arguments. [src/eval.rs](src/eval.rs) has the two ways across. `evaluate`
runs a term, with a value for each variable in scope, so that nothing is ever substituted into a term. `read_back`
writes the term that says a value, which names only structs, enums and what no program defines. One after the other they
give each type one way to be written, its *normal form*. This is normalization by evaluation (Coquand, "An algorithm for
type-checking dependent types", 1996; Abel's "Normalization by evaluation: dependent types and impredicativity", 2013,
surveys it). The elaborator holds types as values, and reads them back where core says a type. In the body of
`identity (value: T) {T: Type} T := value;` nothing says what `T` is, so its value is the variable itself. A value
counts a variable from the outermost binder and not from where it stands, so it stays the same under more binders, and
only `read_back` has to know how many there are.

What is known while compiling is not only types. A function may also take a struct of functions, an *instance*, whose
type is a *typeclass*. Stop 4 says how one is found. Its value is the `impl` that made it, with what that `impl` was
given.

[src/primitives.rs](src/primitives.rs) is the table of what no program can define. Each row says one operation three
times: as a constant of the kernel's, as instructions, and as what `evaluate` makes of two numbers. The two rows that
make a box and read one have no third form: to `evaluate` a box is what it holds. Six more are theorems, for which
there is nothing to run. Only [prelude.volute](prelude.volute) and the library name a row, in an `extern` of
`"volute"`, which stands for the body of a function that says its type.

## 4. Filling in what was left out

The elaborator is eleven files, each of which uses only those before it. [src/scope.rs](src/scope.rs) holds the
variables in scope, and what is bound in front of a term. [src/signature.rs](src/signature.rs) is what a call needs to
know of a function, and puts its parameters in the order that core binds them in. [src/unify.rs](src/unify.rs) finds the
types that a program leaves out. [src/known.rs](src/known.rs) says what is known of the program so far: its names, its
signatures, its types and their cases. It is asked and never elaborates, so it can be read first.
[src/search.rs](src/search.rs) finds instances. [src/same.rs](src/same.rs) and [src/prove.rs](src/prove.rs) find proofs,
and [src/recursion.rs](src/recursion.rs) tells whether a function that calls itself ends, which stop 5 is about.

[src/fill.rs](src/fill.rs) writes what a call leaves out, an operator's instance too. It is given the arguments
elaborated already.

[src/walk.rs](src/walk.rs) goes through the tree. [src/elab.rs](src/elab.rs) begins it, with every signature. `infer` finds the type of an expression, and `check` is told the type to
expect, which goes down to the expression that gives the value. Going between the two is bidirectional typing
(Dunfield and Krishnaswami, "Bidirectional typing", 2021).

A name is a local, or one of the file's own, or else the prelude's. Behind the name of a module that the file imports,
it is one of that module's. The module's name counts as one of the file's own, so a local hides it, and a second module
or a binding of the same name is the error `duplicate-name`. A type is its definition, so one that reaches a file
through two others is the same type.

Bindings may come in any order. A function states its whole type, so every signature is read before any body, and a call
is checked against the signature alone. Then each definition is elaborated when something first names it, which walks
the graph of what uses what, depth first.

Functions may call themselves and each other, so the definitions come out in groups: those of a group all reach each
other, and a group comes after those it uses. The walk finds them as it goes. Each definition opens a group of its own,
and naming one whose group is still open joins every group opened since into that one (Gabow, "Path-based depth-first
search for strong and biconnected components", 2000; Tarjan's algorithm of 1972 finds the same groups). A constant that
would join another definition's group, or that names itself, needs its own value to be computed, which is the error
`definition-cycle`. So is a function that gives a type, which is run while compiling.

`or_else(Option.Some { value := 42 }, 0)` does not say what `T` is in `or_else (option: Option(T), fallback: T) {T:
Type} T`. The elaborator puts an *unknown* there, which stands for a type that is still to be found. It is found by
comparing. To *unify* two types is to find what their unknowns must be for the two to be one type, or that nothing makes
them one (Robinson, "A machine-oriented logic based on the resolution principle", 1965). `Option(_)` and `Option(i32)`
are one type if the unknown is `i32`, and `Option(_)` and `i32` never are. An unknown is also never a type that it is
itself part of, which would have no end: that is the *occurs check*. Our types are only names applied to types, so there
is one best answer, or none. Where types hold functions, finding one is harder (Miller, "A logic programming language
with lambda-abstraction, function variables, and simple unification", 1991; Kovács's
[elaboration-zoo](https://github.com/AndrasKovacs/elaboration-zoo) teaches it).

A call is worked out in this order:

1. Each type that the call leaves out becomes an unknown.
2. The type expected of the call is unified with the one that the function gives.
3. The arguments are elaborated from left to right, and the type of each is unified with its parameter's. One written
   `{ x := 1, y := 2 }` cannot be read before its type is known. If that is still an unknown, it waits until the others
   are done. It is computed in its turn all the same: its place is kept, as a variable whose value comes later.

4. Each instance that the call leaves out is searched for by its type.

A construction is worked out in the same way, with its fields for arguments: so `Option.Some { value := 42 }` is an
`Option(i32)`, though it names only `Option`. An unknown may stay open when its own call is done, as that of
`Option.None` does in `or_else(Option.None, 0)`, until the `0`. What a statement leaves out, the statement has to say:
one that is still open at its end is the error `cannot-infer`. The terms made before then have the unknown in them, and
when a definition is done `fill` writes what was found in its place.

A struct or an enum may reach itself, as `List (T: Type) Type := enum { Nil, Cons { head: T, tail: Arc(List(T)) } };`
does. The definition is entered without its cases before its fields are read, so that they can name it. `Arc(T)` is a
*box*, which holds a `T` somewhere else in memory. The prelude declares it, as an enum without cases, so to the
elaborator it is a type like any other, and `List(i32)` and `Arc(List(i32))` are two types. Four places ask `is_box` for
what no declaration can say. Whether a value of a type that reaches itself would have an end is not decided here: stop 8
finds it, where the value's parts are counted.

A type holds itself, or a type that holds it back, only at its own parameters. `Grow (T: Type) Type := { next:
Arc(Grow(Pair(T, T))) };` would be a new type at each step, and following it would never come back to one already seen.
The kernel does not take such a type either, and it is the error `changed-parameters`. So every walk through what a type
holds ends.

A construction may give its fields in any order, and they are computed in that order. So each value is bound to a
variable, and the struct is made of the variables. Where a construction does not name its struct, the expected type
does. A case of an enum is made in the same way.

The arms of a `match` are laid against the cases one after another. An arm that finds its case taken can never run, and
a case that is left when the arms end has none: both are errors, found where the match is put together.

How does a generic function add two values, when it does not know their type? It asks for the function that does.

- A **typeclass** is a struct whose fields are functions, for some type: `Area (T: Type) Type := { area: Fn (it: T) i32
  };`.
- An **instance** is a value of that struct, and `impl area_square: Area(Square) := { area (it) := it.side * it.side };`
  makes one and offers it to search. A function asks for one in its inferred pack, as
  `twice (it: T) {T: Type, a: Area(T)} i32` does, and calls `a.area(it)`.
- **Search** finds the instance that a call leaves out, by its type alone. The instances that the calling function itself
  asks for come first. After them comes every `impl`, of which exactly one must fit. Where a type is still unknown, all
  of them are asked together and one alone must fit, so that nothing is settled by the order that they stand in.

Every `impl` is every one of the program's, also in modules that the caller does not import: a function that asks for
`Area(T)` need not know the types that it will be called with. So that no third module can say what a class means for a
type, an `impl` is written in the module of its class or of a type that the class takes. Anywhere else it is the error
`foreign-impl`. Of an operator's class only the types of the operands count, not that of the result. Where a call leaves
a type open, the program's `impl`s settle it wherever they stand, so a second `impl` in another module can make that
call `cannot-infer`.

So overloading needs nothing new of functions or of types: an instance is one more argument, which the compiler writes
(Wadler and Blott, "How to make ad-hoc polymorphism less ad hoc", 1989). An `impl` may ask for instances in turn. With
`impl area_box {T: Type, a: Area(T)} Area(Box(T))`, a box of anything that has an area has one, and to find
`Area(Box(Square))` is to find `Area(Square)` first. An `impl` is chosen by the type that it gives and never given up: if
what it asks for is not there, that is the error. A search that comes back to an `impl` before it is done must come back
for a smaller type, or else it might never end, which is the error `endless-search`.

An operator is a call of such a function. `a + b` is `add` of the instance that search finds for `Add(A, B, _)`, where `A`
and `B` are the types of the two sides, and the instance says the type of the result. [prelude.volute](prelude.volute),
which is elaborated before every program, has the classes of all operators and their instances for `i32` and `bool`. A
program adds its own: `impl scale: Mul(Point, i32, Point)`. Only `and`, `or` and `if` are the compiler's, since they do
not compute both sides.

No function is there when a program runs yet, so an instance is only made in an `impl` and only named where one is asked
for. Search is not trusted: what it found stands in core as an argument, whose type the kernel checks.

A form that the compiler does not handle yet is the diagnostic `not-yet`.

## 5. Facts

```volute
below (i: i32, n: i32) {_: i < n} i32 := n - i;
room (i: i32, n: i32) i32 := if (i >= n) 0 else below(i, n);
last (i: i32, j: i32, n: i32) i32 := if (i == j and i < n) below(j, n) else 0;
chain (a: T, b: T, c: T) {T: Type, _: a = b, _: b = c} (a = c) := ();
```

`below` asks for a *fact*: that `i < n`. A statement is a type, and what has that type is a proof of it. A statement
that is false is a type without values. This is called propositions as types (Howard, "The formulae-as-types notion of
construction", written in 1969 and printed in 1980), and it is why a checker of types can check proofs. So a function
that asks for a fact has one more parameter, and no call of `below` is made without a proof that `i < n`. When the
program runs nothing is left of it.

There is one kind of statement: `a = b`, that two values of a type are one (Martin-Löf's *identity type*, "An
intuitionistic theory of types: predicative part", 1975). A `bool` that stands for a type says that it is `true`, so
`i < n` is short for `(i < n) = true`. Three signs look alike:

| | | |
|---|---|---|
| `x := e` | defines | `x` is a name for `e` from here on |
| `a == b` | tests | a `bool` that the program works out. What it means is up to the type's `Eq` |
| `a = b` | states | the two are one value, so either may be put for the other. A type, and no value itself |

`chain` says what no `bool` could. It is about values of any type, also of one without an `==`. And the `==` of a
program's own type compares as it likes: it may call two clocks equal that differ in the minute. So only for `i32` and
`bool` does `a == b` give `a = b`.

No one writes the proof. The `()` of `chain` is an empty block. The compiler looks for the proof in what is known at the
call: the facts that the calling function asks for itself, how each test came out that the call is in an arm of, and
what each name is bound to. With these it puts equals for equals.

Take `last`, where `below` asks for `j < n`, and nothing says that. [src/same.rs](src/same.rs) keeps each value that is
spoken of, and each value in it, as a *node*. The nodes that are known to be the same are a *class*, and the plainest of
them speaks for it: a made value, as a number or `true` is, or else the shortest. At first each node is a class by
itself. Then:

1. What is known is that the test is `true`. So `i == j and i < n` joins the class of `true`.
2. If an `and` is `true`, so is its left side, and the `and` is its right side. So `i == j` joins them, and `i < n`.
3. If `i == j` is `true`, `i` is `j`. Their classes become one, and `j` speaks for it.
4. *A node is what it comes to where each part is what speaks for its class.* With `j` for `i`, `i < n` comes to
   `j < n`. So `j < n` joins the class of `i < n`, and `true` is in there.

By the fourth step two nodes that differ only in parts that are the same come to one third node, so they are the same:
this is *congruence*. To join classes until nothing more follows is *congruence closure* (Nelson and Oppen, "Fast
decision procedures based on congruence closure", 1980). In [src/prove.rs](src/prove.rs) a node comes to another for one
of four reasons:

- **Evaluation**, of values as stop 3 has it of types. Where `x == 3` is known, `x + 1 < n` comes to `4 < n`, and
  `below(3, 45)` needs nothing to be known. A name gives way to what it is bound to. What is not known stays: `x + 1`
  waits for `x`, and a `match` on an unknown value is kept, with each of its arms evaluated.
- **An open lock.** Evaluation does not look into a function that calls itself, which is behind a lock (stop 7). But a
  value that names nothing unknown, as the `length` of a table, is worked out to its end.
- **A case.** A call of such a function that names something unknown is what the body gives for the case that is known:
  `length(cons(0, xs))` is `1 + length(xs)`, and there it stays.
- **A rule** about one function, in `use_what_is_known`. `!a` is the other of what `a` is. `a == b` is `true` if the two
  numbers are the same, and the other way around, and it is what `b == a` is. `a < a` is `false`, and `n <= i` says of
  `i < n` that it is not so, which is the proof in `room`. An `if` is the arm that its test gives, once that is known,
  and what its arms are if they are the same. Two made values that are one have the same fields: `some(x) = some(y)`
  gives `x = y`. And where two cases come to be one, or 3 and 4, or `true` and `false`, what is known cannot all be so.
  No run comes to such a place, as to the arm of `if (false and i < n)`, and there anything has a proof.

This ends: a node is looked at once for each choice of what speaks for its parts, each join leaves one class less, and
there is a limit to the steps of one evaluation (`STEPS`) and of all together. The proof is written along the way
(Nieuwenhuis and Oliveras, "Proof-producing congruence closure", 2005). Each value and each step is a numbered line. A
step is a theorem, most of them of [base/Volute.lean](base/Volute.lean), applied to lines before it. In the end those
are kept that the last one rests on, for `j < n` these:

```text
1  (i == j and i < n) = true       as_evaluated    what the test said
2  (i == j) = true                 and_left        by 1
3  (i == j and i < n) = (i < n)    ite_true        by 2
4  (i < n) = true                  then_same       by 3 turned around, and 1
5  i = j                           same_of_eq      by 2
6  (i < n) = (j < n)               with_same       by 5, in _ < n
7  (j < n) = true                  then_same       by 6 turned around, and 4
```

So a proof is a small theorem of its own, about any `i`, `j` and `n`, and at the call it is given those that are there.
Search knows nothing else. It has no arithmetic: `i + 1 < n` is not found where `1 + i < n` is known, nor `a < c` where
`a < b` and `b < c` are. It does not know yet that a struct is made of its fields, so `swap(swap(p)) = p` is found only
of a `p` that is written out, nor that two texts differ. And where a call took a proof, as `below(i, n)` did, nothing
takes the place of `i` alone, or the proof would not fit. So of `final(append(xs, ys))`, where `final` calls itself and
asks for a list that is not empty, search does not see what the `append` comes to. What search does not find, a program
can test with an `if`, or prove by lemmas. Or else the call is the error `unproved-fact`, which says what was asked for,
what that comes to, and what is known.

```volute
import { laws }

within (i: i32, n: i32) {_: i < n} (i <= n) := laws.lt_le(i, n);
at_most (i: i32, n: i32) {_: i <= n} i32 := n - i;
space (i: i32, n: i32) i32 := if (i < n) (within(i, n); at_most(i, n)) else 0;
```

`within` is a *lemma*, a function that gives a fact. Its type says: for every `i` and `n`, if `i < n` then `i <= n`.
This is the other half of propositions as types. A function from values to proofs is a "for every" (Martin-Löf, "An
intuitionistic theory of types", 1972), and one from proofs to proofs is an "if". So a theorem is a function here, and
one that is never run: a call of it makes known what it says, from there to the end of the block, as in `space`. (Dafny
calls lemmas in the same way: Leino, "Automating induction with an SMT solver", 2012.)

Its body shows why, and is made of what every body is made of: calls of other lemmas, facts in between as in
`_: (a < b) := ();`, and an `if`, which shows the whole in each of its arms. `()` stands for "the rest follows". If
`min(a, b)` is `if (a < b) a else b`, then `min(a, b) <= a` has the proof `if (a < b) () else ()`. So a proof is never
used by its name: a program says which facts to use, and search finds the proof in them. So may any function in front of
a call that needs a fact, but it has to say what an `if` or an inner block is to show.

No program can look into an `i32`. So [library/laws.volute](library/laws.volute) begins with six theorems of the base,
three about the order of numbers and three about `+`, and proves others from them. Of the two above, `i + 1 < n` is
found once `laws.add_comm(i, 1)` is called, which says that `i + 1 = 1 + i`, and `a < c` once `laws.lt_lt_lt(a, b, c)`
is. A `match` proves nothing yet, so what takes a proof for each case of an enum has to wait. Nor does a lemma that
calls itself, which is the error `may-be-empty`: for a function that is not known to end the kernel is shown one of the
same type that does (stop 7), and here that one would be a proof.

[src/recursion.rs](src/recursion.rs) says which functions are known to end: those that give every call of themselves a
*part* of one of their parameters in its place, a field that a `match` on it binds. A value is made of values that were
there before it, so this comes to an end. The types that the function takes stay the same, and all else may change. No
other function that reaches itself is looked into, and `unproved-fact` says so. A fact names no step, since two calls of
a program need not give the same. What one gave can stand in a fact once it has a name. A proof has none: it is not run.

At first the statements are nodes as what they come to, and if that is not enough, in their own words too. These may
show what evaluation hides: `safe(p.x, n)` is `safe(j, n)` where `p.x` is `j`, but in
`if (p.x < n) below(p.x, n) else 0`, which it comes to, a proof is about `p.x`. And a name that they speak of is what it
is bound to, in the words of that. One that is too long to work out is its words alone.

Each statement goes to the kernel as the program has it, or it would believe a compiler that adds wrong. And it refuses
the program where search takes a wrong step. But that is an internal error, which tells a programmer nothing. So our own
evaluation takes each step first, and each line says which values it is about: the kernel only computes where one is
said to evaluate to another. On the way it may lay any two terms beside each other, as `1 < 2` beside `x < 5`, and count
a number down by ones until it is out of stack. So each operator on `i32` in the base waits until all its operands are
numbers, and what it gives is taken apart at once, which makes the kernel compute it. [tests/facts.rs](tests/facts.rs)
shows that it can do as much as `STEPS` allows, and that each row of `primitives` is right.

## 6. What a program does

A pure function is its result. `put` is not: what matters of it is that it ran, once, and after the call before it. A
function that acts so on the world asks for a *handler*, in square brackets: `[io: IO]`. We call it a program. `main`
is handed the `IO`, and a program hands its own on to those it calls, unwritten. A function without one has none to
hand on, so it can call no program: that is the error `pure-calls-program`.

In core a program is typed by what it gives when called, which is a *run*. `Run(i32)` is the type of the runs that give
an `i32` if they end. That is another type than `i32`, so nothing can take a run for a number, and two calls of one
program are not thought to give the same. A run is made in two ways. `Done` does nothing and gives a value. `Then` takes
a run, called a *step*, and what follows, which is a function of what the step gave: a result is in scope after its step
and nowhere else. The two make `Run` a *monad*, which Moggi found to be the shape that effects of all kinds share
("Notions of computation and monads", 1991).

The programmer writes neither. In `digits(n, next(), 3)` the elaborator takes the call of `next` out in front, as a
`Then`, and puts the variable it binds where the call stood. What stands to the left of a step is computed before it, so
it is bound in front too, with a `Let`. An `if` or a `match` with a step in an arm becomes a run as a whole, and the
step stays in the arm. Nothing is known of what a run gives, so a test `a and next()` is made again of `a` and the
result once the run is done, and its arms know both. So core has the steps in the order written, and both ways out of
core read that order there.

## 7. Who checks the checker

An elaborator grows large, so no proof rests on it. What it makes is handed to a kernel, a checker small enough to be
read on its own: the de Bruijn criterion (Barendregt and Geuvers, "Proof-assistants using dependent type systems",
2001). Ours is [nanoda](https://github.com/ammkrn/nanoda_lib), which implements the logic of Lean 4. Chris Bailey's
[Type Checking in Lean 4](https://ammkrn.github.io/type_checking_in_lean4/) explains it.

- [src/lean.rs](src/lean.rs) says what core is as Lean's declarations. [src/export.rs](src/export.rs) writes them in
  Lean's export format, and gives equal nodes one number, which the kernel demands.
- [base/Volute.lean](base/Volute.lean) defines what `if`, the operators and a lock are to the kernel, where Lean's
  library has nothing as small, and the theorems that proofs are made of. [base/roots.txt](base/roots.txt) names what
  every export starts from, and [base/generate.sh](base/generate.sh) has Lean write it.
- [src/kernel.rs](src/kernel.rs) calls nanoda, which checks each declaration by itself, on every thread of the machine.
  A refusal is always a mistake in this compiler. A build has `volute check` read the export in a process of its own,
  since where nanoda's stack ends its process does too. It is given up on when it had no answer for ten seconds, or
  longer for a large program. Both are for what no lock, explained below, helps against: of thirty functions that each
  call the one before twice, none calls itself, and yet the last takes a billion calls.

To the kernel all modules are one list of names, and one that is declared twice ends the compiler. What comes with a
definition is under its name: the recursor of a type `T` of the module `a`, explained below, ends in `T.rec`. So that no
function `rec` of a module `a/T` has it too, a module is a single part, `user/a/T`, with a `/` that no name in a program
has. After it come the binding and what the compiler adds. The given file is `user`, and the prelude `prelude`.

The kernel's functions take one argument each, so a function of two is one that gives another, and a call is applied to
its arguments one at a time. A type that is a parameter is an ordinary parameter, and a type an ordinary argument. So
the body of `or_else` is checked once, for every `T`, and that each call has the types that the elaborator found.

A definition is its value there: the kernel may put one for the other wherever it likes. If
`loop (n: i32) i32 := loop(n) + 1;` were a definition, `loop(0)` would equal `loop(0) + 1`, so `0` would equal `1`, and
from that everything follows. So one that reaches itself, and does not call itself on parts, is *opaque* to the kernel,
as Lean's `partial` makes it. The kernel is told that there is a function of that type, and is shown one, which never
runs. That one gives a parameter of the type, or else a value that needs none: `0`, `false`, or the first case of an
enum whose fields all have one. A type without one, as `enum {}` is, is the error `may-be-empty`, or a function that
never returns would prove anything. The body as written is a second declaration, `user.loop.1`, in which `loop` is the
opaque one: so the kernel still checks the types of the whole body, and never learns that the function is that body.

The kernel checks a program's body as it does any other. `Run` is a type with one value whatever the run did, so from a
run nothing follows about what it gives, and a program that calls itself is shown that one. What the kernel does check
is every type on the way: that each step gives what the rest takes, and that a pure function has no step in it. A
function of the host's is opaque, since there is no body to show. `IO` is opaque too: only `main` is handed one.

A lemma is a theorem to the kernel, and its proof is a function. Here is `within` of stop 5, but for its key, which is
explained below. `known` is what no program writes, the proof that a call hands to it, and it hands that on:

```lean
theorem user.within (i n : Int32) (known : lt i n = true) : le i n = true := laws.lt_le i n known
```

A law of the library is a theorem too, whose proof is the constant of the base in its row. The kernel keeps statements
apart from the types of values, in `Prop`, and any two proofs of one statement are equal to it (de Bruijn, "A survey of
the project Automath", 1980). So it does not matter which proof search finds.

To the kernel an enum is an *inductive type*: each case is a function from its fields to the enum. A struct is one of a
single case, and the kernel can take a field out again. One with parameters is declared once, and each of its cases
takes the type's arguments before the fields. A typeclass is a struct like any other there, an `impl` is a function from
what it asks for to that struct, and what search found is an argument. An extern of `"volute"` that is no law is a
definition, whose value is the constant of the base in its row, so the kernel compares their types. An inductive type is
declared with its *recursor*, the one function on it that the kernel knows how to compute, and all others are made of
it. For a list it takes what to give for the empty one, and what to give for a longer one from its head, its tail, and
what the recursor gave for the tail. It is recursion on the parts of a value, which always ends, and proof by induction
is the same function giving a proof (Coquand and Paulin, "Inductively defined types", 1990; Dybjer, "Inductive
families", 1994, says what the recursor of any such type is). The kernel works it out as well, and compares. It wants
the recursor sent so that an export says everything that a proof may use. A box is nothing to it: it is told that
`Arc(T)` is `T`, and that `arc.new` and `arc.get` give back what they take. Who else holds a value is no property of the
value. So a list there is a type that holds itself directly, which is the form that the kernel knows.

[src/recursor.rs](src/recursor.rs) makes recursors, also for types that hold themselves or each other. In
`Tree := { children: Arc(List(Tree)) }` the tree holds itself inside a *container*, and to go through a tree is to go
through such lists too. So the kernel makes one group of the tree and the container at that argument, and so does
`members`. Beside each recursor it makes the same for that type alone, `T.1`, which is what a `match` calls: a recursor
also wants arms for the other types of its group. [tests/recursors.rs](tests/recursors.rs) has the kernel accept
containers that no program can write yet.

A function that calls itself on parts is the recursor of the type that it goes through (Giménez, "Codifying guarded
definitions with recursive schemes", 1995). The arm for a case is the whole body, where the parameter is that case, a
`match` on it is the arm that it has there, and a call of the function is what the recursor gave for the part. What the
recursor gives is itself a function, of the other parameters, since those may change. Here is `length`, where `add` is
`+`, and `length_tail` is what the recursor gave for the tail:

```lean
def user.length.1 (key : Key) (T : Type) (xs : List T) : Int32 :=
  user.List.1 T (fun xs => Int32) (nil := 0) (cons := fun head tail length_tail => add 1 length_tail) xs
def user.length (key : Key) : (T : Type) → List T → Int32 := locked key (user.length.1 key)
```

The second is what all others name. It is behind a *lock*, because the kernel computes more than it is asked to. To find
out whether two terms are equal it lays parts of them beside each other, also parts that are not equal, and to see that
they differ it works both out, without a limit. That `length` ends is no help: on a list of a million it ends after a
million steps, and a function that calls itself twice may take longer than anybody waits. No one asked for the result,
only the two stood beside each other. So the kernel cannot look into a function that calls itself, unless a proof opens
the lock:

```lean
structure Key where
  turns : Bool
  does : true = turns
def locked (key : Key) (it : R) : R := match key with | ⟨_, rfl⟩ => it
```

A key is a `bool` with a proof that it is `true`, and `locked` is a `match` on that proof, with `it` in its one arm. No
key can be made but one that turns, so what is behind a lock is equal to what is in front of it. But that is a theorem,
and not something that the kernel computes, since a `match` on a variable has no value. And the key is a variable: every
definition of a program is a function of a key, and hands it on to all that it names. So whatever an export says, it
says of any key at all, and every lock in it stays shut.

Who opens a lock, and when? It is done in two places, each by a theorem of the base.

The first is where such a function is declared. By `unlocked`, what is so of a value is so of it behind a lock. With it
`recursive` in `lean` proves once what the function gives for each case. The locks in its body stay shut:

```lean
theorem user.length.1.1 (key : Key) (T : Type) (head : T) (tail : List T) :
    user.length key T (cons head tail) = add 1 (user.length key T tail) :=
  unlocked key (user.length.1 key) (fun length => length T (cons head tail) = add 1 (length T tail)) rfl
```

This is the *case* of stop 5, by which a proof goes on where a list is known but for its end. On its right is the body
as written: how such a function is put together is clever enough to be wrong, and here the kernel says that it is not.

The second is a line of a proof, the *open lock* of stop 5, and it opens every lock in one value. By `by_opening`, two
values that are the same with the key that turns are the same with any. That the length of a table is 25 is
`by_opening (fun key => user.length key T table) (fun key => 25) rfl key`, and the `rfl` says that with the key that
turns the one computes to the other. Here, and nowhere else, the kernel runs a loop. The search writes such a line only
of a value that names no variable, and only once our own evaluation has come to its end within `STEPS`.
[tests/facts.rs](tests/facts.rs) puts a loop wherever a program can, and sees that the kernel does not run it.

A function that does not call itself has no lock, and one hole is left there. Of some twenty such functions, each of
which calls the one before it twice, the last makes a million calls. In a fact it can send the kernel out of its stack,
and that is an internal error where there should be an `unproved-fact`.

To keep a definition from the checker until a proof asks for it is not new. Gonthier's SSReflect, for Coq, has it as
`locked_with`, whose key is of the type `unit`. In "Controlling unfolding in type theory" (Gratzer, Sterling, Angiuli,
Coquand and Birkedal, 2022) a definition is equal to its body under a proposition of its own, which is this key as a
part of the logic, and Agda has it as `opaque` and `unfolding`.

[tests/kernel.rs](tests/kernel.rs) has the kernel refuse what a mistake of ours could send it: a wrong type, the arms of
an `if` or a `match` or the arguments of a call in each other's place, what one step gives where another's result is
wanted, one instance for another, the proof of another fact, a proof by evaluation of what is false, a lemma or a law at
another statement than its proof's, a step in a pure definition, what a function gives that is not known to end, one
that calls itself on parts and is not what its body says, and a look behind a lock with a key that may not turn.

## 8. What a running program needs

[src/ir.rs](src/ir.rs) and [src/specialize.rs](src/specialize.rs). Every intermediate result gets a name, which is
A-normal form (Flanagan, Sabry, Duba and Felleisen, "The essence of compiling with continuations", 1993). Facts are
gone, a match is a `Switch`, a `Then` is the step's call and then the rest, and a function's parameters are its first
locals. A constant is a function of no parameters that is called once, when the program starts. The order of the groups
is the order to compute the constants in: one comes after every constant it uses, also through the functions it calls.

A term is lowered with a target: its value is returned, or put in a local. So a call whose value is returned is known
where it is met, also in the arm of an `if`, and becomes a `Tail`. A loop is a function that ends by calling itself, and
it runs in constant stack because `emit` writes every `Tail` as WebAssembly's `return_call`, which gives up the caller's
place on the stack.

A type is its leaves, the numbers of the machine that a value of it is. [src/layout.rs](src/layout.rs) lists them: an
`i32` is one, a `bool` is one, and a struct is the leaves of its fields, in order, also where a field is a struct. An
enum is a *tag*, the number of the case, and then leaves that the cases share: each case's fields start at the first,
and those that a case does not need are 0. So `Shape` with a circle of one number and a rectangle of two is three
leaves. A text is three leaves of 64 bits: the address of its bytes, how many there are, and the address of the block
they lie in, which is 0 for a text written in the program. A leaf that an `i32` of one case shares with an address of
another has 64 bits. A box is one leaf, the address of what is in it, whatever that is. `unit` has no leaves, and
neither has a handler. A `match` is a `Switch` on the tag, which `emit` writes as a jump through a table, or as an `if`
where there are two cases. A type of one case needs no tag, which is why a struct has none. In a function a value is a
WebAssembly local for each leaf, a call takes and gives leaves, and a constant is a global for each. So making a struct
and reading a field only move leaves. Memory holds the bytes of texts, and what is in a box.

A value of `List := { head: i32, tail: List };` would be its head, and then all the leaves of another list, without end.
`layout` meets such a type while it lists its leaves, and that is the error `no-size`. With `tail: Arc(List)` the walk
stops at the box. A type that nothing in the running program holds is not laid out, so its size is not asked for.

In memory a struct lies as C lays it out: each field at the next multiple of its alignment, a `bool` in one byte, an
`i32` in four and an address in eight. An enum of several cases is C's struct of the tag and the shared leaves. So every
leaf has one place whatever the case, and a value is read and written without a look at its tag.

`Option(i32)` is two leaves and `Option(Text)` is four, so to the machine they are two types. `specialize` enters a type
in `ir` when something first has it, once for each choice of its arguments, and finds it again by its value:
`Twice(i32)`
and `Pair(i32, i32)` are one entry. A function that gives a type is run while compiling, and nothing is left of it.

`or_else` at `i32` and at `Text` takes different leaves, so it is two functions. A function is copied for each choice of
its type arguments, when a call first asks for that choice, beginning with the constants and `main`. The copy is in the
table before its body is lowered, so one that calls itself at the same types finds itself there. In the copy each `T` is
a type like any other, and no parameter is left of it. This is monomorphization. A function that calls itself at a type
made of its own `T` would be copied without end, which the kernel does not mind and the machine would. So it is the
error `endless-copies` when a function is copied more than eight times in one chain of calls, for types that do not
shrink. A comparison of a pair in a pair may go as deep as the type does.

An instance is known while compiling too, so a function is copied for each instance as for each type. In a copy `a` is an
`impl`, and `a.area(it)` calls the function that the `impl` holds, directly. `held` finds it. Where that function only
passes on what it takes, as `{ add := i32_add }` does, `held` gives the one that it calls: so `1 + 2` is one
instruction, as if there were no classes.

## 9. Who frees memory

A box is made by `arc.new`, and nobody says when it is done with. So each has a *count* of those that hold it: the
locals, the constants, and the other boxes. To *retain* a value is to add one to the count of each box in it, and to
*release* it is to take one away. A box whose count comes to 0 is freed, after which what was in it is released too. A
value is made of values that were there before it, so no box ever holds itself, and counting frees them all.

The plain way to count is to retain a value at each copy, and to release every local where its block ends. Then a box is
kept longer than it is needed. And a function that ends by calling itself is no loop, since it still has its locals to
release after the call. [src/perceus.rs](src/perceus.rs) writes where the counts change, into `ir`, by the rules of
Perceus (Reinking, Xie, de Moura and Leijen, "Perceus: garbage free reference counting with reuse", 2021). A function
owns what it is passed. Every local that may hold a box is held once, from where it is made to the last thing that uses
it, which takes it over. So the pass goes through a block backward, with the set of locals that something later still
needs:

- A use that takes a local over is its last if nothing later needs it, and then no count moves. Otherwise the local is
  retained first. In `{ left := box, right := box }` the box is retained once.
- Reading a field, or what is in a box, gives a value that something else holds. It is retained if it is needed, and what
  it was read from is released if that was the last use.
- What only one arm of a `Switch` uses, every other arm releases first.

`origin` is the table of which form does which, and the rest of the file is the walk. A tail call stays the last thing a
function does, since all that it does not pass on was released before it. A loop that builds a list moves no count at
all: each step takes over the list so far. The paper goes on from here, to use a freed box again for the next one that
is made.

[src/helpers.rs](src/helpers.rs) has what is the same in every module, written as WebAssembly. In front of what a box
holds are its size and its count. The allocator keeps a list of the free blocks of each size, each with the address of
the next, and otherwise takes the next bytes that were never used. Counts change by one atomic instruction, so that
threads can share a box one day. A count that was already below 1 is a mistake of the compiler, and stops the program.

Which boxes are in a value depends on its type, and for an enum on its case, so [src/emit.rs](src/emit.rs) writes a
function to retain and one to release each type that may hold a box. A list of a million is a million boxes, each held
by the one before. Its release must not take a million frames of the stack, so the last thing that a release calls, it
calls by a tail call. A plain call only deepens the stack where it comes back to the same type, as the calls for a
tree's children do. So `released` in `layout` puts the fields that lead back to the type last, whatever order they are
declared in. A tree has two, and one of them is released by a plain call: a tree is dropped in as much stack as it is
deep on the sides that are not last.

When `main` has returned, no box should be held. The module counts how many are, and
[runtime/main.mjs](runtime/main.mjs) complains if any is left. No transcript may have that line, so every program in
`tests/programs` is also a test that nothing leaks. [tests/counts.rs](tests/counts.rs) takes a release out of a program,
and a retain, and shows that both are seen.

## 10. Bytes

- [src/wasm.rs](src/wasm.rs): a module as data, then its bytes.
- [src/emit.rs](src/emit.rs): `ir` as such a module, with the functions of `helpers` and those for each type in front.
  Two of `helpers` divide without trapping.
- [src/package.rs](src/package.rs): the npm package around it, with its JavaScript,
  [runtime/main.mjs](runtime/main.mjs) and [runtime/program.mjs](runtime/program.mjs).
- [runtime/node.mjs](runtime/node.mjs): what `extern` names, as Node supplies it. A value crosses to the host as its
  leaves. JavaScript's numbers are floats, so `emit` writes a function around each import that makes an address or a
  length one, and back. `put` is handed an address and a length, and reads the bytes out of the module's memory.

## 11. Worked examples

Each program in [tests/programs](tests/programs) has a claim for a name, and its whole transcript beside it. One of
several files is a directory, and its `main.volute` is the file that the compiler is given.
[tests/programs.rs](tests/programs.rs) builds and runs them all. Where `main` gives a number, it also asks the kernel
to prove that `main` equals the number that came out of Node, so that the two ways out of core cannot drift apart. It
does not ask where `main` reaches an opaque function, whose value the kernel does not know. It finds that in the export,
and the transcript then says `not compared: main reaches an opaque function`, so that no program stops being compared
unseen. A `main` with a handler is a run, of which the kernel knows nothing, and its transcript has a line of its own.

Start with [hello_world](tests/programs/hello_world.volute) and
[main_returns_its_status](tests/programs/main_returns_its_status.volute), then
[a_block_binds_in_order](tests/programs/a_block_binds_in_order.volute),
[a_function_is_called_with_its_arguments](tests/programs/a_function_is_called_with_its_arguments.volute) and
[a_constant_may_call_a_function_that_uses_a_constant](tests/programs/a_constant_may_call_a_function_that_uses_a_constant.volute).
Structs are in [a_struct_in_a_struct_is_its_leaves](tests/programs/a_struct_in_a_struct_is_its_leaves.volute), and enums
in [every_case_is_made_and_matched](tests/programs/every_case_is_made_and_matched.volute). A type that takes a type is in
[a_type_function_makes_a_type_for_each_argument](tests/programs/a_type_function_makes_a_type_for_each_argument.volute),
and a function that does in
[a_type_is_inferred_from_an_argument](tests/programs/a_type_is_inferred_from_an_argument.volute).
An instance is found in
[an_instance_is_found_by_its_result_type](tests/programs/an_instance_is_found_by_its_result_type.volute), and a program
has its own `+` in
[an_operator_is_its_classes_function](tests/programs/an_operator_is_its_classes_function.volute). Modules begin with
[a_name_is_reached_through_its_module](tests/programs/a_name_is_reached_through_its_module/main.volute). A loop is
[a_function_calls_itself_in_the_arm_of_an_if](tests/programs/a_function_calls_itself_in_the_arm_of_an_if.volute). Then
[quotients](tests/programs/at_the_edges_of_i32/quotients.volute), which divides every pair of the numbers where an `i32`
goes wrong. The order of steps is in
[calls_run_in_the_order_written](tests/programs/calls_run_in_the_order_written.volute). A list, built and summed by two
loops, is in
[a_million_boxes_are_built_and_summed_in_constant_stack](tests/programs/a_million_boxes_are_built_and_summed_in_constant_stack.volute),
and one box that two lists share in
[a_shared_tail_is_counted_twice_and_freed_once](tests/programs/a_shared_tail_is_counted_twice_and_freed_once.volute).
For facts, begin with
[the_else_arm_knows_the_test_failed](tests/programs/the_else_arm_knows_the_test_failed.volute),
[equals_are_put_for_equals_both_ways](tests/programs/equals_are_put_for_equals_both_ways.volute) and
[an_unproved_fact_prints_its_goal_and_scope](tests/programs/an_unproved_fact_prints_its_goal_and_scope.volute), for
`a = b` with [equals_are_put_for_equals_at_any_type](tests/programs/equals_are_put_for_equals_at_any_type.volute) and
[addition_has_its_laws](tests/programs/addition_has_its_laws.volute), and for lemmas with
[a_lemma_gives_its_callers_a_fact](tests/programs/a_lemma_gives_its_callers_a_fact.volute) and
[each_arm_of_a_lemma_shows_what_the_whole_says](tests/programs/each_arm_of_a_lemma_shows_what_the_whole_says.volute).
A fact about a list is in [a_list_is_known_to_be_sorted](tests/programs/a_list_is_known_to_be_sorted.volute), and the
edge of what is known in [a_part_of_a_part_is_not_a_part](tests/programs/a_part_of_a_part_is_not_a_part.volute).
