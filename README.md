# Volute

A proof assistant and pure functional language for everyday programs.

Volute is being rewritten from scratch in Rust. What is here today is the two
pieces from outside that the compiler is built on, each with a test:

- **The parser**, which [tree-sitter](https://tree-sitter.github.io/)
  generates from [`tree-sitter-volute/grammar.js`](tree-sitter-volute/grammar.js).
  The compiler and the [Zed extension](editors/zed) share it.
- **The kernel**, [nanoda](https://github.com/ammkrn/nanoda_lib): a checker for
  Lean 4's logic. A proof will rest on it, and not on the compiler.

The parser takes the new language whole:
[`tests/syntax/every_form.volute`](tests/syntax/every_form.volute) has one of
each form. The previous compiler, its libraries and its language reference are
on the branch `archive/main-v9`.

## Build and test

You need [rustup](https://rustup.rs/) and a C compiler; `rust-toolchain.toml`
pins the rest. On NixOS, `nix-shell` has both.

```sh
cargo test
cargo run -- parse FILE.volute
```

`parse` prints a file's syntax tree, or where its first syntax error is.
