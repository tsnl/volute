"""Format Volute source files directly from Tree-sitter concrete syntax trees.

There is no line width. A comma-separated list written with a trailing comma,
or holding an item that takes several lines, is laid out one item per line
with trailing commas; any other list stays on one line. A block and a `match`
always take several lines. Comments sit on their own lines directly above the
node they belong to.
"""

import math
import os
import unicodedata
from bisect import bisect_left
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import tree_sitter

from . import source
from .excepts import InternalError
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
    data = file.text.encode("utf-8")
    root = engine.parse(data).root_node
    check_syntax(root, file, data)
    before, trailing = place_comments(root)
    return Formatter(file, data, before, trailing).format_file(root)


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
        try:
            original = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as error:
            raise UnicodeDecodeError(
                error.encoding,
                error.object,
                error.start,
                error.end,
                f"{path}: {error.reason}",
            ) from None
        formatted = format_source(source.File(path, original), engine)
        if formatted != original:
            changed.append(path)
            if not check:
                path.write_text(formatted, encoding="utf-8", newline="\n")
    return changed


#
# CST formatter
#


@dataclass(frozen=True)
class Formatter:
    file: source.File
    data: bytes
    comments: Mapping[int, tuple[str, ...]]
    block_trailing: Mapping[int, tuple[str, ...]]

    def format_file(self, root: tree_sitter.Node) -> str:
        export_node = root.child_by_field_name("export")
        import_node = root.child_by_field_name("import")
        sections = (
            "\n".join(comment_line(line) for line in self._node_comments(root)),
            self._format_export(export_node) if export_node is not None else "",
            self._format_imports(import_node) if import_node is not None else "",
            *(self._format_binding(b) for b in root.children_by_field_name("item")),
            "\n".join(comment_line(line) for line in self.comments.get(AFTER, ())),
        )
        text = "\n\n".join(section for section in sections if section)
        return f"{text}\n" if text else ""

    def _format_export(self, node: tree_sitter.Node) -> str:
        names = [node_text(n) for n in node.children_by_field_name("name")]
        return commented(
            self._node_comments(node), f"export {braces(names, has_trailing(node))}"
        )

    def _format_imports(self, node: tree_sitter.Node) -> str:
        groups = node.children_by_field_name("group")
        if not groups:
            return commented(self._node_comments(node), "import {}")
        body = "\n".join(self._format_import(g) for g in groups)
        return commented(self._node_comments(node), f"import {{\n{indent(body)}\n}}")

    def _format_import(self, node: tree_sitter.Node) -> str:
        text = self._format_cfgs(node) + self._field_text(node, "module")
        names_node = node.child_by_field_name("names")
        if names_node is not None:
            names = [node_text(n) for n in names_node.children_by_field_name("name")]
            text += f" {braces(names, has_trailing(names_node))}"
        return commented(self._node_comments(node), text)

    def _format_binding(self, node: tree_sitter.Node) -> str:
        """A binding at the top of a file or in a block: `name = value;`,
        `impl name = value;`, or an expression run for its effect."""
        match node.type:
            case "discard":
                text = f"{self._format_expr(self._required(node, 'value'))};"
            case "binding":
                prefix = self._format_cfgs(node) + self._format_derives(node)
                head = self._field_text(node, "name")
                text = f"{prefix}{self._definition(node, head)};"
            case "impl_binding":
                head = f"impl {self._field_text(node, 'name')}"
                text = f"{self._format_cfgs(node)}{self._definition(node, head)};"
            case "local_impl_binding":
                head = f"impl {self._field_text(node, 'name')}"
                text = f"{self._definition(node, head)};"
            case "local_binding":
                text = f"{self._definition(node, self._field_text(node, 'name'))};"
            case _:
                raise InternalError(
                    f"unexpected binding node {node.type!r}",
                    node_loc(self.file, node, self.data),
                )
        return commented(self._node_comments(node), text)

    def _definition(self, node: tree_sitter.Node, head: str) -> str:
        """`head = value`, or `head (params) Result = body` for a function."""
        value = self._required(node, "value")
        if value.type != "function_definition":
            return self._after(f"{head} =", value)
        signature = self._format_signature(value)
        return self._after(f"{head} {signature} =", self._required(value, "body"))

    def _after(self, head: str, node: tree_sitter.Node) -> str:
        """`head` and then the expression `node`: on the same line when the
        expression fits on it or ends as it began, and on the next line,
        indented, otherwise."""
        text = self._format_expr(node)
        if "\n" not in text or self._hugs(node):
            return f"{head} {text}"
        return f"{head}\n{indent(text)}"

    def _hugs(self, node: tree_sitter.Node) -> bool:
        """Whether the expression, laid out over several lines, starts on
        the line of what comes before it: one that opens a bracket there
        and closes it at the start of its last line."""
        return node.type in HUGGING and not self._node_comments(node)

    def _format_cfgs(self, node: tree_sitter.Node) -> str:
        cfg_list = node.child_by_field_name("cfg")
        if cfg_list is None:
            return ""
        lines: list[str] = []
        for attr in cfg_list.named_children:
            if attr.type != "cfg_attribute":
                continue
            preds = [
                f"{self._field_text(p, 'key')} = {self._field_text(p, 'value')}"
                for p in attr.children_by_field_name("predicate")
            ]
            lines.append(f"cfg{listed('(', preds, ')', has_trailing(attr))}")
        separator = " " if node.type == "import_group" else "\n"
        return "".join(f"{line}{separator}" for line in lines)

    def _format_derives(self, node: tree_sitter.Node) -> str:
        attrs = node.children_by_field_name("derive")
        if not attrs:
            return ""
        lines: list[str] = []
        for attr in attrs:
            classes = [node_text(c) for c in attr.children_by_field_name("class")]
            if classes:
                lines.append(f"derive{listed('(', classes, ')', has_trailing(attr))}\n")
        return "".join(lines)

    #
    # Expressions
    #

    def _format_expr(self, node: tree_sitter.Node) -> str:
        match node.type:
            case "bool_expr":
                text = self._field_text(node, "value")
            case "int_expr":
                text = normalize_int(self._field_text(node, "value"))
            case "float_expr":
                raw = self._field_text(node, "value")
                val = float(raw)
                text = repr(val) if math.isfinite(val) else raw
            case "string_expr":
                raw = self._field_text(node, "value")
                text = string_literal(
                    decode_string(raw, node_loc(self.file, node, self.data))
                )
            case "name_expr":
                text = self._field_text(node, "name")
            case "block_expr":
                text = self._format_block(node)
            case "lambda_expr":
                head = f"lambda {self._format_signature(node)} =>"
                text = self._after(head, self._required(node, "body"))
            case "pi_expr":
                result = self._format_expr(self._required(node, "result"))
                text = f"Pi {self._format_packs(node)} {result}"
            case "if_expr":
                text = self._format_if(node)
            case "extern_expr" | "intrinsic_expr":
                link = decode_string(
                    self._field_text(node, "link_name"),
                    node_loc(self.file, node, self.data),
                )
                word = node.type.removesuffix("_expr")
                type_ = self._format_expr(self._required(node, "type"))
                text = f"{word} {type_} from {string_literal(link)}"
            case "extern_struct_expr":
                text = "extern struct"
            case "struct_expr":
                fields = [
                    self._format_field_decl(f)
                    for f in node.children_by_field_name("field")
                ]
                text = f"struct {braces(fields, has_trailing(node))}"
            case "enum_expr":
                cases = [
                    self._format_case_decl(c)
                    for c in node.children_by_field_name("case")
                ]
                text = f"enum {braces(cases, has_trailing(node))}"
            case "match_expr":
                arm_nodes = node.children_by_field_name("arm")
                subject = self._format_expr(self._required(node, "subject"))
                if not arm_nodes:
                    text = f"match ({subject}) {{}}"
                else:
                    arms = "".join(f"{self._format_match_arm(a)},\n" for a in arm_nodes)
                    text = f"match ({subject}) {{\n{indent(arms)}}}"
            case "array_expr":
                items = [
                    self._format_expr(e) for e in node.children_by_field_name("element")
                ]
                text = listed("[", items, "]", has_trailing(node))
            case "construction_expr":
                fields = [
                    self._format_field_init(f)
                    for f in node.children_by_field_name("field")
                ]
                type_ = self._format_expr(self._required(node, "type"))
                text = f"{type_} {braces(fields, has_trailing(node))}"
            case "fmt_expr":
                fmt_node = self._required(node, "format")
                pieces = decode_format(
                    node_text(fmt_node), node_loc(self.file, fmt_node, self.data)
                )
                items = [
                    format_literal(pieces),
                    *(
                        self._format_expr(a)
                        for a in node.children_by_field_name("argument")
                    ),
                ]
                text = "fmt" + listed("(", items, ")", has_trailing(node))
            case "include_str_expr" | "include_bytes_expr":
                path_str = decode_string(
                    self._field_text(node, "path"),
                    node_loc(self.file, node, self.data),
                )
                text = node.type.removesuffix("_expr") + listed(
                    "(", [string_literal(path_str)], ")", has_trailing(node)
                )
            case "index_expr":
                recv = self._format_expr(self._required(node, "receiver"))
                idx = self._format_expr(self._required(node, "index"))
                text = f"{recv}[{idx}]"
            case "call_expr":
                function = self._format_expr(self._required(node, "function"))
                text = function + self._format_args(self._required(node, "arguments"))
            case "colon_call_expr":
                recv = self._format_expr(self._required(node, "receiver"))
                args = self._format_args(self._required(node, "arguments"))
                text = f"{recv}:{self._field_text(node, 'function')}{args}"
            case "field_expr":
                recv = self._format_expr(self._required(node, "receiver"))
                text = f"{recv}.{self._field_text(node, 'member')}"
            case "await_expr":
                text = f"await {self._format_expr(self._required(node, 'call'))}"
            case "unary_expr":
                op = self._field_text(node, "operator")
                text = f"{op}{self._format_expr(self._required(node, 'operand'))}"
            case "binary_expr":
                left = self._format_expr(self._required(node, "left"))
                op = self._field_text(node, "operator")
                right = self._format_expr(self._required(node, "right"))
                text = f"{left} {op} {right}"
            case _:
                raise InternalError(
                    f"unexpected expression node {node.type!r}",
                    node_loc(self.file, node, self.data),
                )
        return commented(self._node_comments(node), text)

    def _format_block(self, node: tree_sitter.Node) -> str:
        statements = node.children_by_field_name("statement")
        result = node.child_by_field_name("result")
        trailing = self.block_trailing.get(node.id, ())
        if not statements and not trailing:
            if result is None:
                return "()"
            inner = self._format_expr(result)
            return f"(\n{indent(inner)}\n)" if "\n" in inner else f"({inner})"
        lines = [self._format_binding(s) for s in statements]
        if result is not None:
            lines.append(self._format_expr(result))
        lines.extend(comment_line(line) for line in trailing)
        return f"(\n{indent('\n'.join(lines))}\n)"

    def _format_signature(self, node: tree_sitter.Node) -> str:
        result = node.child_by_field_name("result")
        packs = self._format_packs(node)
        return packs if result is None else f"{packs} {self._format_expr(result)}"

    def _format_packs(self, node: tree_sitter.Node) -> str:
        packs: list[str] = []
        for name, opening, closing in (
            ("square", "[", "]"),
            ("round", "(", ")"),
            ("curly", "{", "}"),
        ):
            pack = node.child_by_field_name(name)
            if pack is not None:
                fmt = (
                    self._format_curly_param if name == "curly" else self._format_param
                )
                params = [fmt(p) for p in pack.children_by_field_name("param")]
                packs.append(listed(opening, params, closing, has_trailing(pack)))
        return " ".join(packs)

    def _format_param(self, node: tree_sitter.Node) -> str:
        text = self._field_text(node, "name")
        type_ = node.child_by_field_name("type")
        if type_ is not None:
            text += f": {self._format_expr(type_)}"
        return commented(self._node_comments(node), text)

    def _format_curly_param(self, node: tree_sitter.Node) -> str:
        name = node.child_by_field_name("name")
        type_ = self._format_expr(self._required(node, "type"))
        text = f"{node_text(name)}: {type_}" if name is not None else type_
        return commented(self._node_comments(node), text)

    def _format_field_decl(self, node: tree_sitter.Node) -> str:
        text = "impl " if node.child_by_field_name("impl") is not None else ""
        text += (
            f"{self._field_text(node, 'name')}: "
            f"{self._format_expr(self._required(node, 'type'))}"
        )
        return commented(self._node_comments(node), text)

    def _format_case_decl(self, node: tree_sitter.Node) -> str:
        text = self._field_text(node, "name")
        fields = [
            self._format_field_decl(f) for f in node.children_by_field_name("field")
        ]
        if fields:
            text += f" {braces(fields, has_trailing(node))}"
        return commented(self._node_comments(node), text)

    def _format_field_init(self, node: tree_sitter.Node) -> str:
        text = self._definition(node, self._field_text(node, "name"))
        return commented(self._node_comments(node), text)

    def _format_if(self, node: tree_sitter.Node, *, multiline: bool = False) -> str:
        """An `if` on one line when all of it fits on one; otherwise each arm
        on lines of its own, with an `else if` starting the next test."""
        cond = self._format_expr(self._required(node, "condition"))
        cons_node = self._required(node, "consequence")
        alt_node = self._required(node, "alternative")
        cons = self._format_expr(cons_node)
        chained = alt_node.type == "if_expr" and not self._node_comments(alt_node)
        if not multiline and not chained and "\n" not in cond and "\n" not in cons:
            alt = self._format_expr(alt_node)
            if "\n" not in alt:
                return f"if ({cond}) {cons} else {alt}"
        head = f"if ({cond})"
        if "\n" in cons and self._hugs(cons_node):
            then_part = f"{head} {cons} else"
        else:
            then_part = f"{head}\n{indent(cons)}\nelse"
        if chained:
            return f"{then_part} {self._format_if(alt_node, multiline=True)}"
        alt = self._format_expr(alt_node)
        if "\n" in alt and self._hugs(alt_node):
            return f"{then_part} {alt}"
        return f"{then_part}\n{indent(alt)}"

    def _format_match_arm(self, node: tree_sitter.Node) -> str:
        head = f"{self._format_pattern(self._required(node, 'pattern'))} =>"
        return commented(
            self._node_comments(node), self._after(head, self._required(node, "body"))
        )

    def _format_args(self, node: tree_sitter.Node) -> str:
        items = [self._format_expr(a) for a in node.children_by_field_name("argument")]
        return listed("(", items, ")", has_trailing(node))

    #
    # Patterns
    #

    def _format_pattern(self, node: tree_sitter.Node) -> str:
        match node.type:
            case "hole":
                return "_"
            case "bind_pattern":
                return self._field_text(node, "name")
            case "literal_pattern":
                val = node.child_by_field_name("value")
                if val is None:
                    return "()"
                sign = "-" if node.child_by_field_name("negative") is not None else ""
                raw = node_text(val)
                match val.type:
                    case "int_literal":
                        return f"{sign}{normalize_int(raw)}"
                    case "float_literal":
                        fval = float(raw)
                        return f"{sign}{repr(fval) if math.isfinite(fval) else raw}"
                    case "string_literal":
                        return string_literal(
                            decode_string(raw, node_loc(self.file, node, self.data))
                        )
                    case _:
                        return raw
            case "path_pattern":
                type_ = self._format_expr(self._required(node, "type"))
                if not any(child.type == "{" for child in node.children):
                    return type_
                fields = [
                    self._format_field_pattern(f)
                    for f in node.children_by_field_name("field")
                ]
                return f"{type_} {braces(fields, has_trailing(node))}"
            case _:
                raise InternalError(
                    f"unexpected pattern node {node.type!r}",
                    node_loc(self.file, node, self.data),
                )

    def _format_field_pattern(self, node: tree_sitter.Node) -> str:
        name = self._field_text(node, "name")
        pat = node.child_by_field_name("pattern")
        if pat is None:
            return name
        return f"{name} = {self._format_pattern(pat)}"

    def _node_comments(self, node: tree_sitter.Node) -> tuple[str, ...]:
        return self.comments.get(node.id, ())

    def _required(self, node: tree_sitter.Node, name: str) -> tree_sitter.Node:
        found = node.child_by_field_name(name)
        assert found is not None, f"missing field {name!r} on {node.type!r}"
        return found

    def _field_text(self, node: tree_sitter.Node, name: str) -> str:
        return node_text(self._required(node, name))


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
        "field_expr",
        "fmt_expr",
        "include_bytes_expr",
        "include_str_expr",
        "index_expr",
        "lambda_expr",
        "match_expr",
        "pi_expr",
        "struct_expr",
    )
)


