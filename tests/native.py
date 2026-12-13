"""Build a lowered program into a native executable with clang, for the tests.

Bazel builds programs for users (`bazel/defs.bzl`); the tests build hundreds
of small programs, so they call clang once for each instead.
"""

import os
import shutil
import subprocess
from pathlib import Path

from volute import llvm, mir, vocab

__all__ = ["CLANG", "RUNTIME_DIR", "build"]


#
# Public API
#


def build(
    program: mir.Program,
    output: Path,
    opt_level: str = "0",
    c_files: tuple[Path, ...] = (),
) -> Path:
    """Write `<output>.ll` and `<output>_ffi.c`, then compile and link them with the runtime."""
    assert CLANG is not None
    unit = llvm.emit(program)
    ll_path = output.with_name(f"{output.name}.ll")
    ffi_path = output.with_name(f"{output.name}_ffi.c")
    ll_path.write_text(unit.ir, encoding="utf-8")
    ffi_path.write_text(unit.ffi, encoding="utf-8")
    subprocess.run(
        (
            CLANG,
            f"--target={program.config.triple}",
            f"-O{opt_level}",
            "-fexceptions",
            "-Wno-override-module",
            f"-I{RUNTIME_DIR}",
            str(ll_path),
            str(ffi_path),
            str(RUNTIME_DIR / "volute_runtime.c"),
            str(RUNTIME_DIR / "volute_fiber.c"),
            str(RUNTIME_DIR / fcontext_filename(program.config)),
            *map(str, c_files),
            "-lm",
            "-o",
            str(output),
        ),
        check=True,
        capture_output=True,
        text=True,
    )
    return output


def find_clang() -> str | None:
    """`CC` when it names a clang (a sanitizer wrapper, say), or else clang on `PATH`."""
    cc = os.environ.get("CC", "")
    return cc if "clang" in Path(cc).name else shutil.which("clang")


CLANG = find_clang()
RUNTIME_DIR = Path(__file__).resolve().parents[1] / "volute" / "runtime"


#
# Runtime files
#


def fcontext_filename(config: vocab.BuildConfig) -> str:
    match config.os, config.arch:
        case (("linux" | "macos"), "x86_64"):
            return "fcontext_x86_64_sysv.S"
        case "windows", "x86_64":
            return "fcontext_x86_64_win.S"
        case (("linux" | "macos"), "aarch64"):
            return "fcontext_aarch64_aapcs.S"
        case "windows", "aarch64":
            return "fcontext_aarch64_win.S"
