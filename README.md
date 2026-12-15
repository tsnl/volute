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

See [doc/language.md](doc/language.md) for the language and its standard library,
[examples/](examples/) for runnable programs, and [packages/](packages/) for
libraries (including [`graph`](doc/graph.md), `images` and [Vulkan](doc/vulkan.md)).
