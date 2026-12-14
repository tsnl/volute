"""Format Volute source files directly from Tree-sitter concrete syntax trees.

There is no line width. A comma-separated list written with a trailing comma,
or holding an item that takes several lines, is laid out one item per line
with trailing commas; any other list stays on one line. A block and a `match`
always take several lines. Comments sit on their own lines directly above the
node they belong to.
"""

import math
import os
from bisect import bisect_left
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import tree_sitter

from . import source
from .parser import (
    check_syntax,
    decode_format,
    decode_string,
    make_ts_parser,
    node_loc,
    node_text,
)

__all__ = ["format_files", "format_source"]


#
# Public API
#


def format_source(
    file: source.File, ts_parser: tree_sitter.Parser | None = None
) -> str:
    """Parse and format one Volute source file directly from its CST."""
    engine = make_ts_parser() if ts_parser is None else ts_parser
    root = engine.parse(file.text.encode("utf-8")).root_node
    check_syntax(root, file)
    return Formatter(file, place_comments(root)).format_file(root)


def format_files(
    paths: Sequence[Path],
    ts_parser: tree_sitter.Parser | None = None,
    *,
    check: bool = False,
) -> list[Path]:
    """Format Volute files (or directories recursively), returning paths that changed."""
    engine = make_ts_parser() if ts_parser is None else ts_parser
    changed: list[Path] = []
    for path in collect_volute_files(paths):
        original = path.read_bytes().decode("utf-8")
        formatted = format_source(source.File(path, original), engine)
        if formatted != original:
            changed.append(path)
            if not check:
                path.write_text(formatted, encoding="utf-8")
    return changed


#
# CST formatter
#


