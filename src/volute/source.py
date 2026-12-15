"""Source locations shared by the AST and diagnostics."""

from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["Cursor", "File", "Loc", "Span", "read"]


#
# Public API
#


def read(path: Path) -> File:
    """The source file at `path`. An error in its encoding names the file."""
    try:
        return File(path, path.read_bytes().decode("utf-8"))
    except UnicodeDecodeError as error:
        raise UnicodeDecodeError(
            error.encoding,
            error.object,
            error.start,
            error.end,
            f"{path}: {error.reason}",
        ) from None


@dataclass(frozen=True)
class Loc:
    source: File
    span: Span

    def as_link(self) -> str:
        """Return path:line:column, using one-based display coordinates."""
        return f"{self.source.path}:{self.span.beg.line + 1}:{self.span.beg.column + 1}"

    def __repr__(self) -> str:
        return f"Loc({self.as_link()})"


#
# Location components
#


@dataclass(frozen=True)
class Span:
    """Half-open source interval [beg, end)."""

    beg: Cursor
    end: Cursor


@dataclass(frozen=True)
class Cursor:
    """Zero-based UTF-8 byte offset, line, and character column."""

    offset: int
    line: int
    column: int


@dataclass(frozen=True)
class File:
    path: Path
    text: str = field(repr=False)
