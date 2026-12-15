"""Compile Volute programs to LLVM IR and C, and format Volute source."""

import argparse
import contextlib
import os
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from pprint import pformat
from typing import cast

from . import elaborator, formatter, llvm, mir, perceus, tir, vocab
from .excepts import InternalError, UserError
from .parser import Package, Parser, make_ts_parser

__all__ = ["main", "run"]


#
# Public API
#


def main() -> None:
    """Entry point for the `volute` CLI."""
    run(with_large_stack=True)


def run(*, with_large_stack: bool = False) -> None:
    # `bazel run` starts a program among its runfiles; work where it was asked.
    if workdir := os.environ.get("BUILD_WORKING_DIRECTORY"):
        os.chdir(workdir)
    args_parser = build_arg_parser()
    args = parse_cli_args(args_parser)
    try:
        match args:
            case CompileArgs():
                if with_large_stack:
                    run_with_large_stack(lambda: run_compiler(Parser(), args))
                else:
                    run_compiler(Parser(), args)
            case FormatArgs():
                run_format(args)
    except UserError as error:
        args_parser.exit(1, f"{error}\n")
    except InternalError as error:
        args_parser.exit(2, f"{error}\n")
    except (OSError, UnicodeError) as error:
        args_parser.exit(1, f"{error}\n")


#
# Commands
#


def run_compiler(parser: Parser, args: CompileArgs) -> None:
    """Write `<output>.ast`, `<output>.ll`, `<output>_ffi.c` and `<output>.h`."""
    parsed = parser.parse_program(
        args.path, args.dependencies, args.packages, args.config
    )
    entry_file = parsed.modules[parsed.entry]
    checked = elaborator.elaborate(parsed, args.entry)
    unit = llvm.emit(perceus.apply(mir.lower(tir.specialize(checked))))
    write_output(args.output, ".ast", pformat(entry_file, sort_dicts=False) + "\n")
    write_output(args.output, ".ll", unit.ir)
    write_output(args.output, "_ffi.c", unit.ffi)
    write_output(args.output, ".h", unit.header)


def run_format(args: FormatArgs) -> None:
    changed = formatter.format_files(args.paths, make_ts_parser(), check=args.check)
    if args.check and changed:
        for path in changed:
            print(path)
        raise SystemExit(1)


#
# Large-stack execution for deep static recursion
#


RECURSION_LIMIT = 200_000
STACK_SIZES = (64 << 20, 16 << 20, 8 << 20)


def run_with_large_stack(action: Callable[[], None]) -> None:
    """Run `action` on a thread with room for deep recursion without leaking
    global recursion/stack-size mutations across calls."""
    previous_limit = sys.getrecursionlimit()
    previous_stack = threading.stack_size()
    sys.setrecursionlimit(max(previous_limit, RECURSION_LIMIT))
    try:
        thread = make_large_stack_thread(action)
        if thread is None:
            action()
            return
        outcome: list[BaseException] = []
        target = thread
        target(outcome)
        if outcome:
            raise outcome[0]
    finally:
        sys.setrecursionlimit(previous_limit)
        with contextlib.suppress(ValueError):
            threading.stack_size(previous_stack)


def make_large_stack_thread(
    action: Callable[[], None],
) -> Callable[[list[BaseException]], None] | None:
    for size in STACK_SIZES:
        try:
            threading.stack_size(size)
        except ValueError:
            continue

        def runner(outcome: list[BaseException]) -> None:
            def guarded() -> None:
                try:
                    action()
                except BaseException as error:
                    outcome.append(error)

            t = threading.Thread(target=guarded)
            t.start()
            t.join()

        return runner
    return None


#
# Arguments
#


type CliArgs = CompileArgs | FormatArgs


@dataclass(frozen=True)
class CompileArgs:
    path: Path
    entry: str
    output: Path
    dependencies: tuple[str, ...]
    packages: Mapping[str, Package]
    config: vocab.BuildConfig

    @staticmethod
    def from_argparse_namespace(args: argparse.Namespace) -> CompileArgs:
        output = cast(Path, args.output)
        if not output.name:
            raise ValueError(
                f"invalid output path {str(output)!r}: expected a file stem"
            )
        dependencies = tuple(cast(list[str], args.dependency))
        packages = dict(map(named_package, cast(list[list[str]], args.package)))
        named = {
            *dependencies,
            *(name for package in packages.values() for name in package.dependencies),
        }
        if missing := sorted(named - packages.keys()):
            raise ValueError(f"no --package for {', '.join(missing)}")
        return CompileArgs(
            path=cast(Path, args.path),
            entry=cast(str, args.entry),
            output=output,
            dependencies=dependencies,
            packages=packages,
            config=vocab.build_config(cast(str | None, args.target)),
        )


@dataclass(frozen=True)
class FormatArgs:
    paths: tuple[Path, ...]
    check: bool

    @staticmethod
    def from_argparse_namespace(args: argparse.Namespace) -> FormatArgs:
        paths = tuple(cast(list[Path], args.paths)) or (Path("."),)
        return FormatArgs(paths=paths, check=cast(bool, args.check))


def named_package(written: list[str]) -> tuple[str, Package]:
    match written:
        case [name, root, *dependencies]:
            return name, Package(Path(root), tuple(dependencies))
        case _:
            raise ValueError(
                "--package takes a name, then the directory of its modules, then"
                " the packages it depends on"
            )


def parse_cli_args(args_parser: argparse.ArgumentParser) -> CliArgs:
    raw = args_parser.parse_args()
    if cast(str, raw.command) == "format":
        return FormatArgs.from_argparse_namespace(raw)
    try:
        return CompileArgs.from_argparse_namespace(raw)
    except ValueError as error:
        args_parser.error(str(error))


def build_arg_parser() -> argparse.ArgumentParser:
    args_parser = argparse.ArgumentParser(
        description="Compile Volute programs to LLVM IR and C, or format them."
    )
    commands = args_parser.add_subparsers(dest="command", required=True)
    configure_compile_arguments(
        commands.add_parser("compile", help="Compile a Volute program to LLVM IR and C")
    )
    configure_format_arguments(
        commands.add_parser("format", help="Format Volute source files in place")
    )
    return args_parser


def configure_compile_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("path", type=Path, help="Volute source file")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        required=True,
        help="write <output>.ast, <output>.ll, <output>_ffi.c and <output>.h",
    )
    parser.add_argument(
        "--entry",
        default="main",
        help="the function the program starts in (default: main)",
    )
    parser.add_argument(
        "--dependency",
        action="append",
        default=[],
        metavar="NAME",
        help="a package the program imports from; give one for each",
    )
    parser.add_argument(
        "--package",
        action="append",
        default=[],
        nargs="+",
        metavar=("NAME ROOT", "DEPENDENCY"),
        help="a package: the modules NAME and NAME.* are the files under ROOT,"
        " and import from each DEPENDENCY; give one for each package the"
        " program reaches",
    )
    parser.add_argument(
        "--target",
        default=None,
        help="target triple (e.g. x86_64-unknown-linux-gnu, aarch64-apple-darwin, x86_64-w64-windows-gnu)",
    )


def configure_format_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="Volute source files or directories (defaults to current directory)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check whether files are formatted without modifying them",
    )


#
# Output files
#


def write_output(stem: Path, suffix: str, text: str) -> None:
    path = stem.with_name(stem.name + suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