@dataclass(frozen=True)
class Formatter:
    file: source.File
    comments: Mapping[int, tuple[str, ...]]

    def format_file(self, root: tree_sitter.Node) -> str:
        export_node = root.child_by_field_name("export")
        import_node = root.child_by_field_name("import")
        sections = (
            "\n".join(comment_line(line) for line in self.node_comments(root)),
            self.format_export(export_node) if export_node is not None else "",
            self.format_imports(import_node) if import_node is not None else "",
            *(self.format_binding(b) for b in root.children_by_field_name("item")),
            "\n".join(comment_line(line) for line in self.comments.get(AFTER, ())),
        )
        text = "\n\n".join(section for section in sections if section)
        return f"{text}\n" if text else ""

    def format_export(self, node: tree_sitter.Node) -> str:
        names = [node_text(n) for n in node.children_by_field_name("name")]
        return commented(
            self.node_comments(node), f"export {braces(names, has_trailing(node))}"
        )

    def format_imports(self, node: tree_sitter.Node) -> str:
        groups = node.children_by_field_name("group")
        if not groups:
            return ""
        body = "\n".join(self.format_import(g) for g in groups)
        return commented(self.node_comments(node), f"import {{\n{indent(body)}\n}}")

    def format_import(self, node: tree_sitter.Node) -> str:
        text = self.format_cfgs(node) + self.field_text(node, "module")
        names_node = node.child_by_field_name("names")
        if names_node is not None:
            names = [node_text(n) for n in names_node.children_by_field_name("name")]
            text += f" {braces(names, has_trailing(names_node))}"
        return commented(self.node_comments(node), text)

    def format_binding(self, node: tree_sitter.Node) -> str:
        """A binding at the top of a file or in a block: `name = value;`,
        `impl name = value;`, or an expression run for its effect."""
        value_node = self.required(node, "value")
        match node.type:
            case "discard":
                text = f"{self.format_expr(value_node)};"
            case "binding":
                prefix = self.format_cfgs(node) + self.format_derives(node)
                head = f"{self.field_text(node, 'name')} ="
                text = f"{prefix}{self.after(head, value_node)};"
            case "impl_binding":
                head = f"impl {self.field_text(node, 'name')} ="
                text = f"{self.format_cfgs(node)}{self.after(head, value_node)};"
            case "local_impl_binding":
                head = f"impl {self.field_text(node, 'name')} ="
                text = f"{self.after(head, value_node)};"
            case _:
                head = f"{self.field_text(node, 'name')} ="
                text = f"{self.after(head, value_node)};"
        return commented(self.node_comments(node), text)

    def after(self, head: str, node: tree_sitter.Node) -> str:
        """`head` and then the expression `node`: on the same line when the
        expression fits on it or ends as it began, and on the next line,
        indented, otherwise."""
        text = self.format_expr(node)
        if "\n" not in text or self.hugs(node):
            return f"{head} {text}"
        return f"{head}\n{indent(text)}"

    def hugs(self, node: tree_sitter.Node) -> bool:
        """Whether the expression, laid out over several lines, starts on
        the line of what comes before it: one that opens a bracket there
        and closes it at the start of its last line."""
        return node.type in HUGGING and not self.node_comments(node)

    def format_cfgs(self, node: tree_sitter.Node) -> str:
        cfg_list = node.child_by_field_name("cfg")
        if cfg_list is None:
            return ""
        lines: list[str] = []
        for attr in cfg_list.named_children:
            if attr.type != "cfg_attribute":
                continue
            preds = [
                f"{self.field_text(p, 'key')} = {self.field_text(p, 'value')}"
                for p in attr.children_by_field_name("predicate")
            ]
            lines.append(f"cfg{listed('(', preds, ')', has_trailing(attr))}")
        separator = " " if node.type == "import_group" else "\n"
        return "".join(f"{line}{separator}" for line in lines)

    def format_derives(self, node: tree_sitter.Node) -> str:
        attrs = node.children_by_field_name("derive")
        classes = [
            node_text(c) for a in attrs for c in a.children_by_field_name("class")
        ]
        if not classes:
            return ""
        trailing = any(has_trailing(a) for a in attrs)
        return f"derive{listed('(', classes, ')', trailing)}\n"

    #
    # Expressions
    #

    def format_expr(self, node: tree_sitter.Node) -> str:
        match node.type:
            case "bool_expr":
                text = self.field_text(node, "value")
            case "int_expr":
                text = str(int(self.field_text(node, "value")))
            case "float_expr":
                raw = self.field_text(node, "value")
                val = float(raw)
                text = repr(val) if math.isfinite(val) else raw
            case "string_expr":
                raw = self.field_text(node, "value")
                text = string_literal(decode_string(raw, node_loc(self.file, node)))
            case "name_expr":
                text = self.field_text(node, "name")
            case "block_expr":
                text = self.format_block(node)
            case "lambda_expr":
                result = node.child_by_field_name("result")
                head = f"{binder('λ', node)} {self.format_packs(node)}" + (
                    f" {self.format_expr(result)}" if result is not None else ""
                )
                text = self.after(f"{head} =>", self.required(node, "body"))
            case "pi_expr":
                result = self.format_expr(self.required(node, "result"))
                text = f"{binder('Π', node)} {self.format_packs(node)} {result}"
            case "if_expr":
                text = self.format_if(node)
            case "extern_expr" | "intrinsic_expr":
                link = decode_string(
                    self.field_text(node, "link_name"), node_loc(self.file, node)
                )
                word = node.type.removesuffix("_expr")
                type_ = self.format_expr(self.required(node, "type"))
                text = f"{word} {type_} from {string_literal(link)}"
            case "extern_struct_expr":
                text = "extern struct"
            case "struct_expr":
                fields = [
                    self.format_field_decl(f)
                    for f in node.children_by_field_name("field")
                ]
                text = f"struct {braces(fields, has_trailing(node))}"
            case "enum_expr":
                cases = [
                    self.format_case_decl(c)
                    for c in node.children_by_field_name("case")
                ]
                text = f"enum {braces(cases, has_trailing(node))}"
            case "match_expr":
                arms = "".join(
                    f"{self.format_match_arm(a)},\n"
                    for a in node.children_by_field_name("arm")
                )
                subject = self.format_expr(self.required(node, "subject"))
                text = f"match ({subject}) {{\n{indent(arms)}}}"
            case "array_expr":
                items = [
                    self.format_expr(e) for e in node.children_by_field_name("element")
                ]
                text = listed("[", items, "]", has_trailing(node))
            case "construction_expr":
                fields = [
                    self.format_field_init(f)
                    for f in node.children_by_field_name("field")
                ]
                type_ = self.format_expr(self.required(node, "type"))
                text = f"{type_} {braces(fields, has_trailing(node))}"
            case "fmt_expr":
                fmt_node = self.required(node, "format")
                pieces = decode_format(
                    node_text(fmt_node), node_loc(self.file, fmt_node)
                )
                items = [
                    format_literal(pieces),
                    *(
                        self.format_expr(a)
                        for a in node.children_by_field_name("argument")
                    ),
                ]
                text = "fmt" + listed("(", items, ")", has_trailing(node))
            case "include_str_expr" | "include_bytes_expr":
                path_str = decode_string(
                    self.field_text(node, "path"), node_loc(self.file, node)
                )
                text = node.type.removesuffix("_expr") + listed(
                    "(", [string_literal(path_str)], ")", has_trailing(node)
                )
            case "index_expr":
                recv = self.format_expr(self.required(node, "receiver"))
                idx = self.format_expr(self.required(node, "index"))
                text = f"{recv}[{idx}]"
            case "call_expr":
                function = self.format_expr(self.required(node, "function"))
                text = function + self.format_args(self.required(node, "arguments"))
            case "colon_call_expr":
                recv = self.format_expr(self.required(node, "receiver"))
                args = self.format_args(self.required(node, "arguments"))
                text = f"{recv}:{self.field_text(node, 'function')}{args}"
            case "field_expr":
                recv = self.format_expr(self.required(node, "receiver"))
                text = f"{recv}.{self.field_text(node, 'member')}"
            case "await_expr":
                text = f"await {self.format_expr(self.required(node, 'call'))}"
            case "unary_expr":
                op = self.field_text(node, "operator")
                text = f"{op}{self.format_expr(self.required(node, 'operand'))}"
            case _:
                left = self.format_expr(self.required(node, "left"))
                op = self.field_text(node, "operator")
                right = self.format_expr(self.required(node, "right"))
                text = f"{left} {op} {right}"
        return commented(self.node_comments(node), text)

    def format_block(self, node: tree_sitter.Node) -> str:
        statements = node.children_by_field_name("statement")
        result = node.child_by_field_name("result")
        if not statements:
            if result is None:
                return "()"
            inner = self.format_expr(result)
            return f"(\n{indent(inner)}\n)" if "\n" in inner else f"({inner})"
        lines = [self.format_binding(s) for s in statements]
        if result is not None:
            lines.append(self.format_expr(result))
        return f"(\n{indent('\n'.join(lines))}\n)"

    def format_packs(self, node: tree_sitter.Node) -> str:
        packs: list[str] = []
        for name, opening, closing in (("square", "[", "]"), ("round", "(", ")")):
            pack = node.child_by_field_name(name)
            if pack is not None:
                params = [
                    self.format_param(p) for p in pack.children_by_field_name("param")
                ]
                packs.append(listed(opening, params, closing, has_trailing(pack)))
        return " ".join(packs)

    def format_param(self, node: tree_sitter.Node) -> str:
        text = "impl " if node.child_by_field_name("impl") is not None else ""
        text += self.field_text(node, "name")
        type_ = node.child_by_field_name("type")
        if type_ is not None:
            text += f": {self.format_expr(type_)}"
        return commented(self.node_comments(node), text)

    def format_field_decl(self, node: tree_sitter.Node) -> str:
        text = "impl " if node.child_by_field_name("impl") is not None else ""
        text += (
            f"{self.field_text(node, 'name')}: "
            f"{self.format_expr(self.required(node, 'type'))}"
        )
        return commented(self.node_comments(node), text)

    def format_case_decl(self, node: tree_sitter.Node) -> str:
        text = self.field_text(node, "name")
        fields = [
            self.format_field_decl(f) for f in node.children_by_field_name("field")
        ]
        if fields:
            text += f" {braces(fields, has_trailing(node))}"
        return commented(self.node_comments(node), text)

    def format_field_init(self, node: tree_sitter.Node) -> str:
        head = f"{self.field_text(node, 'name')} ="
        return commented(
            self.node_comments(node), self.after(head, self.required(node, "value"))
        )

    def format_if(self, node: tree_sitter.Node, *, multiline: bool = False) -> str:
        """An `if` on one line when all of it fits on one; otherwise each arm
        on lines of its own, with an `else if` starting the next test."""
        cond = self.format_expr(self.required(node, "condition"))
        cons_node = self.required(node, "consequence")
        alt_node = self.required(node, "alternative")
        cons = self.format_expr(cons_node)
        chained = alt_node.type == "if_expr" and not self.node_comments(alt_node)
        if not multiline and not chained and "\n" not in cond and "\n" not in cons:
            alt = self.format_expr(alt_node)
            if "\n" not in alt:
                return f"if ({cond}) {cons} else {alt}"
        head = f"if ({cond})"
        if "\n" in cons and self.hugs(cons_node):
            then_part = f"{head} {cons} else"
        else:
            then_part = f"{head}\n{indent(cons)}\nelse"
        if chained:
            return f"{then_part} {self.format_if(alt_node, multiline=True)}"
        alt = self.format_expr(alt_node)
        if "\n" in alt and self.hugs(alt_node):
            return f"{then_part} {alt}"
        return f"{then_part}\n{indent(alt)}"

    def format_match_arm(self, node: tree_sitter.Node) -> str:
        head = f"{self.format_pattern(self.required(node, 'pattern'))} =>"
        return commented(
            self.node_comments(node), self.after(head, self.required(node, "body"))
        )

    def format_args(self, node: tree_sitter.Node) -> str:
        items = [self.format_expr(a) for a in node.children_by_field_name("argument")]
        return listed("(", items, ")", has_trailing(node))

    #
    # Patterns
    #

    def format_pattern(self, node: tree_sitter.Node) -> str:
        match node.type:
            case "hole":
                return "_"
            case "bind_pattern":
                return self.field_text(node, "name")
            case "literal_pattern":
                val = node.child_by_field_name("value")
                if val is None:
                    return "()"
                sign = "-" if node.child_by_field_name("negative") is not None else ""
                raw = node_text(val)
                match val.type:
                    case "int_literal":
                        return f"{sign}{int(raw)}"
                    case "float_literal":
                        fval = float(raw)
                        return f"{sign}{repr(fval) if math.isfinite(fval) else raw}"
                    case "string_literal":
                        return string_literal(
                            decode_string(raw, node_loc(self.file, node))
                        )
                    case _:
                        return raw
            case _:
                type_ = self.format_expr(self.required(node, "type"))
                if not any(child.type == "{" for child in node.children):
                    return type_
                fields = [
                    self.format_field_pattern(f)
                    for f in node.children_by_field_name("field")
                ]
                return f"{type_} {braces(fields, has_trailing(node))}"

    def format_field_pattern(self, node: tree_sitter.Node) -> str:
        name = self.field_text(node, "name")
        pat = node.child_by_field_name("pattern")
        if pat is None:
            return name
        return f"{name} = {self.format_pattern(pat)}"

    def node_comments(self, node: tree_sitter.Node) -> tuple[str, ...]:
        return self.comments.get(node.id, ())

    def required(self, node: tree_sitter.Node, name: str) -> tree_sitter.Node:
        found = node.child_by_field_name(name)
        assert found is not None, f"missing field {name!r} on {node.type!r}"
        return found

    def field_text(self, node: tree_sitter.Node, name: str) -> str:
        return node_text(self.required(node, name))


