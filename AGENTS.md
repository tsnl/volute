## Onboarding

Building and testing need only `bazelisk` (which fetches the Bazel version in `.bazelversion`) and `uv` (which
installs `ruff` and `basedpyright` from `uv.lock`). Bazel downloads a hermetic LLVM/clang toolchain (`@llvm`,
including C headers and runtimes for every target), Python 3.14, pinned pip dependencies from `uv.lock`, Vulkan
headers + `volk`, `stb_image`, the `tree-sitter` CLI, and SPIRV-Tools for the GPU tests. Run `uv sync` if you want
`.venv` populated for an editor. On NixOS, `tools/bazel` and `.bazelrc` point Bazel at the system `bash` and
`python3`.

Common commands:

-   **Format Python and Volute:** `bazelisk run //bazel:format`
-   **Lint, format-check, and strict `basedpyright` (no explicit or inferred `Any`):** `bazelisk run //bazel:check`
-   **Fast compiler test suite (5 Python test targets; `test_backend` is 4-way sharded):** `bazelisk test //tests:all`
-   **Full test suite** (compiler tests, parser/Vulkan generated-file freshness tests, C-caller test, `tests/programs`,
    and `examples`): `bazelisk test //...`
-   **Test native programs optimized:** `bazelisk test -c opt //tests/programs/... //examples/...`
-   **Run an example or package binary:** `bazelisk run //examples:hello_world`, `bazelisk run //packages/graph:demo`,
    `bazelisk run -c opt //packages/renderer:frames -- SCENE.gltf COUNT [WIDTH HEIGHT]` (a GPU, an absolute path;
    it writes `frame_000.png` and on where it runs)
-   **Run the compiler CLI directly** (writes `OUT.ast`, `OUT.ll`, `OUT_ffi.c`, `OUT.h`):
    `bazelisk run //src/volute:volutec -- compile FILE.volute -o OUT [--entry NAME] [--target TRIPLE] [--dependency PKG] [--package NAME ROOT [DEP ...]]`
-   **Format Volute files directly:** `bazelisk run //src/volute:volutec -- format [--check] [PATHS...]`
-   **Cross-compile** (`linux_x86_64`, `linux_aarch64`, `macos_aarch64`, `windows_x86_64`, `windows_aarch64`):
    `bazelisk build --platforms=@llvm//platforms:<platform> //src/volute/runtime //examples:hello_world`
