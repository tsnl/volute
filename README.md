# `volute`

Volute is a statically dependently typed, pure functional programming language
designed for performance rivaling C and Rust, using Perceus reference counting
and LLVM to compile to native executables.

[![Volute example](doc/example.svg)](doc/example.volute)

Volute uses [Bazel](https://bazel.build/) as its build system and package
manager, allowing Volute code to integrate with almost any other language
idiomatically and hermetically. With
[`bazelisk`](https://github.com/bazelbuild/bazelisk) installed, Bazel fetches
a hermetic toolchain and all dependencies:

```sh
bazelisk run //doc:example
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
)

volute_binary(
    name = "write_module",
    src = "generate.volute",
    entry = "module",
    deps = ["//packages/xml"],
)
```

The compiler is told what each depends on, and an import from a package that
is not among them is an error, even where another dependency reaches it.

`//packages/graph` is values that a program works out when it runs
([doc/graph.md](doc/graph.md)): a graph of them is lowered to a program of
buffers and steps, which the host runs, or a GPU through
`//packages/graph_vulkan`, with shaders written as SPIR-V for it. `bazelisk run
//packages/graph:demo` differentiates a small network and takes a step down
its slope, and `//packages/graph_vulkan:picture_test` draws triangles in the
middle of a program.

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

`//packages/images` reads and writes pictures: `decode` gives the pixels that the
bytes of a PNG, JPEG, BMP, TGA, GIF, PSD, PNM or Radiance HDR file hold, and
`encode` the bytes of a PNG, JPEG, BMP or TGA file that holds them, both over
stb_image and stb_image_write, which Bazel downloads. `read` and `write` take
a path, through the standard library's `std.fs`.

The standard library beyond the prelude is under `std`, and a module imports
what it uses: `std.span`, `std.text`, `std.list`, `std.map`, `std.hash`,
`std.option`, `std.result`, `std.math`, `std.ascii`, `std.reflect` and `std.fs`
([doc/language.md](doc/language.md#the-standard-library-std)).

Bazel's platform sets the `cfg(os = ..., arch = ...)` a program is compiled
for, and `select()` picks a C library for a platform. The toolchain
cross-compiles from any of them: `bazelisk build
--platforms=@llvm//platforms:windows_x86_64 //examples:hello_world` writes a
Windows executable. CI builds and runs programs on x86-64 Linux, aarch64 Linux
and aarch64 macOS; Windows executables build, but have never run.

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