#
# Comment placement
#


def place_comments(
    root: tree_sitter.Node,
) -> tuple[dict[int, tuple[str, ...]], dict[int, tuple[str, ...]]]:
    """Map each CST node id to comments above it, and each block id to trailing comments."""
    starts = line_starts(root)
    found = tuple(leaves(root))
    tokens = tuple(leaf for leaf in found if leaf.type != "comment")
    comment_nodes = tuple(leaf for leaf in found if leaf.type == "comment")
    token_rows = {token.start_point.row for token in tokens}
    placed: dict[int, tuple[str, ...]] = {}
    block_trailing: dict[int, tuple[str, ...]] = {}
    for start_row, end_row, start_byte, lines in comment_blocks(
        comment_nodes, token_rows
    ):
        if tokens and start_byte > tokens[-1].start_byte:
            key = AFTER
            placed[key] = placed.get(key, ()) + lines
            continue
        trailing_block = closing_block_before(start_row, start_byte, tokens)
        if trailing_block is not None:
            bid = trailing_block.id
            block_trailing[bid] = block_trailing.get(bid, ()) + lines
            continue
        owner = comment_owner(start_row, end_row, start_byte, tokens, starts)
        key = (owner or root).id
        placed[key] = placed.get(key, ()) + lines
    return placed, block_trailing


