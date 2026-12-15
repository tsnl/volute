# `volute`

A small, pure functional, value-oriented programming language with Perceus
reference counting, guaranteed `tailcc` tail-call optimization, stackful
coroutines, and an LLVM IR backend (`llvmlite`), built by Bazel with `clang`
into 64-bit native executables (`x86_64` and `aarch64` on Linux and Windows,
`aarch64` on macOS).

```volute
Vec2 = struct { x: f32, y: f32 };

scale (v: Vec2, k: f32) Vec2 = Vec2 { x = v.x * k, y = v.y * k };

impl _ = Display(Vec2) { display (it) = fmt("({}, {})", it.x, it.y) };

# A typeclass is a function from a type to a struct of functions.
Area (T: Type) = struct { area: Pi (it: T) f32 };

Shape = enum { Circle { radius: f32 }, Rect { size: Vec2 } };

impl _ = Area(Shape) {
  area (it) = match (it) {
    Shape.Circle { radius } => 3.14159 * radius * radius,
    Shape.Rect { size } => size.x * size.y,
  },
};

List (T: Type) = enum { Nil, Cons { head: T, tail: Arc(List(T)) } };

cons [T: Type] (head: T, tail: Arc(List(T))) Arc(List(T)) = arc.new(
  List(T).Cons { head = head, tail = tail },
);

total [T: Type] (items: Arc(List(T))) {Area(T)} f32 = (
  go (rest: Arc(List(T)), acc: f32) {Area(T)} f32 = match (arc.get(rest)) {
    List(T).Nil => acc,
    List(T).Cons { head, tail } => go(tail, acc + area(head)),
  };
  go(items, 0.0)
);

main () {IO} = (
  size = Vec2 { x = 3.0, y = 4.0 }:scale(2.0);
  shapes = cons(
    Shape.Circle { radius = 2.0 },
    cons(Shape.Rect { size = size }, arc.new(List(Shape).Nil)),
  );
  print(fmt("size={} total={}\n", size, total(shapes)))
);
```

- **Everything is a value**: values and types are bound with `name = value;`,
  and functions put their parameters and result type before `=`:
  `scale (v: Vec2, k: f32) Vec2 = ...;` (with `lambda` for anonymous function
  values and `Pi` for function types). In a block, a function defined this way
  sees its own name and may call itself. `Box (T: Type) = struct { value: T };`
  is a function from a type to a type, so `Box(i32)` is a type written as a
  call, and a typeclass is a function from a type to a struct of functions.
- **Static values**: a type may mention a value, as `Arr(f32, n)` does, and
  what a type mentions is known while compiling. A function is compiled once
  for each combination of static arguments, and checked once, where it is
  written: a comparison of types that waits on a static value is asked again
  in each copy.
- **Pure immutable values & atomic Perceus RC**: `struct`, `enum`, and
  `Arr(T, n)` arrays use natural C11 alignment. `Arc(T)` is a single-word
  stb-style atomically reference-counted pointer (`rc` at `ptr - 8`); `Span(T)`
  is a 3-word `{ data, len, box }` bounds-checked slice with O(1) zero-copy
  `subspan` and Perceus copy-on-write `set`; `Ptr(T)` is an opaque raw FFI
  pointer. Recursive types drop in O(1) stack, dying boxes are reused in place,
  and recursion that ends in a constructor, such as `map` over a list, runs in
  O(1) stack. A function is a value too, holding what it mentions.
- **Unified implicits & effects**: typeclass instances and effect handlers share
  one mechanism: values offered with `impl`, requested in second-class curly
  parameters `{...}` found by search, and combined with `|`. Host effects
  require `{IO}` (erased at run time); pure functions need none and may run
  while compiling; `trust` discharges `IO` while forwarding user effects.
- **Static guarantees**: generic code is held to what its `{...}` implicits
  give it; `match` is exhaustive; `perceus.verify` statically checks ownership
  balance on every path; the grammar is LR(1) but for one conflict, a
  function defined in a block against a call.
- **Stackful coroutines**: `await f(args)` suspends the running `Task` from any
  depth of calls and hands `f` its continuation, a one-shot `Cont(T)`; dropping
  a continuation that was never resumed cancels the task and unwinds its stack,
  dropping what it owns.
- **LLVM (`llvmlite`) backend & guaranteed TCO**: emits LLVM 18+ IR with
  `tailcc` (`musttail call tailcc` gives arbitrary-signature O(1)-stack tail
  calls even at `-O0`), thin C FFI wrappers, a C ABI header, and a single
  native C11 runtime (`src/volute/runtime/`), built and linked by Bazel with
  `clang`.

