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
