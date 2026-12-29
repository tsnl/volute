# A guided reading

The compiler is small enough to read from start to finish. This is the order: the order in which a program goes
through it, with each form of the program before the code that makes it. A stop is added with the code it is about.

## 0. Run it

```sh
cargo run -- build tests/programs/main_returns_its_status.volute target/out
node target/out/main.mjs; echo $?
```

`target/out` is an npm package. Beside it is `target/out.ndjson`, what the kernel was asked to check.

## 1. The map

```text
text ──syntax──► tree ──elab──► core ──┬──lean──► export ──kernel──► yes / no
                                       └──specialize──► ir ──emit──► module ──wasm──► bytes ──package──► DIRECTORY
```

[src/main.rs](src/main.rs) is this picture as code: `build` has a line for each arrow.

- **The tree** is tree-sitter's own. Nothing of ours is built on top of it.
- **Core** has one kind of term for values and types. Everything that the programmer left out is written there.
- **The export** is core again, as declarations of Lean 4, for a checker that this repository does not contain.
- **`ir`** is what is left to run: no proofs, no types to work out, and a name for every result.
- **The module** is WebAssembly as data. Only its encoder knows how the standard spells it.

A mistake in a program is a `Diagnostic`, with an id, a place and a message: [src/report.rs](src/report.rs).

## 2. Text to tree

[tree-sitter-volute/grammar.js](tree-sitter-volute/grammar.js) is the whole syntax of the language, more than the
compiler handles yet. tree-sitter generates a parser in C from it, which [src/syntax.rs](src/syntax.rs) binds. The
grammar's names for the nodes that the compiler asks for are written once, there.

## 3. What a term is

[src/core.rs](src/core.rs). It holds data and no behaviour, as every file of a form does. A variable is a number, how
many binders lie between it and its own, so nothing is ever renamed (de Bruijn, "Lambda calculus notation with nameless
dummies", 1972).

An `if` is a match on a `bool`, as `and` and `or` are, and each arm binds the fact that the test came out its way.
Nothing uses the fact yet.

A definition is a function if its type is an `Fn`, even one of no parameters, and a constant otherwise. A call names the
function and has an argument for each of its parameters.

[src/primitives.rs](src/primitives.rs) is the table of what no program can define. Each row says one operation twice: as
a constant of the kernel's, and as instructions.

## 4. Filling in what was left out

[src/elab.rs](src/elab.rs), the elaborator. `infer` finds the type of an expression, and `check` is told the type to
expect, which goes down to the expression that gives the value. Going between the two is bidirectional typing
(Dunfield and Krishnaswami, "Bidirectional typing", 2021).

Bindings may come in any order. A function states its whole type, so every signature is read before any body, and a call
is checked against the signature alone. Then each definition is elaborated when something first names it, so every
definition of core comes after those it uses, and a name that is met while it is being elaborated needs itself.

A form that the compiler does not handle yet is the diagnostic `not-yet`.

## 5. Who checks the checker

An elaborator grows large, so no proof rests on it. What it makes is handed to a kernel, a checker small enough to be
read on its own: the de Bruijn criterion (Barendregt and Geuvers, "Proof-assistants using dependent type systems",
2001). Ours is [nanoda](https://github.com/ammkrn/nanoda_lib), which implements the logic of Lean 4. Chris Bailey's
[Type Checking in Lean 4](https://ammkrn.github.io/type_checking_in_lean4/) explains it.

- [src/lean.rs](src/lean.rs) writes core as Lean's declarations, in Lean's export format. It gives equal nodes one
  number, which the kernel demands.
- [base/Volute.lean](base/Volute.lean) defines what `if` and some of the operators are to the kernel, where
  Lean's library has nothing as small.
- [base/roots.txt](base/roots.txt) names what every export starts from, and [base/generate.sh](base/generate.sh) has
  Lean write it.
- [src/kernel.rs](src/kernel.rs) calls nanoda. A refusal is always a mistake in this compiler.

The kernel's functions take one argument each, so a function of two is one that gives another, and a call is applied to
its arguments one at a time.

[tests/kernel.rs](tests/kernel.rs) shows the kernel refusing a wrong type, and the arms of an `if` or the arguments of a
call in each other's place.

## 6. What a running program needs

[src/ir.rs](src/ir.rs) and [src/specialize.rs](src/specialize.rs). Every intermediate result gets a name, which is
A-normal form (Flanagan, Sabry, Duba and Felleisen, "The essence of compiling with continuations", 1993). Facts are
gone, a match is a `Switch`, and a function's parameters are its first locals. A constant is a function of no parameters
that is called once, when the program starts. The order of the definitions is the order to compute the constants in: one
comes after every constant it uses, also through the functions it calls.

## 7. Bytes

- [src/wasm.rs](src/wasm.rs): a module as data, then its bytes.
- [src/emit.rs](src/emit.rs): `ir` as such a module. It also writes the two functions that divide without trapping.
- [src/package.rs](src/package.rs): the npm package around it, with its JavaScript,
  [runtime/main.mjs](runtime/main.mjs) and [runtime/program.mjs](runtime/program.mjs).

## 8. Worked examples

Each program in [tests/programs](tests/programs) has a claim for a name, and its whole transcript beside it.
[tests/programs.rs](tests/programs.rs) builds and runs them all. Where `main` gives a number, it also asks the kernel
to prove that `main` equals the number that came out of Node, so that the two ways out of core cannot drift apart.

Start with [main_returns_its_status](tests/programs/main_returns_its_status.volute), then
[a_block_binds_in_order](tests/programs/a_block_binds_in_order.volute),
[a_function_is_called_with_its_arguments](tests/programs/a_function_is_called_with_its_arguments.volute) and
[a_constant_may_call_a_function_that_uses_a_constant](tests/programs/a_constant_may_call_a_function_that_uses_a_constant.volute).
Then
[quotients](tests/programs/at_the_edges_of_i32/quotients.volute), which divides every pair of the numbers where an `i32`
goes wrong.
