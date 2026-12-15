## Design

Write code as Per Vognsen's Bitwise is written ([pervognsen/bitwise](https://github.com/pervognsen/bitwise),
archived at `tsnl/bitwise`). `main-v1` of `tsnl/esker` is a good example of the same style.

-   Minimal comments. A name says what a thing is and does; a comment is for what the code cannot show.
-   Small functions.
-   Detailed names.
-   Minimalist construction: less code is always desirable. Add no layer, option or abstraction before something
    needs it.
-   Give a decision a name once. Write a helper for the pointer type of an architecture; do not repeat the
    conditional where the type is needed.
-   Derive, do not carry. What follows from a value at hand is computed where it is needed, not stored or passed
    beside it: a diagnostic's kind follows from its id, the machine from the config. A key that is not there is a
    `KeyError`; do not check for it first.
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
    arguments, and does not visit them itself. Dispatching is more work, and several visitors, each in its own
    class, are then easy to interleave in one walk: a typer and a lowerer, so that lowering type-checks as it goes.

    This is bad:

    ```python
    def visit_if_expr(self, node: ast.IfExpr) -> Type:
        condition = self.visit_expr(node.condition)
        consequence = self.visit_expr(node.consequence)
        alternative = self.visit_expr(node.alternative)
        return solve_if_expr_type(condition, consequence, alternative, node.loc)
    ```

    Instead, do this:

    ```python
    def visit_if_expr(
        self,
        node: ast.IfExpr,
        condition: Type,
        consequence: Type,
        alternative: Type,
    ) -> Type:
        return solve_if_expr_type(condition, consequence, alternative, node.loc)
    ```

## Factoring Compiler Code

Structure the compiler around its data dependencies rather than feature buckets or arbitrary file-size targets.

### Thick Implementations, Thin Interfaces

Each module should do real work behind a small, explicit `__all__`. Keep modules flat at the top level of
`src/volute/` and group each compiler stage by prefix (`cst`, `ast`, `core`, `mono`, `anf`, `llvm`):

-   **`<stage>.py` (pure data definitions).** Define the IR dataclasses, type aliases, constants, and tiny
    structural predicates, with no pass logic. Its `__all__` is intentionally wide because it is the stage's
    vocabulary. Keep representations independent so tools depend only on the earliest IR they need (for example,
    `formatter.py` depends on `cst`, never `ast`, and `modules.py` resolves imports and exports from `ast` before
    elaboration).
-   **`<stage>_gen.py` (thin producer entry point).** Produces `<stage>` from the previous stage. Keep its
    `__all__` tiny: ideally a single entry function or class (`core_gen.elaborate`, `mono_gen.specialize`,
    `anf_gen.lower`, `llvm_gen.emit`).
-   **`<stage>_<topic>.py` (focused stage submodules).** When a producer grows large or solves several distinct
    sub-problems, extract cohesive pieces under the same stage prefix (`core_nbe.py`, `core_search.py`,
    `core_match.py`, `anf_trmc.py`, `anf_perceus.py`, `llvm_abi.py`, `llvm_rt.py`, `llvm_rc.py`, `llvm_ffi.py`,
    `llvm_fn.py`). Each submodule owns one clear responsibility (and at most one owner object for its mutable
    state) and exports only what its siblings actually call.
-   **Layer submodules acyclically.** Within a stage, dependencies should form a DAG from shared vocabulary and
    leaf helpers up to the coordinator (`llvm_abi` -> `llvm_rt` -> `llvm_rc`/`llvm_ffi` -> `llvm_fn` ->
    `llvm_gen`; `core` -> `core_nbe` -> `core_demand` -> `core_search`/`core_coerce` -> feature elaborators ->
    `core_gen`). Never introduce circular imports; pass callbacks or a narrow host protocol when a submodule needs
    to call back into the coordinator.
-   **Zero dead exports.** Every symbol in `__all__` must have a caller outside its module. Never export helpers
    speculatively, and trim `__all__` immediately when a refactor makes a symbol internal.

### Pass-Level vs. Interleavable Data Dependencies

Before splitting or fusing compiler logic, classify the data dependency between the two pieces of work:

-   **Pass-level (sequential) dependencies.** The second step may depend on results from *any* node in the tree
    (forward declarations and module exports before name lookup; monomorphization and closure defunctionalization
    before layout; whole-function liveness before Perceus reference-count insertion). Model these as separate
    sequential passes with an explicit IR or table between them. Do not tangle them into one pass with ad-hoc
    fixups when a clean pass boundary exists.
-   **Interleavable (per-subtree) dependencies.** Two tasks need each other's information on the same subtree
    (type synthesis/checking, NbE evaluation, coercion insertion, and implicit search during elaboration; or
    lowering while type-checking). Running them as independent recursive passes over the same subtrees causes
    exponential redundant work; dumping them into one class creates an unreadable monolith. Separate each concern
    into its own module/class and interleave them in one coordinating walk using dependency injection or a narrow
    host interface.
-   **Respect demand-driven evaluation.** When interleaving evaluation with type checking, do not force every
    subtree unconditionally bottom-up. Untaken `if` branches, unapplied lambda bodies, and runtime expressions in
    abstract contexts must be evaluated only on demand, not eagerly during a blind traversal.
-   **Pay modest plumbing overhead for clarity.** Separating interleaved concerns adds a little wiring (passing
    sub-results, state owners, or host callbacks) and may increase total line count slightly. That trade-off is
    worth it when each module becomes self-contained and easy to read on its own.

