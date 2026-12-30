# Volute

A proof assistant and pure functional language for everyday programs, being rewritten from scratch.

-   **Rust**, small, and readable from start to finish.
-   **nanoda is the trusted core.** The compiler writes declarations in Lean's export format, and nanoda, a Rust
    implementation of Lean 4's kernel, checks them after the base (`base/`). A proof rests on those two and on
    `src/kernel.rs`, which hands nanoda each declaration; the rest of the compiler can be wrong without a false proof
    being accepted.
-   **tree-sitter parses**, so that one grammar serves the compiler and the Zed extension.
-   **WebAssembly is the output.**
-   **No library code is carried over.** The previous compiler, its libraries and its language reference are on
    `archive/main-v9`, to read for what they teach. The new language's reference will come with its compiler.

## Onboarding

Building and testing need `rustup`, which installs the toolchain that `rust-toolchain.toml` pins, a C compiler, and
Node 24 or later. On NixOS, `nix-shell` has all three, and what the scripts under `editors/zed` need. `TOUR.md` is the
order to read the compiler in.

-   **Format:** `cargo fmt`
-   **Lint:** `cargo clippy --all-targets -- -D warnings`
-   **Test:** `cargo test`
-   **Rewrite the programs' transcripts** after an intended change, then read the difference: `BLESS=1 cargo test`
-   **Compile a program and run it:** `cargo run -- build FILE.volute DIRECTORY && node DIRECTORY/main.mjs`
-   **Print a file's syntax tree:** `cargo run -- parse FILE.volute`
-   **Check an export again**, the `.ndjson` that a build leaves beside its directory: `cargo run -- check EXPORT`
-   **Regenerate the parser** after changing its grammar: `tree-sitter-volute/generate.sh`
-   **Regenerate the base** after changing `base/Volute.lean` or `base/roots.txt`, with the Lean 4.35 that
    `base/shell.nix` names, which writes the export format that nanoda reads:
    `nix-shell base/shell.nix --run base/generate.sh`
