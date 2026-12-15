"""Bake the README's syntax-highlighted Volute example as an SVG screenshot.

`bazelisk run //doc:render_example` writes `doc/example.svg` from
`doc/example.volute`, using the tree-sitter grammar and Zed highlight queries;
`bazelisk test //doc:render_example_test` fails when the committed SVG differs.
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

import tree_sitter
import tree_sitter_volute

__all__ = ["render_svg"]


#
# Public API
#


def main(source_arg: str, highlights_arg: str, *flags: str) -> str | None:
    """Write `doc/example.svg`, or with `--check` verify it is up to date."""
    source_path = Path(source_arg)
    highlights_path = Path(highlights_arg)
    rendered = render_svg(
        source_path.read_text(encoding="utf-8"),
        highlights_path.read_text(encoding="utf-8"),
        title=source_path.name,
    )
    if flags == ("--check",):
        output = source_path.with_suffix(".svg")
        committed = output.read_text(encoding="utf-8") if output.is_file() else ""
        if committed.replace("\r\n", "\n") != rendered:
            return (
                "doc/example.svg is out of date:"
                " run `bazelisk run //doc:render_example`"
            )
        return None
    root = Path(os.environ["BUILD_WORKSPACE_DIRECTORY"])
    (root / "doc" / "example.svg").write_text(rendered, encoding="utf-8", newline="\n")
    return None


def render_svg(
    source: str,
    highlights: str,
    *,
    title: str = "example.volute",
) -> str:
    """Syntax-highlight Volute source with tree-sitter and render an SVG card."""
    lines = highlight_lines(source, highlights)
    return svg_card(lines, title)


#
# Tree-sitter highlighting
#


type Span = tuple[str, str | None]


def highlight_lines(source: str, highlights: str) -> list[list[Span]]:
    """Split `source` into lines of `(text, capture_name)` runs."""
    data = source.rstrip("\n").encode("utf-8")
    captures = byte_captures(data, highlights)
    lines: list[list[Span]] = []
    start = 0
    while start <= len(data):
        newline = data.find(b"\n", start)
        end = len(data) if newline == -1 else newline
        lines.append(line_spans(data, captures, start, end))
        if newline == -1:
            break
        start = newline + 1
    return lines


def byte_captures(data: bytes, highlights: str) -> list[str | None]:
    """The winning highlight capture name for each byte of `data`."""
    language = tree_sitter.Language(tree_sitter_volute.language())
    query = tree_sitter.Query(language, highlights)
    tree = tree_sitter.Parser(language).parse(data)
    hits: list[tuple[int, int, int, str]] = []
    for pattern_index, matched in tree_sitter.QueryCursor(query).matches(
        tree.root_node
    ):
        for name, nodes in matched.items():
            for node in nodes:
                hits.append((pattern_index, node.start_byte, node.end_byte, name))
    hits.sort(key=lambda hit: hit[0])
    captures: list[str | None] = [None] * len(data)
    for _, start, end, name in hits:
        for index in range(start, end):
            captures[index] = name
    return captures


def line_spans(
    data: bytes,
    captures: list[str | None],
    start: int,
    end: int,
) -> list[Span]:
    """Group contiguous bytes in `data[start:end]` that share one capture name."""
    if start == end:
        return []
    spans: list[Span] = []
    run_start = start
    run_name = captures[start]
    for index in range(start + 1, end):
        if captures[index] != run_name:
            spans.append((data[run_start:index].decode("utf-8"), run_name))
            run_start = index
            run_name = captures[index]
    spans.append((data[run_start:end].decode("utf-8"), run_name))
    return spans


#
# SVG card layout and theme (Catppuccin Mocha)
#


@dataclass(frozen=True)
class TokenStyle:
    color: str
    italic: bool = False


BACKGROUND = "#1e1e2e"
HEADER_BG = "#181825"
BORDER = "#313244"
TITLE_COLOR = "#6c7086"
GUTTER_COLOR = "#45475a"
TEXT_COLOR = "#cdd6f4"
DOT_COLORS = ("#f38ba8", "#f9e2af", "#a6e3a1")

STYLES: dict[str, TokenStyle] = {
    "keyword": TokenStyle("#cba6f7"),
    "type": TokenStyle("#f9e2af"),
    "type.builtin": TokenStyle("#94e2d5"),
    "module": TokenStyle("#f9e2af"),
    "function": TokenStyle("#89b4fa"),
    "function.method": TokenStyle("#89b4fa"),
    "variable.parameter": TokenStyle("#eba0ac"),
    "variable.special": TokenStyle("#f38ba8"),
    "property": TokenStyle("#b4befe"),
    "string": TokenStyle("#a6e3a1"),
    "number": TokenStyle("#fab387"),
    "boolean": TokenStyle("#fab387"),
    "comment": TokenStyle("#6c7086", italic=True),
    "operator": TokenStyle("#89dceb"),
    "punctuation.bracket": TokenStyle("#9399b2"),
    "punctuation.delimiter": TokenStyle("#9399b2"),
}

MONO_FONT = (
    "'Input Mono', 'JetBrains Mono', 'Fira Code', 'SFMono-Regular', 'SF Mono',"
    " Menlo, Consolas, 'Liberation Mono', ui-monospace, monospace"
)
SANS_FONT = "ui-sans-serif, system-ui, -apple-system, 'Segoe UI', sans-serif"

FONT_SIZE = 13.5
LINE_HEIGHT = 20
CHAR_WIDTH = 8.6
HEADER_HEIGHT = 38
PADDING_Y = 20
PADDING_LEFT = 18
PADDING_RIGHT = 32
GUTTER_GAP = 16
RADIUS = 12


def svg_card(lines: list[list[Span]], title: str) -> str:
    """Assemble the complete standalone SVG document."""
    max_columns = max((sum(len(text) for text, _ in line) for line in lines), default=0)
    gutter_digits = len(str(max(len(lines), 1)))
    gutter_x = PADDING_LEFT + int(gutter_digits * CHAR_WIDTH)
    code_x = gutter_x + GUTTER_GAP
    width = code_x + int(max_columns * CHAR_WIDTH) + PADDING_RIGHT
    height = HEADER_HEIGHT + PADDING_Y * 2 + len(lines) * LINE_HEIGHT

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"'
        f' viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">',
        "  <defs>",
        '    <clipPath id="card">',
        f'      <rect width="{width}" height="{height}" rx="{RADIUS}"/>',
        "    </clipPath>",
        "  </defs>",
        '  <g clip-path="url(#card)">',
        f'    <rect width="{width}" height="{height}" fill="{BACKGROUND}"/>',
        f'    <rect width="{width}" height="{HEADER_HEIGHT}" fill="{HEADER_BG}"/>',
        f'    <line x1="0" y1="{HEADER_HEIGHT}" x2="{width}" y2="{HEADER_HEIGHT}"'
        f' stroke="{BORDER}" stroke-width="1"/>',
        *header_elements(width, title),
        *code_elements(lines, gutter_x, code_x),
        "  </g>",
        f'  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}"'
        f' rx="{RADIUS}" fill="none" stroke="{BORDER}" stroke-width="1"/>',
        "</svg>",
        "",
    ]
    return "\n".join(parts)


def header_elements(width: int, title: str) -> list[str]:
    """Window controls and centered filename in the title bar."""
    center_y = HEADER_HEIGHT / 2
    dots = [
        f'    <circle cx="{20 + index * 18}" cy="{center_y:g}" r="5.5" fill="{color}"/>'
        for index, color in enumerate(DOT_COLORS)
    ]
    label = (
        f'    <text x="{width / 2:g}" y="{center_y + 4:g}" text-anchor="middle"'
        f' fill="{TITLE_COLOR}" font-family="{SANS_FONT}" font-size="12"'
        f' font-weight="500">{escape(title)}</text>'
    )
    return [*dots, label]


def code_elements(
    lines: list[list[Span]],
    gutter_x: int,
    code_x: int,
) -> list[str]:
    """Line numbers and syntax-highlighted lines of code."""
    elements = [
        f'    <g font-family="{MONO_FONT}" font-size="{FONT_SIZE:g}">',
    ]
    first_baseline = HEADER_HEIGHT + PADDING_Y + 14
    for index, spans in enumerate(lines):
        baseline = first_baseline + index * LINE_HEIGHT
        elements.append(
            f'      <text x="{gutter_x}" y="{baseline}" text-anchor="end"'
            f' fill="{GUTTER_COLOR}">{index + 1}</text>'
        )
        if spans:
            body = "".join(render_span(text, name) for text, name in spans)
            elements.append(
                f'      <text x="{code_x}" y="{baseline}" xml:space="preserve"'
                f' fill="{TEXT_COLOR}">{body}</text>'
            )
    elements.append("    </g>")
    return elements


def render_span(text: str, capture_name: str | None) -> str:
    """One styled `<tspan>` inside a line of code."""
    style = STYLES.get(capture_name) if capture_name is not None else None
    escaped = escape(text)
    if style is None:
        return f"<tspan>{escaped}</tspan>"
    italic = ' font-style="italic"' if style.italic else ""
    return f'<tspan fill="{style.color}"{italic}>{escaped}</tspan>'


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
