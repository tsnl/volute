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
                                         └──specialize──► ir ──emit──► module ──wasm──► bytes ──package──► DIRECTORY
                                                          └──layout──► leaves, for emit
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
prelude comes first, and is the one module whose names need no prefix.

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
times: as a constant of the kernel's, as instructions, and as what `evaluate` makes of two numbers. Only
[prelude.volute](prelude.volute) names a row, in an `extern` from `"volute"`, which also says its type.

## 4. Filling in what was left out

The elaborator is nine files, each of which uses only those before it. [src/scope.rs](src/scope.rs) holds the variables
in scope, and what is bound in front of a term. [src/signature.rs](src/signature.rs) is what a call needs to know of a
function, and puts its parameters in the order that core binds them in. [src/unify.rs](src/unify.rs) finds the types that
a program leaves out. [src/known.rs](src/known.rs) says what is known of the program so far: its names, its signatures,
its types and their cases. It is asked and never elaborates, so it can be read first. [src/search.rs](src/search.rs)
finds instances, and [src/prove.rs](src/prove.rs) proofs.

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

`or_else(Option.Some {value := 42}, 0)` does not say what `T` is in `or_else (option: Option(T), fallback: T) {T: Type}
T`. The elaborator puts an *unknown* there, which stands for a type that is still to be found. It is found by comparing.
To *unify* two types is to find what their unknowns must be for the two to be one type, or that nothing makes them one
(Robinson, "A machine-oriented logic based on the resolution principle", 1965). `Option(_)` and `Option(i32)` are one
type
if the unknown is `i32`, and `Option(_)` and `i32` never are. An unknown is also never a type that it is itself part of,
which would have no end: that is the *occurs check*. Our types are only names applied to types, so there is one best
answer, or none. Where types hold functions, finding one is harder (Miller, "A logic programming language with
lambda-abstraction, function variables, and simple unification", 1991; Kovács's
[elaboration-zoo](https://github.com/AndrasKovacs/elaboration-zoo) teaches it).

A call is worked out in this order:

1. Each type that the call leaves out becomes an unknown.
2. The type expected of the call is unified with the one that the function gives.
3. The arguments are elaborated from left to right, and the type of each is unified with its parameter's. One written
   `{x := 1, y := 2}` cannot be read before its type is known. If that is still an unknown, it waits until the others
   are done. It is computed in its turn all the same: its place is kept, as a variable whose value comes later.

4. Each instance that the call leaves out is searched for by its type.

A construction is worked out in the same way, with its fields for arguments: so `Option.Some {value := 42}` is an
`Option(i32)`, though it names only `Option`. An unknown may stay open when its own call is done, as that of
`Option.None` does in `or_else(Option.None, 0)`, until the `0`. What a statement leaves out, the statement has to say:
one that is still open at its end is the error `cannot-infer`. The terms made before then have the unknown in them, and
when a definition is done `fill` writes what was found in its place.

A struct or an enum that reaches itself is an error too, `no-size`: a value of `List := {head: i32, tail: List};` would
hold another,
and so on without end. The definitions decide it, whatever the types are applied to. `Grow (T: Type) Type := {next:
Grow(Pair(T, T))};` would make a new type at each step, and following it would never come back to one already seen, but
`Grow` names `Grow`, which is seen at once. What is left are types that name only those defined before them. So running
a type always ends, and so does every walk through what it holds.

A construction may give its fields in any order, and they are computed in that order. So each value is bound to a
variable, and the struct is made of the variables. Where a construction does not name its struct, the expected type
does. A case of an enum is made in the same way.

The arms of a `match` are laid against the cases one after another. An arm that finds its case taken can never run, and
a case that is left when the arms end has none: both are errors, found where the match is put together.

How does a generic function add two values, when it does not know their type? It asks for the function that does.

- A **typeclass** is a struct whose fields are functions, for some type: `Area (T: Type) Type := {area: Fn (it: T) i32};`.
- An **instance** is a value of that struct, and `impl area_square: Area(Square) := {area (it) := it.side * it.side};`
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
```

`below` asks for a *fact*: that `i < n`. A `bool` that stands for a type is the statement that it is `true`. So a
statement is a type, and what has that type is a proof of it. A statement that is false is a type without values. This
is called propositions as types (Howard, "The formulae-as-types notion of construction", written in 1969 and printed in
1980), and it is why a checker of types can check proofs. Here it means that a function which asks for a fact is a
function with one more parameter, and that no call of `below` is made without a proof that `i < n`. When the program
runs nothing is left of a proof: it has no leaves, and adds no copy.

No one writes the proof. The compiler looks for one at the call:

1. It evaluates the statement, with what the call is given for `i` and `n`. If that gives `true`, evaluation is the
   proof. `below(3, 45)` needs nothing more.
2. Otherwise it goes through what is known at the call, the nearest first. Those are the facts that the calling
   function asks for itself, and each test that the call is in an arm of. A test is taken apart. If `a and b` is true
   both sides are, and if `a or b` is false neither side is true. If `!a` is true `a` is false. If `n <= i` is false,
   `i < n` is true, which is the proof in `room`, and a goal `!(n <= i)` is proved where `i < n` is true. In an arm
   that is never taken, as that of `if (false and i < n)`, there is a proof of anything.
3. Otherwise the call is the error `unproved-fact`, which says what was asked for and what is known.

Search does nothing else. It has no arithmetic: `i + 1 < n` is not found where `1 + i < n` is known, nor `a < c` where
`a < b` and `b < c` are. Nor does it put a goal `a and b` together from its sides, so a function asks for two facts
instead, as `{_: a, _: b}`. And `a and b and c` is made as `a and (b and c)`: it gives `b and c`, but not `a and b`,
which takes parentheses. What it cannot find, a program can test with an `if`.

Two statements are one when they evaluate to the same term. For this `evaluate` runs values too, and not only types.
What it does not know stays in the term: `x + 1` waits for `x`, and a `match` on an unknown value is kept with each of
its arms evaluated. A function that calls itself is not looked into, since the kernel does not know what it gives
either. So whatever `evaluate` finds, the kernel finds too. The work for one statement has a limit, `STEPS`, and a goal
that needs more is not proved, not even by a test of the same locals, since a local is what it is bound to. A function
that takes the value as a parameter can test it. [tests/facts.rs](tests/facts.rs) shows that the kernel can do as much,
and that each row of `primitives` gives the number that the kernel computes.

A proof is a term like any other, and stop 7 says who checks it. So search is not trusted: if it takes the wrong fact,
the kernel refuses the program. But that is an internal error, which tells a programmer nothing, and the kernel has no
limit such as `STEPS`: on a statement that needs more it may work for minutes. So `prove` gives a proof only where its
own evaluation has shown that it is one. Every step of a proof is a theorem of [base/Volute.lean](base/Volute.lean), and
is given its statement evaluated, so the kernel is asked to compare what is written only with what it evaluates to. On
the way it still lays parts of one beside parts of the other, and those can be any two terms: `5 - 1` beside `x`, or
`1 < 2` beside `x < 5`. There it could count a number down by ones, until it is out of stack. So no operator on `i32`
in the base lets it. Each waits until all its operands are numbers, and what it gives is taken apart at once, which
makes the kernel compute it.

A fact names no step, since two calls of a program need not give the same. The result of one can be named in a fact
once a binding gives it a name.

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

- [src/lean.rs](src/lean.rs) writes core as Lean's declarations, in Lean's export format. It gives equal nodes one
  number, which the kernel demands.
- [base/Volute.lean](base/Volute.lean) defines what `if` and the operators are to the kernel, where Lean's
  library has nothing as small, and the theorems that proofs are made of.
- [base/roots.txt](base/roots.txt) names what every export starts from, and [base/generate.sh](base/generate.sh) has
  Lean write it.
- [src/kernel.rs](src/kernel.rs) calls nanoda. A refusal is always a mistake in this compiler.

To the kernel all modules are one list of names, and one that is declared twice ends the compiler. A name there has
parts, and what comes with a definition is under its name: the recursor of a type `T`, which is explained below, is
`T.rec`. If a type `T` of a module `a` were `a.T`, a function `rec` of the module `a/T.volute` would have its recursor's
name. So a module is a single part, `user/a/T`, with a `/` that no name in a program has. The first part then says the
module, the second the binding, and what the compiler adds comes after those two. The given file is `user`, and the
prelude `prelude`.

The kernel's functions take one argument each, so a function of two is one that gives another, and a call is applied to
its arguments one at a time.

To the kernel a definition is its value: it may put one for the other wherever it likes. If `loop (n: i32) i32 :=
loop(n) + 1;` were a definition, `loop(0)` would equal `loop(0) + 1`, so `0` would equal `1`, and from that everything
follows. Nothing here checks that a function ends, so one that reaches itself is *opaque* to the kernel, as Lean's
`partial` makes it. The kernel is told that there is a function of that type, and is shown one to prove it. That one
gives a
parameter of the type, or else a value that needs none: `0`, `false`, or the first case of an enum whose fields all have
one. So `loop (x: T) {T: Type} T := loop(x);` is shown to have the type of a function that gives its `x`. That one never
runs, and the kernel uses nothing of it but its type. The elaborator finds the value, and a type
without one, as `enum {}` is, is the error `may-be-empty`: else a function that never returns would prove anything. The
body as written is a second declaration, `user.loop.1`, in which `loop` is the opaque one: so the kernel still checks
the types of the whole body, and never learns that the function is that body.

The kernel checks a program's body as it does any other. `Run` is a type with one value whatever the run did, in
[base/Volute.lean](base/Volute.lean), so from a run nothing follows about what it gives, and a program that calls itself
needs no value of its result's type to be shown: the one run will do. What the kernel does check is every type on the
way: that each step gives what the rest takes, and that a pure function has no step in it. A function of the host's is
opaque, since there is no body to show. `IO` is opaque too, so that no term but the one `main` is handed is an `IO`.

A type that is a parameter is an ordinary parameter to the kernel, and a type an ordinary argument. It checks the body
of `or_else` once, for every `T`, and that each call has the types that the elaborator found.

To the kernel an enum is an *inductive type*: each case is a function from its fields to the enum. A struct is one of a
single case, and the kernel can take a field out again. One with parameters is declared once, and each of its cases
takes the type's arguments before the fields. A typeclass is a struct like any other there, an `impl` is a function
from what it asks for to that struct, and what search found is an argument. An extern of `"volute"` is a definition:
its type is what the prelude says, and its value the constant of the base in its row, so the kernel compares the two.
An inductive type is declared with its *recursor*, the one function on it that the kernel knows how to compute, and all
others are made of it. A recursor takes an arm for each case. For a list these are what to give for the empty one, and
what to give for a longer one from its head, its tail, and what the recursor gave for the tail. It is recursion on the
parts of a value, which always ends, and proof by induction is the same function giving a proof. Dybjer worked out what
the recursor of any such type is ("Inductive families", 1994). The kernel works it out as well, and compares. It wants
the recursor sent so that an export says everything that a proof may use.

[src/recursor.rs](src/recursor.rs) makes recursors, for more types than a program can write yet: holding themselves or
each other, or held in a container. Beside each it makes the function that a `match` calls, which
takes an arm for each case of that type alone: a recursor also wants arms for the other types of its group, and gives
each arm what it made of the parts, and writing that function once keeps both out of every `match`.
[tests/recursors.rs](tests/recursors.rs) has the kernel accept each kind of type.

[tests/kernel.rs](tests/kernel.rs) shows the kernel refusing a wrong type, and the arms of an `if` or a `match`, or the
arguments of a call, in each other's place, a call at another type than its argument's, and what one step gives where
another's result is wanted. It refuses one instance in another's place, where what they give differs. It refuses the
proof of one fact for another, and a proof by evaluation of what is false. It refuses a step as the value of a pure
definition, and to say what a function that reaches itself gives.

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
`i32` is one, and a struct is the leaves of its fields, in order, also where a field is a struct. An enum is a *tag*,
the number of the case, and then leaves that the cases share: each case's fields start at the first, and those that a
case does not need are 0. So `Shape` with a circle of one number and a rectangle of two is three leaves. A text is three
leaves of 64 bits: the address of its bytes, how many there are, and the address of the block they lie in, which is 0
for a text written in the program. A leaf that an `i32` of one case shares with an address of another has 64 bits.
`unit` has no leaves, and neither has a handler. A `match` is a `Switch` on the tag, which `emit` writes as a jump
through a table, or as an `if` where there are two cases. A type of one case needs no tag, which is why a struct has
none. In a function a value is a WebAssembly local for each leaf, a call takes and gives leaves, and a constant is a
global for each. So making a struct and reading a field only move leaves, and memory holds nothing but the bytes of
texts.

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
passes on what it takes, as `{add := i32_add}` does, `held` gives the one that it calls: so `1 + 2` is one instruction, as
if there were no classes.

## 9. Bytes

- [src/wasm.rs](src/wasm.rs): a module as data, then its bytes.
- [src/emit.rs](src/emit.rs): `ir` as such a module. It also writes the two functions that divide without trapping.
- [src/package.rs](src/package.rs): the npm package around it, with its JavaScript,
  [runtime/main.mjs](runtime/main.mjs) and [runtime/program.mjs](runtime/program.mjs).
- [runtime/node.mjs](runtime/node.mjs): what `extern` names, as Node supplies it. A value crosses to the host as its
  leaves. JavaScript's numbers are floats, so `emit` writes a function around each import that makes an address or a
  length one, and back. `put` is handed an address and a length, and reads the bytes out of the module's memory.

## 10. Worked examples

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
[calls_run_in_the_order_written](tests/programs/calls_run_in_the_order_written.volute). For facts, begin with
[the_else_arm_knows_the_test_failed](tests/programs/the_else_arm_knows_the_test_failed.volute) and
[an_unproved_fact_prints_its_goal_and_scope](tests/programs/an_unproved_fact_prints_its_goal_and_scope.volute).