-   **Rewrite the Zed snippets** from Lean's abbreviations for symbols: `editors/zed/write_snippets.sh`
-   **Pin the Zed grammar**, only after a parser change lands on `main` (see
    [Changing the Parser](#changing-the-parser)): `editors/zed/pin_grammar.sh`

CI (`.github/workflows/ci.yml`) checks formatting, lints, tests, and checks that the committed parser is what the
grammar generates and the committed base what Lean writes, on x86-64 Linux.

## Repository Inventory

In the order a program goes through them; `TOUR.md` says more.

-   `src/main.rs` — the command line, `volute parse FILE`, `volute build FILE DIRECTORY` and `volute check EXPORT`, and
    the pipeline.
-   `src/report.rs` — a diagnostic: an id, a place and a message.
-   `src/syntax.rs` — a source text to its syntax tree, and the names of the grammar's nodes that the compiler uses.
-   `src/modules.rs` — the prelude, the file that the compiler is given, and every module that it reaches by imports,
    each after those that it imports.
-   `prelude.volute` — what every module may name without a prefix: `Arc`, and the class of each operator with its
    instances for `i32` and `bool`. It is elaborated before all of them.
-   `library/` — the modules that a program may import without having a file for them, embedded in the compiler:
    `arc.volute`, which makes a box and reads one, and `laws.volute`, the lemmas about `i32` that the base proves.
-   `src/core.rs` — the elaborator's terms, definitions, and the groups of definitions that reach each other.
-   `src/value.rs` — what a type, an instance or a statement evaluates to.
-   `src/eval.rs` — a type, an instance or a statement evaluated, and a value read back as a term. A statement is worked
    out in a limited number of steps.
-   `src/primitives.rs` — the table of the functions that the compiler supplies: for each the name that an extern from
    `"volute"` in the prelude or the library gives it, the kernel's constant, what it gives if it is an operator, and
    the instructions.
-   `src/scope.rs` — the variables in scope, and the steps and operands bound in front of a term.
-   `src/signature.rs` — what a call needs to know of a function, with its parameters in the order they are bound in.
-   `src/unify.rs` — the types that a program leaves out, found by comparing types.
-   `src/known.rs` — what the elaborator knows of a program so far: its bindings, signatures, steps and types, and the
    diagnostics that say so.
-   `src/search.rs` — the instance of a typeclass that a call or an operator leaves out, found by its type.
-   `src/prove.rs` — the proof of a fact that a call leaves out or that a lemma gives, found by evaluation or in what is
    known there.
-   `src/recursion.rs` — whether a function that calls itself does so only on parts of one parameter, and so ends.
-   `src/fill.rs` — what a call or an operator leaves out, written once its arguments are elaborated, and what a lemma's
    call says.
-   `src/walk.rs` — each definition and each expression to core, with the calls that act on the world bound in the order
    written.
-   `src/elab.rs` — a syntax tree to core: the signatures, and then every definition.
-   `src/lean.rs` — core as Lean's declarations, after those of the base. A function that calls itself on parts is a
    recursor there. Any other that reaches itself is opaque, and its body a declaration apart. One of the host's is
    opaque too, and has no body. A box is what it holds.
-   `src/export.rs` — Lean's export format, in which those declarations are lines, and equal terms have one number.
-   `src/recursor.rs` — the recursors that the kernel wants with a group of types, and beside each the same for one type
    alone. It takes types that hold themselves or each other, also inside a container, whose own group then joins
    theirs.
-   `src/kernel.rs` — an export checked by nanoda.
-   `src/ir.rs` — the first-order form that is left to run.
-   `src/specialize.rs` — core to `ir`, with a type entered, and a function copied, once for each choice of the types
    and the instances that it takes.
-   `src/layout.rs` — the leaves of each type, and where they lie in memory. A type that holds itself without a box has
    no end to them, which is reported here.
-   `src/perceus.rs` — `ir` with what adds a holder to a box and what takes one away.
-   `src/wasm.rs` — a WebAssembly module as data, and its bytes.
-   `src/helpers.rs` — division that never traps, the allocator and the counts, as WebAssembly that is the same in every
    module.
-   `src/emit.rs` — `ir` to a WebAssembly module, with the functions that count the boxes in a value of each type.
-   `src/package.rs` — the npm package, and the export beside it.
-   `runtime/` — the package's JavaScript: `main.mjs`, its entry, which goes to the package's root; `program.mjs`,
    which runs a module, reads its memory and says how many blocks are still held at the end; and `node.mjs`, the
    functions that a program imports, as Node supplies them.
-   `base/` — `base.ndjson`, the declarations that every export starts from, generated by `generate.sh` from the names
    in `roots.txt` and embedded in the compiler. They are Lean's own, and those of `Volute.lean`, where no proof may be
    made by a tactic: what a tactic cites would come along. `shell.nix` names the Lean that writes them.
-   `build.rs` — compiles the generated parser.
-   `tests/programs/` — programs, each named for what it shows, with its transcript in the `.expected` file beside it. A
    program of several files is a directory with a `main.volute`, a `main.expected` and its modules. `programs.rs`
    builds and runs them, and has the kernel confirm what `main` gave, and that each function which calls itself on
    parts is its body. Where `main` has a handler, gives no number or reaches an opaque function it is not asked what
    `main` gives, and the transcript says so: a transcript that gains such a line lost a check. An internal error of the
    compiler, or a box that is still held when a program ends, fails the test and is never a transcript. The programs of
    `at_the_edges_of_i32/` try each operator at the least, -1, 0, 1 and the greatest, with a bit for each result:
    nothing else ties the kernel's constant in a row of `primitives.rs` to its instructions.
-   `tests/` — also `kernel.rs`, what the kernel must refuse; `recursors.rs`, that it accepts what `recursor.rs` makes
    of containers that no program can write yet, and which types it must never be sent; `counts.rs`, that a release or a
    retain left out is seen, and how many blocks a program takes; `facts.rs`, that what the compiler evaluates and
    proves the kernel does too, and what the kernel must not be asked; `order.rs`, the order of pure calls, which no
    program can show yet; `unknowns.rs`, that the kernel refuses at once to compute with a number it does not know;
    `types.rs`, how many types and copies are left at run time, and where a value's leaves lie in memory; `syntax.rs`
    with `syntax/every_form.volute` and `syntax/cut.volute`, the forms the parser takes and refuses; and `tour.rs`, that
    the files `TOUR.md` links exist and that its programs are right.
-   `tree-sitter-volute/` — `grammar.js`, and in `src/` the parser generated from it.
-   `editors/zed/` — the Zed extension: its grammar's pin, highlights and snippets.

What a program states is sent to the kernel as it was written (`Extent::AsWritten` in `eval.rs`), and not as our own
evaluation works it out, or a mistake there would be believed.

The kernel must never be asked to compare two terms that it cannot settle, since it may count until its stack ends. So
a proof is only written where our own evaluation shows that it is one, `eval.rs` works out nothing that the base does
not, and an operator or a comparison that is added to the base is written as those of `i32` are, with `both` and with
`wrap` or `whether`. Even to accept two terms, nanoda may first lay any part of one beside any part of the other, and
compute both. So it should come to nothing there that our own evaluation has not gone through:

-   Our evaluation goes through what the proofs in a goal say, since nanoda compares two proofs by that.
-   The kernel is told no more of a value than our evaluation knows, or it goes on where that waits. So the parameter
    that a function goes through is a variable in the function's own arms (`Binder::Given`), and only a `match` that the
    function returns is taken for its arm.
-   A function that waits for a value has a number (`number` in `lean.rs`). nanoda meets it before the facts that the
    function asks for and before its arms.
-   What a test or a lemma says in the same words as a fact our evaluation has not gone through at all. nanoda finds the
    two equal part by part, but the subjects of two fields it compares as they are written, and works out the one that
    is no `let`. So each is one (`Field` in `lean.rs`).

Five ways are left to lead nanoda into a loop that is too long for it:

-   An `enum` with one case that does not hold itself: a `match` on a value of it goes on in nanoda also where nothing
    more is known of the value, and waits in our evaluation. The fields of a struct wait in both.
-   An instance whose functions hold a loop, beside another, or beside one that is not known: nanoda looks into it to
    compare them, and our evaluation does not where it is only handed on.
-   One function at two types, where no other parameter has the type in it: both have one number, so nanoda compares
    their arms.
-   A field of a call, where a constant or an `impl` stands for that field or for a struct made of it, and the statement
    beside it has the field itself: nanoda works out the call.
-   A lemma whose statement holds a proof, called at a value that is more than the kernel can compute: nanoda checks
    that proof once more there, and our evaluation went through what it says only for the lemma's own parameters. So it
    is with a fact that holds a proof and is found in the words of a test.

nanoda is pinned to a commit in `Cargo.toml` and reads export format 3.1. `src/kernel.rs` says how it refuses an
export.

nanoda computes with the base's numbers by name without looking at their definitions, so a changed `Nat.mul` there
would be believed. CI regenerates `base/base.ndjson` and fails if it is not the one committed.

## Design

> my favorite codebases read as educational. Few to no comments, little fluff, the 80% of functionality that takes 20%
> implementation.

What follows from it here:

-   A reader can go through the whole compiler in order, from the source text to the output, and learn how one works.
-   A feature that needs the other 80% of the implementation waits until something cannot do without it.
-   Before adding, ask what can be taken away. Rewriting what exists is often better than tacking something on.
-   Compiler simplicity comes first, with performance a close second.

Write code as Per Vognsen's Bitwise is written ([pervognsen/bitwise](https://github.com/pervognsen/bitwise),
archived at `tsnl/bitwise`). The first Esker compiler, in Rust on `archive/main` of `tsnl/esker`, is a good example of
the same style.

-   Minimal comments. A name says what a thing is and does; a comment is for what the code cannot show.
-   Small functions.
-   Detailed names.
-   Minimalist construction: less code is always desirable. Add no layer, option or abstraction before something
    needs it.
-   Give a decision a name once. Write a helper for the type of an address; do not repeat the conditional where the
    type is needed.
-   Derive, do not carry. What follows from a value at hand is computed where it is needed, not stored or passed
    beside it: a diagnostic's kind follows from its id. A key that must be there is indexed, `table[key]`; do not
    check for it first.
-   No switch for what can always be done. Every stage's output is always written: make it cheap, not optional.
-   One owner for each piece of state, made in one place and passed explicitly: no global, no lazy singleton, no
    record that only wraps another.
-   One question to a pass. A pass builds a tree that states its answer, and the next pass reads it there.
    Compute nothing to throw it away, and work nothing out twice: a decision belongs in the earliest tree that has
    the facts for it.
-   Keep pass boundaries airtight. A pass reads only the output of the pass immediately before it and never
    reaches back into an earlier representation or forward into a later one. Copy a small helper or data
    definition across a boundary rather than leaking imports across stages; a dedicated cleanup pass can
    deduplicate or factor out shared vocabulary later.

-   Parse, don't validate. Do not write passes that only check.
    Most checks in a compiler come from what a later step needs, so make the check where that fact is worked out
    for the compilation itself. A type that holds itself has no size: report that where a type's size is computed,
    while walking the tree that uses the type, not in a pass over every declaration beforehand.

-   Write visitors in dependency-injection style: a visit function takes the results of visiting its sub-nodes as
    arguments, and does not visit them itself. Dispatching is more work, and several visitors, each its own type, are
    then easy to interleave in one walk: a typer and a lowerer, so that lowering type-checks as it goes.

    This is bad:

    ```rust
    fn visit_if(&mut self, node: &ast::If) -> Type {
        let condition = self.visit(&node.condition);
        let consequence = self.visit(&node.consequence);
        let alternative = self.visit(&node.alternative);
        solve_if_type(condition, consequence, alternative, node.location)
    }
    ```

    Instead, do this:

    ```rust
    fn visit_if(
        &mut self,
        node: &ast::If,
        condition: Type,
        consequence: Type,
        alternative: Type,
    ) -> Type {
        solve_if_type(condition, consequence, alternative, node.location)
    }
    ```

## Factoring Compiler Code

Structure the compiler around its data dependencies rather than feature buckets or arbitrary file-size targets.

### Thick Implementations, Thin Interfaces

Each module does real work behind a small public interface. Keep modules flat in `src/`. A form of the program has
two files:

-   **Its data, named for the form** (`core.rs`, `ir.rs`, the top of `wasm.rs`). The form's types, constants and tiny
    structural predicates, with no pass logic. Its interface is wide because it is the form's vocabulary. Keep forms
    independent, so that a tool depends only on the earliest one it needs.
-   **Its producer, named for what it does** (`elab.rs`, `specialize.rs`, `emit.rs`). Makes the form from the one
    before it: ideally one public function.
-   **Focused pieces.** When a producer grows large or solves several distinct problems, extract cohesive pieces
    into files of their own. Each has one clear responsibility, and at most one owner for its mutable state.
-   **Layer a stage's modules acyclically**, from shared vocabulary and leaf helpers up to the coordinator. Rust
    allows a cycle of modules; do not write one. Pass a closure or a narrow trait when a piece needs to call back into
    its coordinator.
-   **Nothing public without a caller.** Every `pub` item has a caller outside its module. Never export a helper
    speculatively, and make it private as soon as a change leaves it without one.

### Pass-Level vs. Interleavable Data Dependencies

Before splitting or fusing compiler logic, classify the data dependency between the two pieces of work:

-   **Pass-level (sequential) dependencies.** The second step may depend on results from *any* node in the tree
    (forward declarations before name lookup; whole-function liveness before reference counts are inserted). Model
    these as separate sequential passes with an explicit representation or table between them. Do not tangle them into
    one pass with ad-hoc fixups when a clean pass boundary exists.
-   **Interleavable (per-subtree) dependencies.** Two tasks need each other's information on the same subtree
    (type checking, evaluation and instance search during elaboration; or lowering while type-checking). Running them
    as independent recursive passes over the same subtrees causes exponential redundant work; dumping them into one
    type creates an unreadable monolith. Separate each concern into its own module and interleave them in one
    coordinating walk using dependency injection or a narrow trait.
-   **Respect demand-driven evaluation.** When interleaving evaluation with type checking, do not force every
    subtree unconditionally bottom-up. Untaken `if` branches, unapplied lambda bodies, and runtime expressions in
    abstract contexts must be evaluated only on demand, not eagerly during a blind traversal.
-   **Pay modest plumbing overhead for clarity.** Separating interleaved concerns adds a little wiring and may
    increase total line count slightly. That trade-off is worth it when each module becomes self-contained and easy to
    read on its own.

### Data-Oriented Construction and Pipeline Flow

-   **Prefer iterators over mutating collections.** Build a collection with `map`, `filter` and `collect` rather than
    pushing onto an empty one in a loop. Avoiding mutation shrinks the surface area that surrounding logic can depend
    on and makes construction readable at a glance. Mutate only where the data inherently requires it (filling in a
    forward declaration once its body is processed, tying a cycle, or managing a scoped backtracking trail).
-   **Keep the top-level pipeline flat.** Bind each stage's output to its own local variable in sequence rather
    than nesting stage calls (`a(b(c(x)))`), and emit each stage's artifact immediately once that stage finishes.
-   **Make forced evaluation explicit.** When calling a function solely for its checking or lazy-evaluation side
    effect, discard the result with `let _ =`, so that it reads as intentional forcing.

### One Home for Each Rule

-   **Compress repeated walks, tables, and twin nodes.** Every structural rule should live in one place: one flat
    statement walk, one tail-finding walk, one value-traversal helper, one escape table, and one primitive table
    instead of parallel lookups. When two node types differ only by a flag or small enum, unify them, and attach facts
    directly to the node that owns them (such as whether a call returns) instead of passing side tables down the
    pipeline.
-   **Express builtins through the language, not compiler fast-paths.** Define built-in operations and standard
    instances in Volute rather than synthesizing special instances or short-circuiting lookup for built-in types.
    Optimizations to dispatch or lookup should benefit all types equally, including user-defined libraries. Avoid
    artificial restrictions unless soundness requires them.

## Code Style and Organization

-   Organize a source file in "reverse dependency order": the public interface at the top, then the code it depends
    on, layer by layer.

-   Organize code into sections, each opened by three comment lines:

    ```rust
    //
    // Public API
    //
    ```

-   `cargo fmt` decides formatting, and `cargo clippy` runs with warnings as errors.

## Changing the Parser

-   `tree-sitter-volute/src` is generated. Change `grammar.js`, run `tree-sitter-volute/generate.sh`, and commit both.

-   Zed builds the grammar from the parser at `rev` in `editors/zed/extension.toml`, which names a commit on
    `main`. A pull request that changes `tree-sitter-volute/src` cannot move it, since its own commit is not on
    `main` yet. Once it lands, run `git fetch` and `editors/zed/pin_grammar.sh`, and open a pull request with the new
    `rev`. Until then Zed parses with the old grammar, and a highlight query that names a token the old grammar
    lacks does not load.
