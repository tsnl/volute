"""Built-in type names, operators, target triples, and primitive type rules."""

import math
import platform
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

__all__ = [
    "ARCHES",
    "BINARY_CLASSES",
    "FLOATS",
    "INTEGERS",
    "INT_BITS",
    "MAX_ARRAY_LENGTH",
    "NUMBERS",
    "OSES",
    "SIGNED",
    "UNARY_CLASSES",
    "Arch",
    "BinaryOperator",
    "BuildConfig",
    "ExprBinaryOperator",
    "Os",
    "PrimitiveType",
    "UnaryOperator",
    "binary_result",
    "build_config",
    "host_arch",
    "host_os",
    "limits",
    "literal_fits",
    "round_float",
    "unary_result",
]


#
# Public API
#


type PrimitiveType = Literal[
    "i8",
    "i16",
    "i32",
    "i64",
    "u8",
    "u16",
    "u32",
    "u64",
    "usize",
    "f16",
    "bf16",
    "f32",
    "f64",
    "bool",
    "unit",
    "never",
]

type UnaryOperator = Literal["-", "!", "~"]

type BinaryOperator = Literal[
    "|",
    "^",
    "&",
    "==",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "<<",
    ">>",
    "+",
    "-",
    "*",
    "/",
    "%",
]

type LogicalOperator = Literal["and", "or"]

type ExprBinaryOperator = BinaryOperator | LogicalOperator

type Os = Literal["linux", "macos", "windows"]

type Arch = Literal["x86_64", "aarch64"]

OSES: tuple[Os, ...] = ("linux", "macos", "windows")
ARCHES: tuple[Arch, ...] = ("x86_64", "aarch64")

INT_BITS: Mapping[PrimitiveType, int] = {
    "i8": 8,
    "u8": 8,
    "i16": 16,
    "u16": 16,
    "i32": 32,
    "u32": 32,
    "i64": 64,
    "u64": 64,
    "usize": 64,
}

# The bits of precision of each float type, and its greatest exponent.
FLOAT_FORMATS: Mapping[PrimitiveType, tuple[int, int]] = {
    "f16": (11, 15),
    "bf16": (8, 127),
    "f32": (24, 127),
    "f64": (53, 1023),
}

# Maximum element count of a fixed array; keeps compile-time `array.fill`
# materialization and LLVM aggregate layouts bounded before ANF layout.
MAX_ARRAY_LENGTH = 1 << 20

SIGNED: tuple[PrimitiveType, ...] = ("i8", "i16", "i32", "i64")
UNSIGNED: tuple[PrimitiveType, ...] = ("u8", "u16", "u32", "u64", "usize")
INTEGERS: tuple[PrimitiveType, ...] = SIGNED + UNSIGNED
FLOATS: tuple[PrimitiveType, ...] = tuple(FLOAT_FORMATS)
NUMBERS: tuple[PrimitiveType, ...] = INTEGERS + FLOATS

UNARY_OPERATORS: tuple[UnaryOperator, ...] = ("-", "!", "~")
BINARY_OPERATORS: tuple[BinaryOperator, ...] = (
    "|",
    "^",
    "&",
    "==",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "<<",
    ">>",
    "+",
    "-",
    "*",
    "/",
    "%",
)

# The prelude's typeclass for each operator, and the field that holds its
# function. `==` and `<` are `Eq.eq` and `Ord.lt`, and the other comparisons
# are written with those two.
UNARY_CLASSES: Mapping[UnaryOperator, tuple[str, str]] = {
    "-": ("Neg", "neg"),
    "!": ("Not", "not"),
    "~": ("BitNot", "bit_not"),
}

BINARY_CLASSES: Mapping[BinaryOperator, tuple[str, str]] = {
    "+": ("Add", "add"),
    "-": ("Sub", "sub"),
    "*": ("Mul", "mul"),
    "/": ("Div", "div"),
    "%": ("Rem", "rem"),
    "&": ("BitAnd", "bit_and"),
    "|": ("BitOr", "bit_or"),
    "^": ("BitXor", "bit_xor"),
    "<<": ("Shl", "shl"),
    ">>": ("Shr", "shr"),
}


@dataclass(frozen=True)
class BuildConfig:
    os: Os
    arch: Arch
    triple: str


