"""Tree-sitter concrete syntax tree (CST) datatypes and token accessors."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

import tree_sitter
import tree_sitter_volute

from . import source, vocab
from .excepts import UserError

__all__ = [
    "ESCAPES",
    "File",
    "Program",
    "check_syntax",
    "decode_format",
    "decode_string",
    "field_text",
    "make_ts_parser",
    "node_loc",
    "node_text",
    "required_child",
]


#
# Public API
#


@dataclass(frozen=True)
class File:
    """A syntax-checked Tree-sitter concrete syntax tree for one source file."""

    source: source.File
    data: bytes
    root: tree_sitter.Node


@dataclass(frozen=True)
class Program:
    """An entire parsed module graph: prelude, entry module, and active
    transitive imports as concrete syntax trees."""

    entry: str
    modules: Mapping[str, File]
    config: vocab.BuildConfig


def make_ts_parser() -> tree_sitter.Parser:
    return tree_sitter.Parser(tree_sitter.Language(tree_sitter_volute.language()))


def check_syntax(
    root: tree_sitter.Node, file: source.File, data: bytes | None = None
) -> None:
    """Raise a located error for the innermost invalid or missing node."""
    if not root.has_error:
        return
    if data is None:
        data = file.text.encode("utf-8")
    for child in root.children:
        check_syntax(child, file, data)
    if root.is_missing:
        expected = EXPECTED_NAMES.get(root.type, root.type)
        message = f"expected {expected}"
    elif root.is_error and not root.named_children:
        snippet = node_text(root).splitlines()[0] if node_text(root) else ""
        message = f"unexpected {snippet}" if snippet else "invalid syntax"
    else:
        message = "invalid syntax"
    raise UserError(node_loc(file, root, data), "invalid-syntax", message)


def node_loc(
    file: source.File, node: tree_sitter.Node, data: bytes | None = None
) -> source.Loc:
    raw = file.text.encode("utf-8") if data is None else data
    return source.Loc(
        file,
        source.Span(
            source.Cursor(
                node.start_byte,
                node.start_point.row,
                char_column(raw, node.start_byte),
            ),
            source.Cursor(
                node.end_byte,
                node.end_point.row,
                char_column(raw, node.end_byte),
            ),
        ),
    )


def node_text(node: tree_sitter.Node) -> str:
    assert node.text is not None
    return node.text.decode("utf-8")


def required_child(node: tree_sitter.Node, name: str) -> tree_sitter.Node:
    child = node.child_by_field_name(name)
    assert child is not None, f"{node.type} missing required field {name!r}"
    return child


def field_text(node: tree_sitter.Node, name: str) -> str:
    return node_text(required_child(node, name))


def decode_string(text: str, loc: source.Loc) -> str:
    def decode(found: re.Match[str]) -> str:
        escape = found.group(1)
        if escape in ESCAPES:
            return ESCAPES[escape]
        code = int(escape[2:-1], 16) if len(escape) > 1 else -1
        if not (0 <= code < 0xD800 or 0xE000 <= code <= 0x10FFFF):
            raise UserError(loc, "invalid-escape", f"invalid string escape \\{escape}")
        return chr(code)

    return ESCAPE.sub(decode, text[1:-1])


def decode_format(text: str, loc: source.Loc) -> tuple[str, ...]:
    pieces = [""]
    for part in FORMAT.split(decode_string(text, loc)):
        if part == "{}":
            pieces.append("")
        elif part in ("{{", "}}"):
            pieces[-1] += part[0]
        elif "{" in part or "}" in part:
            raise UserError(
                loc,
                "invalid-format",
                "a format holds a value with `{}`; write `{{` or `}}` for a brace",
            )
        else:
            pieces[-1] += part
    return tuple(pieces)


#
# Helpers
#


def char_column(data: bytes, byte_offset: int) -> int:
    line_start = data.rfind(b"\n", 0, byte_offset) + 1
    return len(data[line_start:byte_offset].decode("utf-8", errors="replace"))


EXPECTED_NAMES: Mapping[str, str] = {
    "name": "a name",
    "string_literal": "a string literal",
    "int_literal": "an integer literal",
    "float_literal": "a float literal",
    "module_path": "a module path",
}

FORMAT = re.compile(r"(\{\{|\}\}|\{\})")
ESCAPE = re.compile(r"\\(u\{[0-9a-fA-F]{1,6}\}|.)")
ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "\\": "\\", '"': '"'}