-   **Regenerate committed generated files** after changing their inputs:
    -   Tree-sitter parser (`tree-sitter-volute/src/`): `bazelisk run //tree-sitter-volute:generate`
    -   Vulkan bindings (`packages/vulkan/src/vulkan.volute`, `commands.c`): `bazelisk run //packages/vulkan:generate`
    -   README example screenshot (`doc/example.svg`): `bazelisk run //doc:render_example`
    -   Zed snippets (`editors/zed/snippets/volute.json`): `bazelisk run //editors/zed:write_snippets`
    -   Zed grammar pin (only after a parser PR lands on `main`; see [Changing the Parser](#changing-the-parser)):
        `bazelisk run //editors/zed:pin_grammar`
-   **GPU tests** (tagged `manual` and `gpu`; they need a system Vulkan driver or Mesa lavapipe, or build
    SPIRV-Tools):
    `bazelisk test $(bazelisk query 'attr(tags, "\bgpu\b", tests(//...)) except attr(tags, "\brays\b", tests(//...))')`.
    Those also tagged `rays` need a device that lists `VK_KHR_ray_tracing_pipeline`:
    `bazelisk test $(bazelisk query 'attr(tags, "\brays\b", tests(//...))')`. Under the validation layer, as CI runs
    them, add `--test_env=VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation --test_env=VK_LAYER_VALIDATE_SYNC=1`, and
    for a layer newer than CI's 1.3.275 to count what shaders read and write,
    `--test_env=VK_LAYER_SYNCVAL_SHADER_ACCESSES_HEURISTIC=1`. On NixOS a test finds the loader and the layer with
    `--test_env=LD_LIBRARY_PATH=<vulkan-loader>/lib --test_env=XDG_DATA_DIRS`.
-   **Generate fuzz tests:** `bazelisk run //tests:fuzz -- tests/programs/fuzz SEED ROUNDS`

CI (`.github/workflows/ci.yml`) runs `//bazel:check`, `bazelisk test //...`, optimized program tests, and
`hello_world` on x86-64 Linux, aarch64 Linux, aarch64 macOS, and x86-64 Windows; x86-64 Linux also runs the GPU tests
on Mesa lavapipe under the validation layer, those tagged `rays` only where lavapipe lists
`VK_KHR_ray_tracing_pipeline`, and cross-compiles for the remaining platforms including aarch64 Windows.

## Repository Inventory

### Compiler (`src/volute/`, targets `//src/volute`, `//src/volute:volutec`)

Python 3.14 compiler arranged flat under `src/volute/` with stage-prefixed modules:

-   **CLI, shared vocabulary, and tooling:**
    -   `cli.py` — `volutec` entry point (`compile` and `format` subcommands), flat pipeline driver, and large-stack
        thread wrapper for deep compile-time recursion.
    -   `vocab.py` — primitive scalar types, operators, numeric limits, float formats and rounding, and target
        OS/arch/ABI `BuildConfig`.
    -   `source.py` — source span representation (`Loc`) and file reader.
    -   `excepts.py` — structured `UserError` diagnostics (codes, spans, messages) and `InternalError`.
    -   `formatter.py` — canonical Volute source formatter (depends only on `cst`).
-   **Frontend (`cst` -> `ast` -> `modules`):**
    -   `cst.py`, `cst_gen.py` — concrete syntax tree helpers over `tree_sitter_volute`, `Package` descriptors, and
        `Parser` (module loading and package-dependency enforcement).
    -   `ast.py`, `ast_gen.py` — surface AST dataclasses, `cfg(...)` pruning, and CST-to-AST lowering.
    -   `modules.py` — module graph construction, export/import resolution, cycle and visibility checks.
-   **Core & Elaboration (`core`):**
    -   `core.py` — dependently-typed core IR (`Term`, `Value`, `Def`, `Meta`, `Env`).
    -   `core_nbe.py` — normalization-by-evaluation (`evaluate`, `quote`), unifier (`unify`), and constant folding.
    -   `core_demand.py` — demand analysis (static-only checks, IO/effect/never/continuation queries, static eval).
    -   `core_search.py` — scopes, typing context, implicit/typeclass instance search, deferred goals and coercions.
    -   `core_coerce.py` — implicit and effect wrapper synthesis and coercion composition.
    -   `core_calls.py`, `core_data.py`, `core_ops.py`, `core_match.py` — focused elaborators for calls/`Pi`/lambdas,
        structs/enums/types, operators/intrinsics/conversions, and exhaustive pattern-match compilation.
    -   `core_gen.py` — thin `elaborate` entry point coordinating the interleaved elaboration walk.
-   **Monomorphization (`mono`):**
    -   `mono.py`, `mono_gen.py` — specializes polymorphic and static-value-parameterized Core definitions into
        concrete first-order functions and data declarations (`specialize`).
-   **ANF & Memory Management (`anf`):**
    -   `anf.py` — A-normal form IR, C11 struct/enum layout and alignment, and RC descriptors.
    -   `anf_ops.py` — statement traversal, operand ownership effects, liveness, and raw-pointer owner tracking.
    -   `anf_trmc.py` — tail-recursion-modulo-constructor specialization (O(1)-stack recursive builders).
    -   `anf_perceus.py` — Perceus atomic reference counting, drop/reuse insertion, and `Span` copy-on-write.
    -   `anf_verify.py` — static ownership-balance verifier over every ANF path.
    -   `anf_gen.py` — lowers `mono.Program` through TRMC, Perceus, and verification (`lower`).
-   **LLVM Backend & C FFI (`llvm`):**
    -   `llvm.py` — emitted compilation `Unit` (`ir`, `ffi`, `header`).
    -   `llvm_abi.py` — target data layouts, `tailcc` and C ABI lowering, Win64/AArch64 padding, and RC primitives.
    -   `llvm_rt.py` — `Runtime` owning the `llvmlite` `ir.Module`, runtime prototypes, and call emission.
    -   `llvm_rc.py` — drop, clone, reuse, and iterative O(1)-stack drop helper emission.
    -   `llvm_ffi.py` — C wrapper (`_ffi.c`) and C ABI header (`.h`) emission.
    -   `llvm_fn.py` — per-function LLVM IR emission (`tailcc`, `musttail`, coroutines, forced unwind).
    -   `llvm_gen.py` — thin `emit` entry point.

### Standard Library (`src/volute/lib/`)

Bundled as data of `//src/volute`:

-   `prelude.volute`, implicitly available to every program, re-exporting `prelude/core.volute` (core traits,
    `Option`, `Result`, `Ordering`, `IO`, `print`, `panic`, `trust`), `scalars.volute` (scalar operator `impl`s via
    `intrinsic`), `arc.volute`, `array.volute`, `span.volute`, `text.volute` (UTF-8 strings and `fmt`),
    `cont.volute`, and `task.volute`.
-   `std/` — `option`, `result`, `math`, `ascii`, `span`, `text`, `list`, `map`, `hash`, `reflect`, `fs` and
    `process`, each imported by name (`import { std.list }`) and listed in `doc/language.md`.

### Native Runtime (`src/volute/runtime/`, targets `//src/volute/runtime`, `//src/volute/runtime:main`)

Single C11 runtime linked into every Volute executable and `volute_cc_library`:

-   `volute_runtime.c`, `volute_runtime.h` — atomic Perceus `Arc`/box allocation, exit-time leak checker, `Span`
    allocation and COW helpers, panic/trap, I/O, and host-ref support.
-   `volute_fiber.c`, `volute_fiber.h` — stackful coroutines (`Task`, `Cont`), guarded fiber stacks, and forced
    unwind when a continuation is dropped unresumed.
-   `fcontext_x86_64_sysv.S`, `fcontext_x86_64_win.S`, `fcontext_aarch64_aapcs.S`, `fcontext_aarch64_win.S` —
    context-switch assembly for all 5 supported platforms.
-   `main.c` — executable entry shim (`//src/volute/runtime:main`) that hands the runtime `argc` and `argv` for
    `std.process` (on Windows the runtime reads the UTF-16 command line instead), calls `volute_run`, and checks for
    leaks.

### Packages (`packages/`)

Each package is a `volute_library` whose modules live under `src/` and may import only from itself, the standard
library (the prelude and `std`), and the packages listed in its `deps`:

-   `packages/xml` (`//packages/xml`) — pure Volute XML parser.
-   `packages/graph` (`//packages/graph`, demo `//packages/graph:demo`, tests `carried_test`, `elements_test`,
    `gathers_test`, `gathered_slope_test`, `kernels_test`, `numbers_test` and `slopes_test`, docs in `doc/graph.md`) —
    values of `f32`s, `i32`s and `u32`s that a program works out when it runs, as a graph: lowered to a program by
    `graph.program`, a value a buffer only where something reads it as one, each step's element a value of `shader`
    over the table of functions of `shader.functions`, and states that a run carries to the next; run on the host by
    `graph.cpu` through `shader.evaluated`, with slopes in `graph.grad`, shapes in `graph.shape`, and vectors of flows
    in `graph.vec`.
-   `packages/graph_vulkan` (`//packages/graph_vulkan`, GPU tests `customs_test`, `features_test`, `frames_test`,
    `numbers_test`, `pass_test`, `picture_test`, `pooling_test`, `sort_test` and `textures_test`, which check every
    module they make with `spirv_check`) — a program of `graph` run on Vulkan a frame after another, several in
    flight, its steps recorded once and each flight with what the host writes and reads back: its buffers reached by
    address through a table, a buffer that a step fills lending its memory, once its last reader has run, to a later
    one (`lenders`), every step given the same push constants (`Given`), its kernels built with `shader` by
    `graph_vulkan.kernels`, operators of one pass of a `shader` compute stage made by `graph_vulkan.pass`, the features
    and extensions a device is opened with by `graph_vulkan.features`, triangles drawn by the operator of
    `graph_vulkan.raster` with a vertex and a fragment stage of `shader`, in draws that cull faces and test a depth, the
    shaders of `shader` dispatched and drawn through `Pipelines`, which makes each pipeline once, a scene's textures
    made by `graph_vulkan.textures` in one set of 4096, which `graph_vulkan.sampling` binds for an operator to sample,
    and pairs of `u32` keys and values sorted by key, stably, in radix passes by `graph_vulkan.sort`.
-   `packages/shader` (`//packages/shader`, docs in `doc/shader.md`) — shaders as values: the graph of what a GPU
    program works out, built by the host as it runs, with workgroup memory in phases, atomics and subgroup
    operations: its nodes in `shader.nodes`, the table of functions of numbers in `shader.functions`, the varyings
    that a vertex stage gives a fragment stage in `shader.link`, a region for each value in `shader.schedule`, which
    also walks workgroup memory's phases (`phases_test`), and a scheduled compute, vertex or fragment stage written
    as SPIR-V by `shader.spirv` (manual GPU tests `written_test`, which checks doc/shader.md's kernels with
    `spirv_check`, `compute_test`, which runs the first through `graph_vulkan`, `workgroups_test`, which sums, scans,
    counts by atomics and votes across subgroups on 65,536 numbers in subgroups of the device's size,
    `square_test`, which squares numbers as `vulkan`'s GLSL kernel did, and `raster_test`, which draws a G-buffer of
    four targets through `graph_vulkan.raster`).
-   `packages/images` (`//packages/images`) — reads and writes pictures over `stb_image` and `stb_image_write`, and
    makes their mip levels over `stb_image_resize2` (`codecs.c`, `@stb`).
-   `packages/bcn` (`//packages/bcn`) — encodes pictures as BC1, BC3, BC4 and BC5 blocks over `stb_dxt`
    (`encoders.c`, `@stb`).
-   `packages/bvh` (`//packages/bvh`, GPU tests `traced_test`, `cutout_test`, `grown_test` and `trees_test`) — a tree
    of triangles built on the host by binned SAH, or grown on a GPU as Karras's LBVH by `bvh.grown`, laid out as the
    records a shader reads, and walked for the closest hit or any hit: on the host, in a compute shader by
    `bvh.tracers.with_walk`, and as a pass of a program of `graph` by `bvh.walk`, whose cutouts cut hits on tested
    triangles.
-   `packages/svgf` (`//packages/svgf`, test `filtered_test`) — spatiotemporal variance-guided filtering of a frame's
    illumination as values of `graph`: the history reprojected and mixed in, the mean of up to 32 frames, its
    variance, and five à-trous levels.
-   `packages/json` (`//packages/json`) — pure Volute JSON parser, reading JSON as RFC 8259 writes it into a `Json`
    tree.
-   `packages/gltf` (`//packages/gltf`, sample models under `models/`) — reads a glTF or GLB file, over `json` and
    `images`, into the triangles, materials, textures and cameras that its default scene places in the world, with
    transforms in `gltf.space`.
-   `packages/renderer` (`//packages/renderer`, design in `doc/renderer.md`, the Cornell box in `models/cornell.gltf`,
    written by `models/cornell.py`, GPU tests `hits_test`, `agreement_test`, `surfaces_test`, `emissive_test`,
    `furnace_test`, `cornell_test` and `frames_test`) — the renderer, so far a model's scene, the words its shaders
    read (vertices, triangles, materials, the `bvh` tree, clusters and cards, and textures in BCn with their mip
    levels, over `gltf`, `images` and `bcn`), its camera and the camera's rays as values of `graph`, their nearest
    hits drawn on Vulkan by `graph_vulkan.raster`, the opaque triangles a cluster at a time, front to back as
    `graph_vulkan.sort` orders them, and then the cards, whose pixels below their cutoff are not drawn, the surfaces
    there, worked out by a pass that samples textures at the level a ray's cone
    covers and bends normals by normal maps, a frame of their albedo, and frames of paths traced from them, each
    bounce a kernel of `graph` and the walk of the tree with the cards' cutout, filtered by `svgf` with the history
    and the camera that each frame carries to the next; random numbers by PCG hashes
    (`renderer.random`), the BRDF and its sampling (`renderer.brdf`) and tonemapping (`renderer.tonemap`), as
    values of `graph`; and the app `frames` (`app/frames.volute`), which path traces and filters frames of a glTF
    scene, two in flight, into PNGs.
-   `packages/vulkan` (`//packages/vulkan`, docs in `doc/vulkan.md`) — Vulkan C API bindings generated from Khronos
    `vk.xml` by a Volute program (`generate.volute`, driven by `generate.py` via `//packages/vulkan:generate`), C
    bridge (`bridge.c`, `bridge.h`, generated `commands.c` over `@volk` and `@vulkan_headers`), driverless registry
    test (`values_test`), driver test of what a fence holds (`fences_test`), and GPU apps (`picture_copied`,
    `picture_drawn`, `picture_traced` with SPIR-V shaders under `app/shaders/`).
-   `packages/spirv_check` (`//packages/spirv_check`, for tests, GPU test `spirv_check_test`) — checks a SPIR-V
    module with SPIRV-Tools' validator, for Vulkan 1.3 with scalar block layout (`validator.c`, `@spirv_tools`).

### Tree-sitter Grammar (`tree-sitter-volute/`)

-   `grammar.js`, `tree-sitter.json` — Volute's Tree-sitter grammar source.
-   `src/` — committed generated C parser (`parser.c`, `grammar.json`, `node-types.json`), built as
    `//tree-sitter-volute:parser` and checked by `//tree-sitter-volute:generated_test`.
-   `generate.py` — generator and `--check` script invoked by `//tree-sitter-volute:generate` and `:generated_test`.
-   `bindings/python/` — CPython extension (`binding.c`) and `.pyi` stub consumed by `//src/volute` and
    `basedpyright`.

### Bazel Build System & Tooling (`bazel/`, `third_party/`, `tools/`, `typings/`)

-   `bazel/defs.bzl` — Starlark rules `volute_library` (`VoluteInfo` provider), `volute_binary`,
    `volute_cc_library` (exposes `<name>_volute.h` to C callers), `volute_test`, and `volute_error_test` (compiles a
    program when the test runs and passes where `volutec` stops with the diagnostic code it names); runs `volutec`
    and compiles the emitted `.ll` with the hermetic clang toolchain (`-mllvm -optimize-regalloc`).
-   `bazel/BUILD.bazel` — `//bazel:check`, `//bazel:format`, and the 5 platform `config_setting` targets.
-   `bazel/lint.py` — workspace linter/formatter wrapper invoking `uv`, `ruff`, `basedpyright`, and `volute.formatter`.
-   `bazel/run_program.py` — test harness behind `volute_test` that runs a program with the test's `args`, a file of
    its `data` by its absolute path, and checks stdout, empty stderr, and exit code against a `.out` file (or
    `--fails`).
-   `bazel/compile_error.py` — test harness behind `volute_error_test` that runs `volutec` in-process on the
    command line the rule wrote and checks that it stops with `error[CODE]`.
-   `MODULE.bazel`, `.bazelrc`, `.bazelversion`, `tools/bazel` (`bazel.bat`) — hermetic Bazel module configuration
    and NixOS/Windows shims.
-   `third_party/` — Bazel `BUILD` overlays for `@vulkan_headers`, `@volk` and `@stb`.
-   `typings/llvmlite/` — local `.pyi` type stubs for `llvmlite.ir`.
-   `pyproject.toml`, `uv.lock` — Python project metadata (`uv_build`), `ruff`, and strict `basedpyright` settings.

### Tests & Examples (`tests/`, `examples/`)

-   `tests/test_parser.py` — syntax, Zed highlight query validity, and CST/AST lowering tests.
-   `tests/test_formatter.py` — formatter idempotence and preservation across all repository `.volute` files.
-   `tests/test_diagnostics.py` — diagnostic error codes, spans, and failure cases.
-   `tests/test_coro.py` — coroutine, fiber, and unwind semantics tests.
-   `tests/test_backend.py` — end-to-end elaboration, specialization, ANF, LLVM IR, and ABI tests (4-way sharded).
-   `tests/helpers.py`, `tests/fuzz.py` (`//tests:fuzz`) — shared test helpers and random program fuzzer.
-   `tests/programs/` — end-to-end native `volute_test` programs covering language features, Perceus/TRMC, fibers,
    packages, and C FFI (`counter.c`, `enum_abi.c`, `guard.c`, `half_floats.c`, `host_ref.c`, `narrow_ints.c`), and
    the `volute_error_test` programs listed in its `ERRORS`, each with the diagnostic code it must fail to compile
    with.
-   `tests/c/` — C-to-Volute interop test (`caller.c` calling `volute_cc_library` target `quotient`).
-   `examples/` — runnable tutorial programs (`hello_world`, `fibonacci`, `arrays_records`, `generics`, `shapes`,
    `traits`), each with a golden `.out` `volute_test`.

### Editors & Documentation (`editors/`, `doc/`, `README.md`)

-   `editors/zed/` — Zed extension (`extension.toml`, `languages/volute/config.toml`, `highlights.scm`, generated
    `snippets/volute.json`) plus `//editors/zed:pin_grammar` and `//editors/zed:write_snippets`.
-   `doc/example.volute`, `doc/example.out`, `doc/example.svg`, `doc/render_example.py` (`//doc:example`,
    `//doc:example_test`, `//doc:render_example`, `//doc:render_example_test`) — the runnable README example and Python
    script that bakes its syntax-highlighted SVG screenshot from `tree-sitter-volute` and
    `editors/zed/languages/volute/highlights.scm`.
-   `doc/language.md` — full reference for Volute's syntax, type system, memory model, and toolchain.
-   `doc/vulkan.md` — Vulkan package design and usage guide.
-   `doc/graph.md` — `graph` and `graph_vulkan` package design and usage guide.
-   `doc/shader.md` — design of `shader`, typed per-thread code staged as values and compiled to SPIR-V when a program
    runs (its compute, vertex and fragment stages built, the rest planned).
-   `doc/renderer.md` — design of the renderer on `graph` and `shader`, and the stack of pull requests that builds it
    (a scene, its camera, hits and surfaces, random numbers, the BRDF, tonemapping, paths and their filter built, the
    rest planned).
-   `README.md`, `.editorconfig`, `.vscode/`, `.zed/`, `.agents/`, `.claude/` — overview, editor defaults, and
    repository agent skills (`CLAUDE.md` is a symlink to `AGENTS.md`).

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