def build_config(triple: str | None = None) -> BuildConfig:
    if triple is not None:
        return parse_target_triple(triple)
    os_name = host_os()
    arch = host_arch()
    return parse_target_triple(DEFAULT_TRIPLES[os_name].format(arch=arch))


def host_os() -> Os:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    raise ValueError(f"unsupported host OS {sys.platform!r}; pass --target explicitly")


def host_arch() -> Arch:
    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        return "aarch64"
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    raise ValueError(
        f"unsupported host architecture {machine!r}; pass --target explicitly"
    )


def unary_result(operator: UnaryOperator, name: PrimitiveType) -> PrimitiveType | None:
    match operator:
        case "-" if name in FLOATS or name in SIGNED:
            return name
        case "~" if name in INTEGERS:
            return name
        case "!" if name == "bool":
            return "bool"
        case _:
            return None


def binary_result(
    operator: BinaryOperator, name: PrimitiveType
) -> PrimitiveType | None:
    """Result type of a primitive binary instruction."""
    if operator in ("==", "!=") and (name in NUMBERS or name == "bool"):
        return "bool"
    if operator in ("<", "<=", ">", ">=") and name in NUMBERS:
        return "bool"
    if operator in ("+", "-", "*", "/") and name in NUMBERS:
        return name
    if operator in ("%", "<<", ">>", "&", "|", "^") and name in INTEGERS:
        return name
    return None


def literal_fits(value: int, name: PrimitiveType) -> bool:
    low, high = limits(name)
    return low <= value <= high


def limits(name: PrimitiveType) -> tuple[int, int]:
    """The least and greatest values of an integer type."""
    bits = INT_BITS[name]
    if name in UNSIGNED:
        return 0, (1 << bits) - 1
    return -(1 << (bits - 1)), (1 << (bits - 1)) - 1


def round_float(value: int | float, name: PrimitiveType) -> float:
    """The `name` nearest `value`, ties to even, as the machine rounds: to a
    subnormal or a zero below the least normal number, and to an infinity
    past the greatest."""
    if value == 0 or not math.isfinite(value):
        return float(value)
    precision, emax = FLOAT_FORMATS[name]
    exponent = math.frexp(value)[1] if isinstance(value, float) else value.bit_length()
    quantum = max(exponent, 2 - emax) - precision
    units = round(Fraction(value) / Fraction(2) ** quantum)
    if units.bit_length() + quantum > emax + 1:
        return math.copysign(math.inf, value)
    return math.copysign(math.ldexp(abs(units), quantum), value)


#
# Target triple parsing
#


DEFAULT_TRIPLES: Mapping[Os, str] = {
    "linux": "{arch}-unknown-linux-gnu",
    "macos": "{arch}-apple-darwin",
    "windows": "{arch}-w64-windows-gnu",
}


def parse_target_triple(triple: str) -> BuildConfig:
    if not triple or any(ch.isspace() for ch in triple):
        raise ValueError(
            f"invalid target triple {triple!r}; expected <arch>-<vendor>-<os>"
        )
    parts = [part.lower() for part in triple.split("-")]
    if not 2 <= len(parts) <= 4 or any(not part for part in parts):
        raise ValueError(
            f"invalid target triple {triple!r}; expected <arch>-<vendor>-<os>"
        )
    arch_part = parts[0]
    if arch_part in ("x86_64", "amd64"):
        arch: Arch = "x86_64"
    elif arch_part in ("aarch64", "arm64"):
        arch = "aarch64"
    else:
        raise ValueError(
            f"unsupported target architecture {parts[0]!r} in {triple!r};"
            " expected x86_64 or aarch64"
        )
    os_candidates = (
        parts[1:2] if len(parts) == 2 else parts[2:3] if len(parts) == 4 else parts[1:3]
    )
    matched_os: set[Os] = set()
    for part in os_candidates:
        if part.startswith("linux"):
            matched_os.add("linux")
        elif part.startswith(("darwin", "macos")):
            matched_os.add("macos")
        elif part.startswith(("windows", "win32", "mingw")):
            matched_os.add("windows")
    if len(matched_os) != 1:
        raise ValueError(
            f"unsupported target OS in {triple!r}; expected linux, macos/darwin, or windows"
        )
    os_name = next(iter(matched_os))
    if (os_name, arch) == ("macos", "x86_64"):
        raise ValueError(f"unsupported target {triple!r}; macOS targets are aarch64")
    return BuildConfig(os=os_name, arch=arch, triple="-".join(parts))