# The expressions that open a bracket on their first line and close it at
# the start of their last, or, as a function does, begin with a line that is
# theirs alone.
HUGGING = frozenset(
    (
        "array_expr",
        "block_expr",
        "call_expr",
        "colon_call_expr",
        "construction_expr",
        "enum_expr",
        "fmt_expr",
        "include_bytes_expr",
        "include_str_expr",
        "lambda_expr",
        "match_expr",
        "struct_expr",
    )
)


#
# Comment placement
#


def place_comments(root: tree_sitter.Node) -> dict[int, tuple[str, ...]]:
    """Map each CST node id to the comment lines attached above it."""
    starts = line_starts(root)
    found = tuple(leaves(root))
    tokens = tuple(leaf for leaf in found if leaf.type != "comment")
    comment_nodes = tuple(leaf for leaf in found if leaf.type == "comment")
    token_rows = {token.start_point.row for token in tokens}
    placed: dict[int, tuple[str, ...]] = {}
    for start_row, end_row, start_byte, lines in comment_blocks(
        comment_nodes, token_rows
    ):
        if tokens and start_byte > tokens[-1].start_byte:
            key = AFTER
        else:
            owner = comment_owner(start_row, end_row, start_byte, tokens, starts)
            key = (owner or root).id
        placed[key] = placed.get(key, ()) + lines
    return placed


