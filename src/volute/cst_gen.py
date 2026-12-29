"""Parse Volute source files and module graphs into concrete syntax trees."""

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

import tree_sitter

from . import source, vocab
from .cst import File, Program, check_syntax, make_ts_parser, node_loc, node_text
from .excepts import UserError

__all__ = ["Package", "Parser"]


#
# Public API
#


@dataclass(frozen=True)
class Package:
    """The modules of one name, `geo` and every `geo.*`, which are the files
    `geo.volute` and `geo/**.volute` under `root`. They import one another,
    the standard library, and the modules of `dependencies`. A program is the
    package of its entry, which nothing imports."""

    root: Path
    dependencies: tuple[str, ...]


@dataclass
class Parser:
    """Reuse one Tree-sitter parser across source files and module graphs."""

    tree_sitter_parser: tree_sitter.Parser = field(default_factory=make_ts_parser)

    def parse(self, file: source.File) -> File:
        """Parse one supplied source file into a syntax-checked `cst.File`."""
        data = file.text.encode("utf-8")
        root = self.tree_sitter_parser.parse(data).root_node
        check_syntax(root, file, data)
        return File(file, data, root)

    def parse_program(
        self,
        entry: Path,
        dependencies: tuple[str, ...],
        packages: Mapping[str, Package],
        config: vocab.BuildConfig,
    ) -> Program:
        """Parse the entry module, which imports from `dependencies`, with its
        transitive imports and the prelude."""
        loaded = load_graph(
            self,
            {**packages, **STDLIB, ENTRY: Package(entry.parent, dependencies)},
            ENTRY,
            entry,
            initial=self._prelude,
        )
        return Program(ENTRY, loaded, config)

    def program_from_file(
        self, name: str, file: File, config: vocab.BuildConfig
    ) -> Program:
        """Wrap an already-parsed entry CST with the prelude."""
        if is_stdlib_module(name):
            raise reserved_namespace_error(
                node_loc(file.source, file.root, file.data), name
            )
        return Program(name, {**self._prelude, name: file}, config)

    def read_file(self, path: Path, cause: tuple[str, source.Loc] | None) -> File:
        try:
            return self.parse(source.read(path))
        except FileNotFoundError:
            if cause is None:
                raise
            module_name, loc = cause
            raise UserError(
                loc, "missing-module", f"no module {module_name} at {path}"
            ) from None

    @cached_property
    def _prelude(self) -> Mapping[str, File]:
        return load_graph(self, STDLIB, "prelude", module_path("prelude", STDLIB))


#
# Module graph loading
#


ENTRY = "<entry>"
STDLIB_ROOT = Path(__file__).parent / "lib"
STDLIB: Mapping[str, Package] = {
    name: Package(STDLIB_ROOT, ()) for name in ("prelude", "std")
}


def load_graph(
    parser: Parser,
    packages: Mapping[str, Package],
    entry_name: str,
    entry_path: Path,
    initial: Mapping[str, File] | None = None,
) -> dict[str, File]:
    loaded: dict[str, File] = dict(initial) if initial is not None else {}
    pending: deque[tuple[str, Path, tuple[str, source.Loc] | None]] = deque(
        [(entry_name, entry_path, None)]
    )
    while pending:
        name, path, cause = pending.popleft()
        if name in loaded:
            continue
        parsed = parser.read_file(path, cause)
        loaded[name] = parsed
        for module_name, loc in imported_modules(parsed):
            target = imported_path(module_name, loc, package_of(name), packages)
            pending.append((module_name, target, (module_name, loc)))
    return loaded


def imported_path(
    module_name: str,
    loc: source.Loc,
    importer: str,
    packages: Mapping[str, Package],
) -> Path:
    """The file of the module `module_name` names, for the package that imports it."""
    package = package_of(module_name)
    if package not in (importer, *STDLIB, *packages[importer].dependencies):
        whose = "this program" if importer == ENTRY else importer
        raise UserError(
            loc,
            "undeclared-dependency",
            f"{module_name} is in the package {package}, which {whose} does"
            " not name as a dependency",
        )
    return module_path(module_name, packages)


def module_path(name: str, packages: Mapping[str, Package]) -> Path:
    root = packages[package_of(name)].root
    return root.joinpath(*name.split(".")).with_suffix(".volute")


def package_of(module: str) -> str:
    return module.split(".", 1)[0]


def imported_modules(file: File) -> list[tuple[str, source.Loc]]:
    """The `(module_name, loc)` pairs from `file`'s `import` block."""
    import_node = file.root.child_by_field_name("import")
    if import_node is None:
        return []
    return [
        (node_text(mod), node_loc(file.source, group, file.data))
        for group in import_node.children_by_field_name("group")
        if (mod := group.child_by_field_name("module")) is not None
    ]


def is_stdlib_module(name: str) -> bool:
    return package_of(name) in STDLIB


def reserved_namespace_error(loc: source.Loc, name: str) -> UserError:
    namespace = package_of(name)
    return UserError(
        loc,
        "duplicate-name",
        f"a module cannot be named {namespace}: that namespace is reserved"
        " for the standard library",
    )
