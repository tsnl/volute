# `volute`

A small, pure functional, value-oriented programming language with Perceus
reference counting, guaranteed `tailcc` tail-call optimization, stackful
coroutines, and an LLVM IR backend (`llvmlite`), built by Bazel with `clang`
into 64-bit native executables (`x86_64` and `aarch64` on Linux and Windows,
`aarch64` on macOS).

```volute
struct Vec2 { x: Float32, y: Float32 }
  def scale(self, k: Float32) noa -> Vec2 =
    Vec2 { x = self.x * k, y = self.y * k }

impl Vec2: Display =
  def display(self) -> Text = fmt("({}, {})", self.x, self.y)

trait Area =
  def area(self) noa -> Float32

enum Shape
  | Circle { radius: Float32 }
  | Rect { size: Vec2 }

impl Shape: Area =
  def area(self) noa -> Float32 =
    match self with
      | Shape::Circle { radius } -> 3.14159 * radius * radius
      | Shape::Rect { size } -> size.x * size.y

enum List<T>
  | Nil
  | Cons { head: T, tail: Arc<List<T>> }

struct Demo
  def total<T: Area>(items: Arc<List<T>>, acc: Float32) noa -> Float32 =
    match items.get() with
      | List::Nil -> acc
      | List::Cons { head, tail } -> Demo::total(tail, acc + head.area())

  def main() =
    let size = Vec2 { x = 3.0, y = 4.0 }.scale(2.0) in
    let rest = Arc::new(List::Cons { head = Shape::Rect { size = size }, tail = Arc::new(List::Nil) }) in
    let shapes = Arc::new(List::Cons { head = Shape::Circle { radius = 2.0 }, tail = rest }) in
    Print::print(fmt("size={} total={}\n", size, Demo::total(shapes, 0.0)))

struct Print
  extern def print(text: Text) noa from "volute_runtime__print_utf8"
```

- **Pure immutable values & Perceus RC**: `struct`, `enum`, and `[N]T` arrays
  use natural C11 alignment. `Arc<T>` is a single-word stb-style reference-counted
  pointer (`rc` at `ptr - 8`); `Span<T>` is a 3-word `{ data, len, box }`
  bounds-checked slice with O(1) zero-copy `subspan` and Perceus copy-on-write
  `set`; `Ptr<T>` is an opaque raw FFI pointer. Recursive types drop in O(1)
  stack, dying boxes are reused in place, and recursion that ends in a
  constructor, such as `map` over a list, runs in O(1) stack.
- **Static guarantees**: `noa` statically verifies that a function's body
  never heap-allocates; traits and bounded generics check once at declaration
  and monomorphize; `match` is exhaustive; `perceus.verify` statically checks
  ownership balance on every path; the grammar is conflict-free LR(1).
- **Stackful coroutines**: `await f(args)` suspends the running `Task` from any
  depth of calls and hands `f` its continuation, a one-shot `Cont<T>`; dropping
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

A program is a `volute_binary`, which runs `Main`'s `main` (or pass
`entry = "<Struct>"`). Its `deps` are the `volute_library` targets it imports,
and the `cc_library` targets that define its `extern def`s:

```starlark
load("//bazel:defs.bzl", "volute_binary")

volute_binary(
    name = "tensor_demo",
    src = "tensor_demo.volute",
    deps = [
        "//src:tensor",
        "//src/tensor:cpu",
        "//src/tensor:gpu",
        "//src/tensor:sym",
    ],
)
```

`src/tensor/BUILD.bazel` gives the GPU tensors a `cc_library` of their C over
wgpu-native, which Bazel downloads, so `bazelisk run //app:tensor_demo` trains a
small network on the GPU (on Linux, given a Vulkan driver).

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
- `bazelisk run //tests:fuzz -- tests/programs/fuzz SEED ROUNDS` — write random
  programs with what they must print, for `bazelisk test` to run.

On NixOS, which keeps bash out of `/bin`, `tools/bazel` and `.bazelrc` point
Bazel at the system's; what Bazel downloads runs through nix-ld.