# Where the comments after a file's last token are kept: no node has this id.
AFTER = -1


def comment_blocks(
    comments: tuple[tree_sitter.Node, ...], token_rows: set[int]
) -> Iterator[tuple[int, int, int, tuple[str, ...]]]:
    """Group consecutive full-line `#` comments into blocks; trailing comments stand alone."""
    index = 0
    while index < len(comments):
        first = comments[index]
        start_row = first.start_point.row
        end_row = first.end_point.row
        lines = [comment_line_text(first)]
        index += 1
        if start_row not in token_rows:
            while index < len(comments):
                nxt = comments[index]
                if (
                    nxt.start_point.row != end_row + 1
                    or nxt.start_point.row in token_rows
                ):
                    break
                lines.append(comment_line_text(nxt))
                end_row = nxt.end_point.row
                index += 1
        yield start_row, end_row, first.start_byte, tuple(lines)


def comment_owner(
    start_row: int,
    end_row: int,
    start_byte: int,
    tokens: tuple[tree_sitter.Node, ...],
    starts: dict[int, tree_sitter.Node],
) -> tree_sitter.Node | None:
    """The line start a comment block belongs to, or None for the file."""
    first = bisect_left(tokens, start_row, key=lambda token: token.start_point.row)
    if first == len(tokens):
        return None
    if first == 0 and tokens[0].start_point.row > end_row + 1:
        return None
    if tokens[first].start_point.row == start_row:
        after_parens = skip_leading_block_parens(tokens, first, start_row, start_byte)
        if after_parens is not None:
            first = after_parens
            if first == len(tokens):
                return None
    return line_start_around(tokens[first], starts)


