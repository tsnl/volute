"""Compile Volute programs to LLVM IR and C, and format Volute source."""

import argparse
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from pprint import pformat
from typing import cast

from . import elaborator, formatter, llvm, mir, perceus, tir, vocab
from .excepts import InternalError, UserError
from .parser import Parser

__all__ = ["main", "run"]


#
# Public API
#


def main() -> None:
    """Run the command on a thread with room for deep recursion: a program's
    static calls run on the compiler's own stack."""
    sys.setrecursionlimit(RECURSION_LIMIT)
    threading.stack_size(STACK_SIZE)
    outcome: list[BaseException] = []

    def guarded() -> None:
        try:
            run()
        except BaseException as error:
            outcome.append(error)

    thread = threading.Thread(target=guarded)
    thread.start()
    thread.join()
    if outcome:
        raise outcome[0]


RECURSION_LIMIT = 200_000
STACK_SIZE = 1 << 30


def run() -> None:
    # `bazel run` starts a program among its runfiles; work where it was asked.
    os.chdir(os.environ.get("BUILD_WORKING_DIRECTORY", "."))
    args_parser = build_arg_parser()
    args = parse_cli_args(args_parser)
    parser = Parser()
    try:
        match args:
            case CompileArgs():
                run_compiler(parser, args)
            case FormatArgs():
                run_format(parser, args)
    except UserError as error:
        args_parser.exit(
            1, f"{error.loc.as_link()}: error[{error.id}]: {error.message}\n"
        )
    except InternalError as error:
        where = f"{error.loc.as_link()}: " if error.loc is not None else ""
        args_parser.exit(2, f"{where}internal compiler error: {error.message}\n")
    except (OSError, UnicodeError) as error:
        args_parser.exit(1, f"{error}\n")


#
# Commands
#


def run_compiler(parser: Parser, args: CompileArgs) -> None:
    """Write `<output>.ast`, `<output>.ll`, `<output>_ffi.c` and `<output>.h`."""
    parsed = parser.parse_program(args.path, Path.cwd() / "src")
    entry_file = parsed.modules[parsed.entry]
    write_output(args.output, ".ast", pformat(entry_file, sort_dicts=False) + "\n")
    checked = elaborator.elaborate(parsed, args.entry, args.config)
    unit = llvm.emit(perceus.apply(mir.lower(tir.specialize(checked))))
    write_output(args.output, ".ll", unit.ir)
    write_output(args.output, "_ffi.c", unit.ffi)
    write_output(args.output, ".h", unit.header)


def run_format(parser: Parser, args: FormatArgs) -> None:
    changed = formatter.format_files(
        args.paths, parser.tree_sitter_parser, check=args.check
    )
    if args.check and changed:
        for path in changed:
            print(path)
        raise SystemExit(1)


#
# Arguments
#


type CliArgs = CompileArgs | FormatArgs


@dataclass(frozen=True)
class CompileArgs:
    path: Path
    entry: str
    output: Path
    config: vocab.BuildConfig

    @staticmethod
    def from_argparse_namespace(args: argparse.Namespace) -> CompileArgs:
        return CompileArgs(
            path=cast(Path, args.path),
            entry=cast(str, args.entry),
            output=cast(Path, args.output),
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
    path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
