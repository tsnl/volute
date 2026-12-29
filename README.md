# Volute

A proof assistant and pure functional language for everyday programs.

Volute is being rewritten from scratch in Rust. The compiler handles one
program so far, for any number that fits:

```volute
main () i32 := 42;
```

It becomes an npm package that exits with that number, where the number is an
exit status (0 to 255). On the way, a
kernel for Lean 4's logic, [nanoda](https://github.com/ammkrn/nanoda_lib),
checks what the compiler made of it, so that a proof will rest on the kernel
and not on the compiler.

[`TOUR.md`](TOUR.md) is a guided reading of the compiler. The parser is ahead
of it and takes the new language whole:
[`tests/syntax/every_form.volute`](tests/syntax/every_form.volute) has one of
each form. The previous compiler, its libraries and its language reference are
on the branch `archive/main-v9`.

## Build and test

You need [rustup](https://rustup.rs/), a C compiler and
[Node](https://nodejs.org/) 24 or later. On NixOS, `nix-shell` has all three.

```sh
cargo test
cargo run -- build tests/programs/main_returns_its_status.volute target/out
node target/out/main.mjs
cargo run -- parse FILE.volute
```

`build FILE DIRECTORY` writes the package into `DIRECTORY`, over files of the
same names, and what the kernel was asked to check into `DIRECTORY.ndjson`
beside it.

`parse` prints a file's syntax tree, or where its first syntax error is.