def skip_leading_block_parens(
    tokens: tuple[tree_sitter.Node, ...],
    first: int,
    row: int,
    comment_byte: int,
) -> int | None:
    """When a comment line has only opening `(` tokens before `#`, advance past them."""
    index = first
    saw_paren = False
    while (
        index < len(tokens)
        and tokens[index].start_point.row == row
        and tokens[index].start_byte < comment_byte
    ):
        token = tokens[index]
        parent = token.parent
        if (
            token.type != "("
            or parent is None
            or parent.type != "block_expr"
            or parent.named_child_count == 0
        ):
            return None
        saw_paren = True
        index += 1
    return index if saw_paren else None


def line_start_around(
    token: tree_sitter.Node, starts: dict[int, tree_sitter.Node]
) -> tree_sitter.Node | None:
    """The innermost line start containing `token`, including a leading `else`."""
    leads = [
        lead
        for lead, node in starts.items()
        if lead <= token.start_byte < node.end_byte
    ]
    return starts[max(leads)] if leads else None


def line_starts(root: tree_sitter.Node) -> dict[int, tree_sitter.Node]:
    """Nodes a formatter may start a line with, keyed by first-token byte offset."""
    starts: dict[int, tree_sitter.Node] = {}
    add_line_starts(root, starts)
    return starts