See [doc/language.md](doc/language.md) for the full language, compiler, and
runtime reference, and [examples/](examples/) for runnable programs.

## Build and run

Bazel builds Volute programs, run through `bazelisk`, which fetches the version
in `.bazelversion`. The compiler writes each program's LLVM IR, its C wrappers
and its C header. A hermetic clang that Bazel downloads (the
[`llvm`](https://github.com/hermeticbuild/hermetic-llvm) module), with its own
C library headers and runtimes for each target, builds them and links them with
the runtime. Bazel brings its own Python and the packages `uv.lock` pins, so
building needs only `bazelisk`:

```sh
bazelisk run //examples:hello_world
bazelisk build -c opt //examples:fibonacci
bazelisk test //...
```

A package is a directory under `packages/`, and a `volute_library` of its
name: the modules under its `src/`, which import from one another and from
the packages in `deps`, and from no other. A program is a `volute_binary`,
which runs its `main` (or pass `entry = "<function>"`). Its `deps` are the
packages it imports from, and the `cc_library` targets that define its
externs:

```starlark
load("//bazel:defs.bzl", "volute_binary", "volute_library")

volute_library(
    name = "xml",
    srcs = glob(["src/**/*.volute"]),
    deps = ["//packages/list"],
)

volute_binary(
    name = "demo",
    src = "app/demo.volute",
    deps = [":tensor"],
)
```

The compiler is told what each depends on, and an import from a package that
is not among them is an error, even where another dependency reaches it.

`bazelisk run //packages/tensor:demo` differentiates a small network and takes
a step down its gradient.

`//packages/vulkan` is Vulkan itself, a function for each command
([doc/vulkan.md](doc/vulkan.md)), written from the registry that Vulkan is
specified in by a Volute program: `packages/vulkan/generate.volute`, over the
XML parser in `packages/xml`. `packages/vulkan/BUILD.bazel` gives it a
`cc_library` of its C, over headers that Bazel downloads, and it finds the
system's Vulkan when a program first makes an instance: `bazelisk run
//packages/vulkan:compute` squares numbers on the GPU wherever there is a
driver, and `bazelisk test //packages/vulkan:compute_test` checks what it
prints. `packages/vulkan/app/picture.volute` renders a triangle into an image
with `bazelisk run //packages/vulkan:picture_drawn`, and traces rays at the
same triangle with `//packages/vulkan:picture_traced`.

Bazel's platform sets the `cfg(os = ..., arch = ...)` a program is compiled
for, and `select()` picks a C library for a platform. The toolchain
cross-compiles from any of them: `bazelisk build
--platforms=@llvm//platforms:windows_x86_64 //examples:hello_world` writes a
Windows executable. CI builds and runs programs on x86-64 Linux, aarch64 Linux,
aarch64 macOS, and x86-64 Windows; aarch64 Windows executables cross-compile,
with no CI runner.

`bazelisk run //src/volute:volutec -- compile FILE.volute -o OUT` writes
`OUT.ast`, `OUT.ll`, `OUT_ffi.c` and `OUT.h`; `--target <triple>` picks the
platform. `--package NAME ROOT [DEPENDENCY ...]` gives a package, and
`--dependency NAME` one that the program imports from, as Bazel does for
`deps`.

## Development

Targets Python 3.14 and C11. The compiler is a uv project in `src/volute`,
built with `uv_build`: `uv sync` installs it in `.venv` for an editor and the
type checker, and Bazel builds what runs. With `bazelisk` and `uv`:

- `bazelisk test //...` — the compiler's tests, a check that the parser in
  `tree-sitter-volute/src` is what `grammar.js` generates, and every program in
  `tests/programs` and `examples/`, each of which must print its `.out` file
  (or, without one, fail).
- `bazelisk run //bazel:check` — `ruff`, strict `basedpyright` (no explicit or
  inferred `Any`) and `volute format --check`; uv installs the tools from
  `uv.lock`.
- `bazelisk run //bazel:format` — format Python and Volute files.
- `bazelisk run //tree-sitter-volute:generate` — generate the parser from
  `grammar.js`, after changing it.
- `bazelisk run //packages/vulkan:generate` — write `vulkan` from `vk.xml`,
  after changing its generator or the Vulkan headers that `MODULE.bazel` pins.
- `bazelisk run //tests:fuzz -- tests/programs/fuzz SEED ROUNDS` — write random
  programs with what they must print, for `bazelisk test` to run.

On NixOS, which keeps bash out of `/bin`, `tools/bazel` and `.bazelrc` point
Bazel at the system's; what Bazel downloads runs through nix-ld.
