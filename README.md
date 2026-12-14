# `volute`

A small, pure functional, value-oriented programming language with Perceus
reference counting, guaranteed `tailcc` tail-call optimization, stackful
coroutines, and an LLVM IR backend (`llvmlite`), built by Bazel with `clang`
into 64-bit native executables (`x86_64` and `aarch64` on Linux and Windows,
`aarch64` on macOS).

```volute
Vec2 = struct { x: f32, y: f32 };

scale = λ (v: Vec2, k: f32) Vec2 => Vec2 { x = v.x * k, y = v.y * k };

impl _ = Display(Vec2) { display = λ (it) => fmt("({}, {})", it.x, it.y) };

# A typeclass is a function from a type to a struct of functions.
Area = λ (T: Type) => struct { area: Π (it: T) f32 };

Shape = enum { Circle { radius: f32 }, Rect { size: Vec2 } };

impl _ = Area(Shape) {
  area = λ (it) => match (it) {
    Shape.Circle { radius } => 3.14159 * radius * radius,
    Shape.Rect { size } => size.x * size.y,
  },
};

List = λ (T: Type) => enum { Nil, Cons { head: T, tail: Arc(List(T)) } };

total = λ [T: Type, impl a: Area(T)] (items: Arc(List(T)), acc: f32) f32 => match (arc.get(items)) {
  List(T).Nil => acc,
  List(T).Cons { head, tail } => total(tail, acc + a.area(head)),
};

main = λ! () => (
  size = Vec2 { x = 3.0, y = 4.0 }:scale(2.0);
  rest = arc.new(List(Shape).Cons { head = Shape.Rect { size = size }, tail = arc.new(List(Shape).Nil) });
  shapes = arc.new(List(Shape).Cons { head = Shape.Circle { radius = 2.0 }, tail = rest });
  print(fmt("size={} total={}\n", size, total(shapes, 0.0)))
);

print = extern Π! (text: Text) unit from "volute_runtime__print_utf8";
```

- **Everything is a value**: a function, a type and a typeclass are all bound
  with `name = value;`. `Box = λ (T: Type) => struct { value: T };` is a
  function from a type to a type, and `Box(i32)` is a type, written as the
  call it is. A typeclass is a function from a type to a struct of functions,
  an instance is a value offered with `impl`, and a parameter marked `impl` is
  found by search.
- **Static values**: a type may mention a value, as `Arr(f32, n)` does, and
  what a type mentions is known while compiling. A function is compiled once
  for each combination of static arguments, and checked once, where it is
  written: a comparison of types that waits on a static value is asked again
  in each copy.
- **Pure immutable values & Perceus RC**: `struct`, `enum`, and `Arr(T, n)`
  arrays use natural C11 alignment. `Arc(T)` is a single-word stb-style
  reference-counted pointer (`rc` at `ptr - 8`); `Span(T)` is a 3-word
  `{ data, len, box }` bounds-checked slice with O(1) zero-copy `subspan` and
  Perceus copy-on-write `set`; `Ptr(T)` is an opaque raw FFI pointer.
  Recursive types drop in O(1) stack, dying boxes are reused in place, and
  recursion that ends in a constructor, such as `map` over a list, runs in
  O(1) stack. A function is a value too, holding what it mentions.
- **Effects in the type**: a function that prints, reads the clock or drives
  a device is a `λ!`, of type `Π!`, and a `λ` calls none: what it gives
  depends on its arguments alone, so it may run while compiling. `trust`
  takes a function on its word where its effects cannot be seen from outside.
- **Static guarantees**: generic code is held to what its `impl` parameters
  give it; `match` is exhaustive; `perceus.verify` statically checks ownership
  balance on every path; the grammar is conflict-free LR(1).
- **Stackful coroutines**: `await f(args)` suspends the running `Task` from any
  depth of calls and hands `f` its continuation, a one-shot `Cont(T)`; dropping
  a continuation that was never resumed cancels the task and unwinds its stack,
  dropping what it owns.
- **LLVM (`llvmlite`) backend & guaranteed TCO**: emits LLVM 18+ IR with
  `tailcc` (`musttail call tailcc` gives arbitrary-signature O(1)-stack tail
  calls even at `-O0`), thin C FFI wrappers, a C ABI header, and a single
  native C11 runtime (`volute/runtime/`), built and linked by Bazel with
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

A program is a `volute_binary`, which runs its `main` (or pass
`entry = "<function>"`). Its `deps` are the `volute_library` targets it
imports, and the `cc_library` targets that define its externs:

```starlark
load("//bazel:defs.bzl", "volute_binary")

volute_binary(
    name = "tensor_demo",
    src = "tensor_demo.volute",
    deps = [
        "//src:tensor",
        "//src/tensor:cpu",
        "//src/tensor:sym",
    ],
)
```

`bazelisk run //app:tensor_demo` differentiates a small network and takes a
step down its gradient.

`//src:vulkan` is Vulkan itself, a function for each command
([doc/vulkan.md](doc/vulkan.md)), written from the registry that Vulkan is
specified in by a Volute program: `src/vulkan/generate.volute`, over the XML
parser in `src/xml.volute`. `src/vulkan/BUILD.bazel` gives it a `cc_library`
of its C, over headers that Bazel downloads, and it finds the system's Vulkan
when a program first makes an instance: `bazelisk run //app:vulkan_compute`
squares numbers on the GPU wherever there is a driver, and `bazelisk test
//app:vulkan_compute_test` checks what it prints. `app/vulkan_picture.volute`
renders a triangle into an image with `bazelisk run //app:vulkan_picture_drawn`,
and traces rays at the same triangle with `//app:vulkan_picture_traced`.

Bazel's platform sets the `cfg(os = ..., arch = ...)` a program is compiled
for, and `select()` picks a C library for a platform. The toolchain
cross-compiles from any of them: `bazelisk build
--platforms=@llvm//platforms:windows_x86_64 //examples:hello_world` writes a
Windows executable. CI builds and runs programs on x86-64 Linux, aarch64 Linux
and aarch64 macOS; Windows executables build, but have never run.

`bazelisk run //volute:volutec -- compile FILE.volute -o OUT` writes
`OUT.ast`, `OUT.ll`, `OUT_ffi.c` and `OUT.h`; `--target <triple>` picks the
platform.

## Development

Targets Python 3.14 and C11, with `bazelisk` and `uv`:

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
- `bazelisk run //src/vulkan:generate` — write `vulkan` from `vk.xml`, after
  changing its generator or the Vulkan headers that `MODULE.bazel` pins.
- `bazelisk run //tests:fuzz -- tests/programs/fuzz SEED ROUNDS` — write random
  programs with what they must print, for `bazelisk test` to run.

On NixOS, which keeps bash out of `/bin`, `tools/bazel` and `.bazelrc` point
Bazel at the system's; what Bazel downloads runs through nix-ld.