def add_line_starts(
    node: tree_sitter.Node, starts: dict[int, tree_sitter.Node]
) -> None:
    before: tree_sitter.Node | None = None
    for index, child in enumerate(node.children):
        if starts_a_line(node, child, node.field_name_for_child(index)):
            starts.setdefault(child.start_byte, child)
            if before is not None and before.type == "else":
                starts.setdefault(before.start_byte, child)
        before = before if child.is_extra else child
        add_line_starts(child, starts)


def starts_a_line(
    node: tree_sitter.Node, child: tree_sitter.Node, field_name: str | None
) -> bool:
    if child.is_extra:
        return False
    match (node.type, field_name):
        case ("file", "import"):
            return child.child_by_field_name("group") is not None
        case (
            ("file", "export" | "item")
            | ("import", "group")
            | ("block_expr", "statement" | "result")
            | (
                "binding"
                | "impl_binding"
                | "local_binding"
                | "local_impl_binding"
                | "field_init",
                "value",
            )
            | ("lambda_expr", "body")
            | ("match_expr", "arm")
            | ("match_arm", "body")
            | ("if_expr", "consequence" | "alternative")
            | ("struct_expr" | "case_decl", "field")
            | ("enum_expr", "case")
            | ("square_pack" | "round_pack", "param")
            | ("array_expr", "element")
            | ("construction_expr", "field")
            | ("fmt_expr" | "argument_list", "argument")
        ):
            return True
        case _:
            return False


def leaves(node: tree_sitter.Node) -> Iterator[tree_sitter.Node]:
    if not node.children:
        yield node
    for child in node.children:
        yield from leaves(child)


def comment_line_text(comment: tree_sitter.Node) -> str:
    return node_text(comment).removeprefix("#").removeprefix(" ")


#
# List and literal helpers
#


def binder(letter: str, node: tree_sitter.Node) -> str:
    """`λ` or `Π`, with the `!` of a function whose calls may have an effect."""
    return letter + ("!" if node.child_by_field_name("effect") is not None else "")


def has_trailing(node: tree_sitter.Node | None) -> bool:
    return node is not None and node.child_by_field_name("trailing_comma") is not None


def listed(
    opening: str, items: Sequence[str], closing: str, trailing_comma: bool
) -> str:
    """Format items between delimiters: one per line when the list was
    written with a trailing comma or an item takes several lines."""
    if items and (trailing_comma or any("\n" in item for item in items)):
        body = indent("".join(f"{item},\n" for item in items))
        return f"{opening}\n{body}{closing}"
    return opening + ", ".join(items) + closing


def braces(items: Sequence[str], trailing_comma: bool) -> str:
    """Format brace-delimited items, with inner spaces when non-empty on one line."""
    one_line = listed("{", items, "}", trailing_comma)
    if items and "\n" not in one_line:
        return f"{{ {', '.join(items)} }}"
    return one_line


def indent(text: str) -> str:
    return "\n".join(f"  {line}" if line else line for line in text.split("\n"))


def commented(comments: tuple[str, ...], text: str) -> str:
    if not comments:
        return text
    return "\n".join((*(comment_line(line) for line in comments), text))


def comment_line(line: str) -> str:
    return f"# {line}" if line else "#"


def string_literal(text: str) -> str:
    return '"' + "".join(escape_char(c) for c in text) + '"'


def escape_char(char: str) -> str:
    if char in ESCAPES:
        return ESCAPES[char]
    if ord(char) < 0x20:
        return f"\\u{{{ord(char):x}}}"
    return char


def format_literal(pieces: tuple[str, ...]) -> str:
    doubled = (piece.replace("{", "{{").replace("}", "}}") for piece in pieces)
    return string_literal("{}".join(doubled))


ESCAPES: dict[str, str] = {
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\0": "\\0",
    "\\": "\\\\",
    '"': '\\"',
}


#
# File discovery
#


def collect_volute_files(paths: Sequence[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for root in paths:
        candidates = walk_volute_files(root) if root.is_dir() else [root]
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(candidate)
    return found


def walk_volute_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS
        )
        base = Path(current)
        for name in sorted(files):
            if name.endswith(".volute"):
                found.append(base / name)
    return found


SKIP_DIRS = frozenset({"build", "dist", "node_modules", "__pycache__"})