### Data-Oriented Construction and Pipeline Flow

-   **Prefer comprehensions over mutating collections.** Build lists, tuples, dicts, and sets with comprehensions
    rather than initializing an empty collection and calling `.append()` in a loop. Avoiding mutation shrinks the
    surface area that surrounding logic can depend on and makes construction readable at a glance. Mutate only
    where the data inherently requires it (filling in a forward declaration once its body is processed, tying a
    cycle, or managing a scoped backtracking trail).
-   **Keep the top-level pipeline flat.** Bind each stage's output to its own local variable in sequence rather
    than nesting stage calls (`a(b(c(x)))`), and emit each stage's artifact immediately once that stage finishes.
-   **Make forced evaluation explicit.** When calling a function solely for its checking or lazy-evaluation side
    effect, bind the discarded result explicitly (`_ = ...`) so it reads as intentional forcing, not a stray
    expression.

### One Home for Each Rule

-   **Compress repeated walks, tables, and twin nodes.** Every structural rule should live in one place: one flat
    statement walk, one tail-finding walk, one value-traversal helper, one escape table shared by parser and
    formatter, and one primitive or runtime table instead of parallel lookup dicts. When two IR classes differ
    only by a flag or small enum, unify them, and attach facts directly to the node that owns them (such as
    whether a call returns) instead of passing side-sets of callee names down the pipeline.
-   **Express builtins through the language, not compiler fast-paths.** Define built-in scalar operations and
    standard instances in Volute using `intrinsic` and ordinary `impl`s rather than synthesizing special instances
    or short-circuiting method lookup for built-in types. Optimizations to dispatch or lookup should benefit all
    types equally, including user-defined libraries. Avoid artificial restrictions (such as gating a construct to
    the stdlib) unless soundness requires them.

## Code Style and Organization

All advice applies to both Python and Volute unless explicitly specified or inapplicable..

-   Always organize source files in "reverse dependency order":
    -   Public API definitions at the top of the file, ideally in its own section "Public API" or something like that.
    -   Then code the public API depends on, layer by layer.

-   Organize code into sections, using three `#` line comment lines to break up sections.

    ```python
    #
    # Public API
    #


    class ThisIsSomeClass:
        pass


    def helper():
        pass


    #
    # ...
    #

    ...
    ```

-   Never use `_` prefix to hide top-level symbols.
    Instead, for each `.py` file, use `__all__` to specify the exported symbols. Same for data members.
    Only private methods should be `_`-prefixed.

-   Check your code for formatting.
    -   If all parameters of a function don't fit on one line, insert a trailing comma and split parameters, one
        per-line.
    -   Use `bazelisk run //bazel:format` to enforce formatting.

-   (Volute) Indent by two spaces. A block is in parentheses: each binding or expression in it ends with `;`, and
    its last expression is its value:

    ```volute
    big_value = (
      x = 42;
      y = 44;
      x + y
    );
    ```

-   (Volute) Define a function, a type function or a field that holds a function with its packs before `=`:
    `twice (x: i32) i32 = x * 2;`, `Box (T: Type) = struct { value: T };`. Write `lambda` only for a function
    that is passed or given as a value.

-   (Volute) A function on a type is a plain function that takes it first, bound near the type. A `match` opens
    on the line of its `=` or `=>`, with one arm on each line:

    ```volute
    Shape = enum { Circle { radius: f64 }, Rect { width: f64, height: f64 } };

    area (shape: Shape) f64 = match (shape) {
      Shape.Circle { radius } => 3.14159 * radius * radius,
      Shape.Rect { width, height } => width * height,
    };
    ```

-   (Volute) Write an instance as `impl _ =` and its typeclass applied. An instance for many types writes a
    square pack, and optionally a curly pack, before its `=`:

    ```volute
    impl _ [T: Type] {Named(T)} = Shout(T) { shout (it) = name(it) };
    ```

-   (Volute) Write a struct on one line when it fits: `Vec3f = struct { x: f32, y: f32, z: f32 };`, and
    `Marker = struct {};` with no fields. When it does not fit, end its last field with a comma, which puts one
    field on each line:

    ```volute
    Vec3f = struct {
      x: f32,
      y: f32,
      z: f32,
    };
    ```

-   (Python) Target Python 3.14, don't worry about backward compatibility:
    -   Do not write `from __future__ import annotations`
    -   Prefer `type Abc = ...` syntax, `match ...` syntax, etc where appropriate.

-   (Python) For multiline text literals, prefer `textwrap.dedent()` and indenting text contents over breaking
    indentation convention.

    This is bad:

    ```python
    def helper():
        file = parse_text("""hello world
    what's up?
    """)
        print(file)
        ...
    ```

    Instead, do this:

    ```python
    def helper():
        file = parse_text(
            textwrap.dedent(
                """
            hello world

            what's up?
            """
            ).lstrip()
        )
        print(file)
    ```

## Changing the Parser

-   Zed builds the grammar from the parser at `rev` in `editors/zed/extension.toml`, which names a commit on
    `main`. A pull request that changes `tree-sitter-volute/src` cannot move it, since its own commit is not on
    `main` yet. Once it lands, run `bazelisk run //editors/zed:pin_grammar` and open a pull request with the new
    `rev`. Until then Zed parses with the old grammar, and a highlight query that names a token the old grammar
    lacks does not load.
