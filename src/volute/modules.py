"""Module declaration, export table, and scope resolution (`ast.Program -> ModuleGraph`).

Runs in three explicit phases before typechecking:
1. Declare each module's own top-level bindings (`Module.own`, `Item`s).
2. Resolve and memoize every module's export table (`Module.exported`), rejecting
   dangling and cyclic re-exports.
3. Populate each module's visible scope (`Module.visible`: prelude, explicit
   imports, then own bindings) and its in-scope named `impl`s.
"""

from dataclasses import dataclass, field
from typing import Literal

from . import ast
from .core import TYPE_PRIMITIVES, Definition
from .excepts import UserError
from .source import Loc

__all__ = ["Item", "Module", "ModuleGraph", "is_stdlib_module", "resolve"]


#
# Public API
#


@dataclass(eq=False)
class Module:
    name: str
    file: ast.File
    # What a name means here: this module's bindings, then what it imports,
    # then the prelude. A module imported whole is here under its last name.
    visible: dict[str, Definition | Module] = field(default_factory=dict)
    own: dict[str, Definition] = field(default_factory=dict)
    exported: dict[str, Definition | Module] = field(default_factory=dict)
    named_instances: list[Definition] = field(default_factory=list)


@dataclass(eq=False)
class Item:
    """A top-level binding on its way to being checked. `observed` says that
    its type was read while it was running, which fixes that type."""

    definition: Definition
    module: Module
    syntax: ast.Binding | None
    state: Literal["new", "running", "done"] = "new"
    observed: bool = False


@dataclass
class ModuleGraph:
    """Resolved module scopes, top-level items, and global anonymous `impl`s."""

    modules: dict[str, Module]
    items: dict[Definition, Item]
    anonymous: list[Item]

    def exported(self, module: Module, name: str, loc: Loc) -> Definition | Module:
        found = module.exported.get(name)
        if found is None:
            raise UserError(
                loc, "missing-symbol", f"module {module.name} does not export {name}"
            )
        return found

    def prelude_definition(self, name: str) -> Definition:
        """A binding that the compiler knows by name. `text.join` is one of
        the prelude module `text`."""
        module = self.modules["prelude"]
        *path, last = name.split(".")
        for step in path:
            found = module.visible[step]
            assert isinstance(found, Module)
            module = found
        definition = module.visible[last]
        assert isinstance(definition, Definition)
        return definition


def resolve(program: ast.Program) -> ModuleGraph:
    """Resolve module bindings, export tables, and visible scopes."""
    modules = {name: Module(name, file) for name, file in program.modules.items()}
    items: dict[Definition, Item] = {}
    anonymous: list[Item] = []
    for module in modules.values():
        declare_bindings(module, items, anonymous)
    resolving: set[tuple[str, str]] = set()
    for module in modules.values():
        if module.file.export is not None:
            for name in module.file.export.names:
                resolve_export(modules, module, name, module.file.export.loc, resolving)
    graph = ModuleGraph(modules, items, anonymous)
    prelude_exports = modules["prelude"].exported
    for module in modules.values():
        populate_module_scope(graph, module, prelude_exports)
    return graph


def is_stdlib_module(name: str) -> bool:
    return name.split(".", 1)[0] in STDLIB_NAMESPACES


#
# Resolution phases
#


STDLIB_NAMESPACES = frozenset(("prelude", "std"))


def declare_bindings(
    module: Module,
    items: dict[Definition, Item],
    anonymous: list[Item],
) -> None:
    for index, binding in enumerate(module.file.bindings):
        definition = Definition(
            binding.name or f"impl#{index}", module.name, binding.loc
        )
        item = Item(definition, module, binding)
        items[definition] = item
        if binding.name is None:
            anonymous.append(item)
            continue
        if binding.name in module.own or binding.name in TYPE_PRIMITIVES:
            raise UserError(
                binding.loc, "duplicate-name", f"{binding.name} is already bound"
            )
        module.own[binding.name] = definition


def resolve_export(
    modules: dict[str, Module],
    module: Module,
    name: str,
    loc: Loc,
    resolving: set[tuple[str, str]],
) -> Definition | Module:
    if name in module.exported:
        return module.exported[name]
    export = module.file.export
    key = (module.name, name)
    if export is None or name not in export.names:
        raise UserError(
            loc, "missing-symbol", f"module {module.name} does not export {name}"
        )
    if key in resolving:
        raise UserError(
            loc,
            "missing-symbol",
            f"cyclic re-export of {name} through module {module.name}",
        )
    resolving.add(key)
    try:
        resolved = find_exported_symbol(modules, module, name, export.loc, resolving)
    finally:
        resolving.discard(key)
    module.exported[name] = resolved
    return resolved


def find_exported_symbol(
    modules: dict[str, Module],
    module: Module,
    name: str,
    export_loc: Loc,
    resolving: set[tuple[str, str]],
) -> Definition | Module:
    if name in module.own:
        return module.own[name]
    for import_group in module.file.imports:
        target = modules[import_group.module]
        if import_group.filter_names is None:
            if last_name(import_group.module) == name:
                return target
        elif name in import_group.filter_names:
            return resolve_export(modules, target, name, import_group.loc, resolving)
    raise UserError(export_loc, "missing-symbol", f"module {module.name} has no {name}")


def populate_module_scope(
    graph: ModuleGraph,
    module: Module,
    prelude_exports: dict[str, Definition | Module],
) -> None:
    if not is_stdlib_module(module.name):
        module.visible.update(prelude_exports)
    imports: dict[str, Definition | Module] = {}
    for import_group in module.file.imports:
        target = graph.modules[import_group.module]
        if import_group.filter_names is None:
            # `import { a.b }` binds the module itself under `b`.
            declare_import(
                module,
                import_group,
                last_name(import_group.module),
                target,
                imports,
            )
        else:
            # `import { a.b { x, y } }` binds each named export directly.
            for name in import_group.filter_names:
                found = graph.exported(target, name, import_group.loc)
                declare_import(module, import_group, name, found, imports)
    module.visible.update(imports)
    module.visible.update(module.own)
    module.named_instances = [
        definition
        for definition in module.visible.values()
        if isinstance(definition, Definition)
        and (syntax := graph.items[definition].syntax) is not None
        and syntax.is_impl
    ]


def declare_import(
    module: Module,
    import_group: ast.Import,
    name: str,
    found: Definition | Module,
    imports: dict[str, Definition | Module],
) -> None:
    if name in module.own:
        raise UserError(
            import_group.loc,
            "duplicate-name",
            f"{name} is bound here and imported",
        )
    if name in TYPE_PRIMITIVES:
        raise UserError(
            import_group.loc, "duplicate-name", f"{name} is a builtin type name"
        )
    if name in imports:
        raise UserError(
            import_group.loc,
            "duplicate-name",
            f"{name} is imported more than once",
        )
    imports[name] = found


def last_name(module: str) -> str:
    return module.rsplit(".", 1)[-1]
