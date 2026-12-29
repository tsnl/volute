# Volute

A proof assistant and pure functional language for everyday programs, being rewritten from scratch.

-   **Rust**, small, and readable from start to finish.
-   **nanoda is the trusted core.** The compiler writes declarations in Lean's export format, and nanoda, a Rust
    implementation of Lean 4's kernel, checks them. Nothing written here is trusted for a proof.
-   **tree-sitter parses**, so that one grammar serves the compiler and the Zed extension.
-   **WebAssembly is the output.**
-   **No library code is carried over.** The previous compiler, its libraries and its language reference are on
    `archive/main-v9`, to read for what they teach. The new language's reference will come with its compiler.

## Onboarding

Building and testing need `rustup`, which installs the toolchain that `rust-toolchain.toml` pins, and a C compiler.
On NixOS, `nix-shell` has both, and what the scripts under `editors/zed` need.

-   **Format:** `cargo fmt`
-   **Lint:** `cargo clippy --all-targets -- -D warnings`
-   **Test:** `cargo test`
-   **Print a file's syntax tree:** `cargo run -- parse FILE.volute`
-   **Regenerate the parser** after changing its grammar: `tree-sitter-volute/generate.sh`
-   **Rewrite the Zed snippets** from Lean's abbreviations for symbols: `editors/zed/write_snippets.sh`
-   **Pin the Zed grammar**, only after a parser change lands on `main` (see
    [Changing the Parser](#changing-the-parser)): `editors/zed/pin_grammar.sh`

CI (`.github/workflows/ci.yml`) checks formatting, lints, tests, and checks that the committed parser is what the
grammar generates, on x86-64 Linux.

## Repository Inventory

-   `src/main.rs` — the command line: `volute parse FILE`.
-   `src/syntax.rs` — a source text to its syntax tree, or to the place of its first syntax error.
-   `src/kernel.rs` — a text in Lean's export format, checked by nanoda.
-   `build.rs` — compiles the generated parser.
-   `tests/` — `syntax.rs` with `syntax/every_form.volute` and `syntax/cut.volute`, the forms the parser takes and
    refuses, and `kernel.rs` with `identity.ndjson`, a proof written by hand that `p` implies `p`.
-   `tree-sitter-volute/` — `grammar.js`, and in `src/` the parser generated from it.
-   `editors/zed/` — the Zed extension: its grammar's pin, highlights and snippets.

nanoda is pinned to a commit in `Cargo.toml` and reads export format 3.1. `src/kernel.rs` says how it refuses an
export.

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

Each module does real work behind a small public interface. Keep modules flat in `src/`, and group each compiler
stage by the prefix of its name:

-   **`<stage>.rs` (pure data definitions).** The stage's representation: its types, constants and tiny structural
    predicates, with no pass logic. Its interface is wide because it is the stage's vocabulary. Keep representations
    independent, so that a tool depends only on the earliest one it needs.
-   **`<stage>_gen.rs` (thin producer entry point).** Produces `<stage>` from the previous stage: ideally one public
    function.
-   **`<stage>_<topic>.rs` (focused pieces).** When a producer grows large or solves several distinct problems,
    extract cohesive pieces. Each has one clear responsibility, and at most one owner for its mutable state.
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