# Where the comments after a file's last token are kept: no node has this id.
AFTER = -1


def closing_block_before(
    start_row: int,
    start_byte: int,
    tokens: tuple[tree_sitter.Node, ...],
) -> tree_sitter.Node | None:
    """When a full-line comment sits immediately before the `)` of a `block_expr`."""
    idx = bisect_left(tokens, start_byte, key=lambda token: token.start_byte)
    if idx >= len(tokens):
        return None
    if idx > 0 and tokens[idx - 1].start_point.row == start_row:
        return None
    nxt = tokens[idx]
    parent = nxt.parent
    if nxt.type == ")" and parent is not None and parent.type == "block_expr":
        return parent
    return None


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
        # A trailing comment on a code line belongs to the construct immediately
        # preceding `#`, or to the first item inside an opening `(` of a block.
        before_idx = (
            bisect_left(tokens, start_byte, key=lambda token: token.start_byte) - 1
        )
        if before_idx >= first:
            prev = tokens[before_idx]
            parent = prev.parent
            if (
                prev.type == "("
                and parent is not None
                and parent.type == "block_expr"
                and parent.named_child_count > 0
                and before_idx + 1 < len(tokens)
            ):
                return line_start_around(tokens[before_idx + 1], starts)
            # Step back past a trailing `,` on the same row so `x: i32, #`
            # attaches to `x: i32` instead of the enclosing pack, while `;`
            # stays inside the enclosing binding rather than its value.
            anchor = before_idx
            while anchor > first and tokens[anchor].type == ",":
                anchor -= 1
            return line_start_around(tokens[anchor], starts)
    return line_start_around(tokens[first], starts)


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
        case (
            "binding"
            | "impl_binding"
            | "local_binding"
            | "local_impl_binding"
            | "field_init",
            "value",
        ) if child.type == "function_definition":
            return False
        case (
            ("file", "export" | "import" | "item")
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
            | ("lambda_expr" | "function_definition", "body")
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
    return node_text(comment).removeprefix("#").removeprefix(" ").rstrip()


#
# List and literal helpers
#


def normalize_int(raw: str) -> str:
    return raw.lstrip("0") or "0"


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
    if not line:
        return "#"
    if line.startswith("#"):
        return f"#{line}"
    return f"# {line}"


def string_literal(text: str) -> str:
    return '"' + "".join(escape_char(c) for c in text) + '"'


def escape_char(char: str) -> str:
    if char in ESCAPES:
        return ESCAPES[char]
    code = ord(char)
    if (
        code < 0x20
        or 0x7F <= code <= 0x9F
        or unicodedata.category(char) in ("Cc", "Cf")
    ):
        return f"\\u{{{code:x}}}"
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
