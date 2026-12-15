"""Parse Volute source files and module graphs into syntax trees."""

import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

import tree_sitter
import tree_sitter_volute

from . import ast, source, vocab
from .excepts import InternalError, UserError

__all__ = [
    "Package",
    "Parser",
    "check_syntax",
    "decode_format",
    "decode_string",
    "make_ts_parser",
    "node_loc",
    "node_text",
]


#
# Public API
#


def make_ts_parser() -> tree_sitter.Parser:
    return tree_sitter.Parser(tree_sitter.Language(tree_sitter_volute.language()))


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
    _prelude_cache: dict[vocab.BuildConfig, dict[str, ast.File]] = field(
        default_factory=dict, init=False, repr=False
    )

    def parse(self, file: source.File) -> ast.File:
        """Parse one supplied source file into an `ast.File`."""
        data = file.text.encode("utf-8")
        root = self.tree_sitter_parser.parse(data).root_node
        check_syntax(root, file, data)
        return Builder(file, data).build_file(root)

    def parse_program(
        self,
        entry: Path,
        dependencies: tuple[str, ...],
        packages: Mapping[str, Package],
        config: vocab.BuildConfig,
    ) -> ast.Program:
        """Parse the entry module, which imports from `dependencies`, with its
        active transitive imports and the prelude."""
        loaded = load_graph(
            self,
            {**packages, **STDLIB, ENTRY: Package(entry.parent, dependencies)},
            ENTRY,
            entry,
            config,
            initial=self._prelude(config),
        )
        return ast.Program(ENTRY, loaded, config)

    def program_from_file(
        self, name: str, file: ast.File, config: vocab.BuildConfig
    ) -> ast.Program:
        """Wrap an already-parsed entry file with the prelude, applying cfg and includes."""
        if is_stdlib_module(name):
            raise reserved_namespace_error(file.loc, name)
        selected = select_file(file, config)
        return ast.Program(name, {**self._prelude(config), name: selected}, config)

    def read_file(self, path: Path, cause: ast.Import | None) -> ast.File:
        try:
            text = path.read_bytes().decode("utf-8")
        except FileNotFoundError:
            if cause is None:
                raise
            raise UserError(
                cause.loc, "missing-module", f"no module {cause.module} at {path}"
            ) from None
        except UnicodeDecodeError as error:
            raise UnicodeDecodeError(
                error.encoding,
                error.object,
                error.start,
                error.end,
                f"{path}: {error.reason}",
            ) from None
        return self.parse(source.File(path, text))

    def _prelude(self, config: vocab.BuildConfig) -> Mapping[str, ast.File]:
        cached = self._prelude_cache.get(config)
        if cached is None:
            cached = load_graph(
                self, STDLIB, "prelude", module_path("prelude", STDLIB), config
            )
            self._prelude_cache[config] = cached
        return cached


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
# Module graph loading, cfg filtering, and include_str resolution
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
    config: vocab.BuildConfig,
    initial: Mapping[str, ast.File] | None = None,
) -> dict[str, ast.File]:
    loaded: dict[str, ast.File] = dict(initial) if initial is not None else {}
    pending: deque[tuple[str, Path, ast.Import | None]] = deque(
        [(entry_name, entry_path, None)]
    )
    while pending:
        name, path, cause = pending.popleft()
        if name in loaded:
            continue
        selected = select_file(parser.read_file(path, cause), config)
        loaded[name] = selected
        for imp in selected.imports:
            target = imported_path(imp, package_of(name), packages)
            pending.append((imp.module, target, imp))
    return loaded


def imported_path(
    imp: ast.Import, importer: str, packages: Mapping[str, Package]
) -> Path:
    """The file of the module `imp` names, for the package that imports it."""
    package = package_of(imp.module)
    if package not in (importer, *STDLIB, *packages[importer].dependencies):
        whose = "this program" if importer == ENTRY else importer
        raise UserError(
            imp.loc,
            "undeclared-dependency",
            f"{imp.module} is in the package {package}, which {whose} does"
            " not name as a dependency",
        )
    return module_path(imp.module, packages)


def module_path(name: str, packages: Mapping[str, Package]) -> Path:
    root = packages[package_of(name)].root
    return root.joinpath(*name.split(".")).with_suffix(".volute")


def package_of(module: str) -> str:
    return module.split(".", 1)[0]


def select_file(file: ast.File, config: vocab.BuildConfig) -> ast.File:
    """Validate all `cfg(...)` predicates in `file`, drop inactive imports and
    bindings, and load `include_str(...)` files referenced by active bindings."""
    imports = tuple(imp for imp in file.imports if cfg_matches(imp.cfgs, config))
    bindings = tuple(
        replace(b, value=resolve_includes(b.value, file.loc.source))
        for b in file.bindings
        if cfg_matches(b.cfgs, config)
    )
    return replace(file, imports=imports, bindings=bindings)


def cfg_matches(cfgs: tuple[ast.CfgPredicate, ...], config: vocab.BuildConfig) -> bool:
    """Validate every predicate in `cfgs` and return whether all match `config`."""
    matched = True
    for pred in cfgs:
        match pred.key:
            case "os":
                if pred.value not in vocab.OSES:
                    valid = ", ".join(vocab.OSES)
                    raise UserError(
                        pred.loc,
                        "invalid-cfg",
                        f"unknown cfg os {pred.value!r}; expected one of: {valid}",
                    )
                if pred.value != config.os:
                    matched = False
            case "arch":
                if pred.value not in vocab.ARCHES:
                    valid = ", ".join(vocab.ARCHES)
                    raise UserError(
                        pred.loc,
                        "invalid-cfg",
                        f"unknown cfg arch {pred.value!r}; expected one of: {valid}",
                    )
                if pred.value != config.arch:
                    matched = False
            case _:
                raise UserError(
                    pred.loc,
                    "invalid-cfg",
                    f"unknown cfg key {pred.key!r}; expected 'os' or 'arch'",
                )
    return matched


def resolve_includes(expr: ast.ExprNode, file: source.File) -> ast.ExprNode:
    match expr:
        case ast.IncludeStrExpr(path=path, text=None):
            return replace(expr, text=load_included_str(file, path, expr.loc))
        case ast.IncludeBytesExpr(path=path, data=None):
            return replace(expr, data=load_included(file, path, expr.loc))
        case (
            ast.LiteralExpr()
            | ast.NameExpr()
            | ast.ExternStructExpr()
            | ast.IncludeStrExpr()
            | ast.IncludeBytesExpr()
        ):
            return expr
        case ast.LambdaExpr(
            square=square, round=round_, curly=curly, result=result, body=body
        ):
            return replace(
                expr,
                square=resolve_params(square, file),
                round=resolve_params(round_, file) if round_ is not None else None,
                curly=resolve_params(curly, file) if curly is not None else None,
                result=resolve_includes(result, file) if result is not None else None,
                body=resolve_includes(body, file),
            )
        case ast.PiExpr(square=square, round=round_, curly=curly, result=result):
            return replace(
                expr,
                square=resolve_params(square, file),
                round=resolve_params(round_, file) if round_ is not None else None,
                curly=resolve_params(curly, file),
                result=resolve_includes(result, file),
            )
        case ast.CallExpr(function=function, arguments=arguments):
            return replace(
                expr,
                function=resolve_includes(function, file),
                arguments=tuple(resolve_includes(a, file) for a in arguments),
            )
        case ast.FieldExpr(receiver=receiver):
            return replace(expr, receiver=resolve_includes(receiver, file))
        case ast.IndexExpr(receiver=receiver, index=index):
            return replace(
                expr,
                receiver=resolve_includes(receiver, file),
                index=resolve_includes(index, file),
            )
        case ast.ConstructionExpr(type=type_, fields=fields):
            return replace(
                expr,
                type=resolve_includes(type_, file),
                fields=tuple(
                    replace(f, value=resolve_includes(f.value, file)) for f in fields
                ),
            )
        case ast.StructExpr(fields=fields):
            return replace(
                expr,
                fields=tuple(
                    replace(f, type=resolve_includes(f.type, file)) for f in fields
                ),
            )
        case ast.EnumExpr(cases=cases):
            return replace(
                expr,
                cases=tuple(
                    replace(
                        c,
                        fields=tuple(
                            replace(f, type=resolve_includes(f.type, file))
                            for f in c.fields
                        ),
                    )
                    for c in cases
                ),
            )
        case ast.ExternExpr(type=type_):
            return replace(expr, type=resolve_includes(type_, file))
        case ast.IfExpr(condition=cond, consequence=cons, alternative=alt):
            return replace(
                expr,
                condition=resolve_includes(cond, file),
                consequence=resolve_includes(cons, file),
                alternative=resolve_includes(alt, file),
            )
        case ast.MatchExpr(subject=subject, arms=arms):
            return replace(
                expr,
                subject=resolve_includes(subject, file),
                arms=tuple(
                    replace(
                        arm,
                        pattern=resolve_pattern_includes(arm.pattern, file),
                        body=resolve_includes(arm.body, file),
                    )
                    for arm in arms
                ),
            )
        case ast.LetExpr(value=value, body=body):
            return replace(
                expr,
                value=resolve_includes(value, file),
                body=resolve_includes(body, file),
            )
        case ast.ArrayExpr(elements=elements):
            return replace(
                expr, elements=tuple(resolve_includes(e, file) for e in elements)
            )
        case ast.UnaryExpr(operand=operand):
            return replace(expr, operand=resolve_includes(operand, file))
        case ast.BinaryExpr(left=left, right=right):
            return replace(
                expr,
                left=resolve_includes(left, file),
                right=resolve_includes(right, file),
            )
        case ast.AwaitExpr(call=call):
            resolved = resolve_includes(call, file)
            assert isinstance(resolved, ast.CallExpr)
            return replace(expr, call=resolved)
        case ast.FmtExpr(arguments=arguments):
            return replace(
                expr, arguments=tuple(resolve_includes(a, file) for a in arguments)
            )


def resolve_params(
    params: tuple[ast.Param, ...], file: source.File
) -> tuple[ast.Param, ...]:
    return tuple(
        replace(p, type=resolve_includes(p.type, file) if p.type is not None else None)
        for p in params
    )


def resolve_pattern_includes(
    pattern: ast.PatternNode, file: source.File
) -> ast.PatternNode:
    match pattern:
        case ast.DataPattern(type=type_, fields=fields):
            return replace(
                pattern,
                type=resolve_includes(type_, file),
                fields=(
                    tuple(
                        replace(f, pattern=resolve_pattern_includes(f.pattern, file))
                        for f in fields
                    )
                    if fields is not None
                    else None
                ),
            )
        case _:
            return pattern


def load_included_str(file: source.File, path_str: str, loc: source.Loc) -> str:
    try:
        return load_included(file, path_str, loc).decode("utf-8")
    except UnicodeDecodeError as error:
        raise UserError(
            loc, "include-failed", f"{path_str} is not valid UTF-8: {error.reason}"
        ) from None


def load_included(file: source.File, path_str: str, loc: source.Loc) -> bytes:
    """The bytes of the file that `include_str` or `include_bytes` names."""
    rel = Path(path_str)
    if not path_str or rel.is_absolute() or rel.anchor:
        raise UserError(
            loc,
            "include-failed",
            f"an included path must be relative to the source file: {path_str!r}",
        )
    target = file.path.parent / rel
    try:
        return target.read_bytes()
    except OSError as error:
        raise UserError(
            loc, "include-failed", f"cannot read {target}: {error.strerror or error}"
        ) from None


def is_stdlib_module(name: str) -> bool:
    return package_of(name) in STDLIB


def reserved_namespace_error(loc: source.Loc, name: str) -> UserError:
    namespace = name.split(".", 1)[0]
    return UserError(
        loc,
        "duplicate-name",
        f"a module cannot be named {namespace}: that namespace is reserved"
        " for the standard library",
    )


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


#
# CST -> syntax tree
#


@dataclass(frozen=True)
class Builder:
    file: source.File
    data: bytes

    def loc(self, node: tree_sitter.Node) -> source.Loc:
        return node_loc(self.file, node, self.data)

    def build_file(self, root: tree_sitter.Node) -> ast.File:
        export_node = root.child_by_field_name("export")
        export = (
            ast.Export(loc=self.loc(export_node), names=self._names(export_node))
            if export_node is not None
            else None
        )
        import_node = root.child_by_field_name("import")
        imports = (
            tuple(
                ast.Import(
                    loc=self.loc(g),
                    module=self._field_text(g, "module"),
                    names=(
                        self._names(names)
                        if (names := g.child_by_field_name("names")) is not None
                        else None
                    ),
                    cfgs=self._cfgs(g.child_by_field_name("cfg")),
                )
                for g in import_node.children_by_field_name("group")
            )
            if import_node is not None
            else ()
        )
        bindings: list[ast.Binding] = []
        for node in root.children_by_field_name("item"):
            bindings.extend(self.build_bindings(node))
        return ast.File(
            loc=self.loc(root),
            export=export,
            imports=imports,
            bindings=tuple(bindings),
        )

    def build_bindings(self, node: tree_sitter.Node) -> list[ast.Binding]:
        """The binding `node` writes, then one instance for each class it derives."""
        loc = self.loc(node)
        cfgs = self._cfgs(node.child_by_field_name("cfg"))
        name_node = self._required(node, "name")
        value = self._definition(node, None)
        binding = ast.Binding(
            loc=loc,
            name=node_text(name_node) if name_node.type == "name" else None,
            value=value,
            is_impl=node.type == "impl_binding",
            cfgs=cfgs,
        )
        seen_classes: set[str] = set()
        derived: list[ast.Binding] = []
        for attribute in node.children_by_field_name("derive"):
            for class_node in attribute.children_by_field_name("class"):
                class_name = node_text(class_node)
                class_loc = self.loc(class_node)
                if class_name in seen_classes:
                    raise UserError(
                        class_loc,
                        "duplicate-name",
                        f"{class_name} is derived more than once on {binding.name}",
                    )
                seen_classes.add(class_name)
                derived.append(
                    ast.Binding(
                        loc=class_loc,
                        name=None,
                        value=derive_instance(class_loc, class_name, binding),
                        is_impl=True,
                        cfgs=cfgs,
                    )
                )
        return [binding, *derived]

    def _cfgs(self, node: tree_sitter.Node | None) -> tuple[ast.CfgPredicate, ...]:
        if node is None:
            return ()
        return tuple(
            ast.CfgPredicate(
                loc=self.loc(pred),
                key=self._field_text(pred, "key"),
                value=self._field_text(pred, "value"),
            )
            for attr in node.named_children
            if attr.type == "cfg_attribute"
            for pred in attr.children_by_field_name("predicate")
        )

    def build_expr(self, node: tree_sitter.Node) -> ast.ExprNode:
        loc = self.loc(node)
        match node.type:
            case "int_expr":
                return ast.LiteralExpr(
                    loc=loc,
                    value=parse_int_literal(self._field_text(node, "value"), loc),
                )
            case "float_expr":
                return ast.LiteralExpr(
                    loc=loc, value=float(self._field_text(node, "value"))
                )
            case "string_expr":
                return ast.LiteralExpr(
                    loc=loc,
                    value=decode_string(self._field_text(node, "value"), loc),
                )
            case "bool_expr":
                return ast.LiteralExpr(
                    loc=loc, value=self._field_text(node, "value") == "true"
                )
            case "name_expr":
                return ast.NameExpr(loc=loc, name=self._field_text(node, "name"))
            case "block_expr":
                return self._block(node)
            case "lambda_expr":
                return self._lambda(node, None)
            case "pi_expr":
                return ast.PiExpr(
                    loc=loc,
                    square=self._square_pack(node),
                    round=self._round_pack(node),
                    curly=self._curly_pack(node) or (),
                    result=self.build_expr(self._required(node, "result")),
                )
            case "if_expr":
                return ast.IfExpr(
                    loc=loc,
                    condition=self.build_expr(self._required(node, "condition")),
                    consequence=self.build_expr(self._required(node, "consequence")),
                    alternative=self.build_expr(self._required(node, "alternative")),
                )
            case "extern_expr" | "intrinsic_expr":
                return ast.ExternExpr(
                    loc=loc,
                    type=self.build_expr(self._required(node, "type")),
                    link_name=decode_string(self._field_text(node, "link_name"), loc),
                    is_intrinsic=node.type == "intrinsic_expr",
                )
            case "extern_struct_expr":
                return ast.ExternStructExpr(loc=loc)
            case "struct_expr":
                return ast.StructExpr(loc=loc, fields=self._field_decls(node))
            case "enum_expr":
                return ast.EnumExpr(
                    loc=loc,
                    cases=tuple(
                        ast.CaseDecl(
                            loc=self.loc(case),
                            name=self._field_text(case, "name"),
                            fields=self._field_decls(case),
                        )
                        for case in node.children_by_field_name("case")
                    ),
                )
            case "match_expr":
                return ast.MatchExpr(
                    loc=loc,
                    subject=self.build_expr(self._required(node, "subject")),
                    arms=tuple(
                        ast.MatchArm(
                            loc=self.loc(arm),
                            pattern=self.build_pattern(self._required(arm, "pattern")),
                            body=self.build_expr(self._required(arm, "body")),
                        )
                        for arm in node.children_by_field_name("arm")
                    ),
                )
            case "array_expr":
                return ast.ArrayExpr(
                    loc=loc,
                    elements=tuple(
                        self.build_expr(e)
                        for e in node.children_by_field_name("element")
                    ),
                )
            case "construction_expr":
                return ast.ConstructionExpr(
                    loc=loc,
                    type=self.build_expr(self._required(node, "type")),
                    fields=tuple(
                        ast.FieldInit(
                            loc=self.loc(f),
                            name=self._field_text(f, "name"),
                            value=self._definition(f, None),
                        )
                        for f in node.children_by_field_name("field")
                    ),
                )
            case "fmt_expr":
                fmt_node = self._required(node, "format")
                pieces = decode_format(node_text(fmt_node), self.loc(fmt_node))
                arguments = tuple(
                    self.build_expr(a) for a in node.children_by_field_name("argument")
                )
                if len(arguments) != len(pieces) - 1:
                    raise UserError(
                        loc,
                        "argument-count",
                        f"this format holds {len(pieces) - 1} values,"
                        f" but {len(arguments)} follow",
                    )
                return ast.FmtExpr(loc=loc, pieces=pieces, arguments=arguments)
            case "include_str_expr":
                path_str = decode_string(self._field_text(node, "path"), loc)
                return ast.IncludeStrExpr(loc=loc, path=path_str)
            case "include_bytes_expr":
                path_str = decode_string(self._field_text(node, "path"), loc)
                return ast.IncludeBytesExpr(loc=loc, path=path_str)
            case "index_expr":
                return ast.IndexExpr(
                    loc=loc,
                    receiver=self.build_expr(self._required(node, "receiver")),
                    index=self.build_expr(self._required(node, "index")),
                )
            case "field_expr":
                return ast.FieldExpr(
                    loc=loc,
                    receiver=self.build_expr(self._required(node, "receiver")),
                    member=self._field_text(node, "member"),
                )
            case "call_expr":
                return ast.CallExpr(
                    loc=loc,
                    function=self.build_expr(self._required(node, "function")),
                    arguments=self._arguments(node),
                )
            case "colon_call_expr":
                function = self._required(node, "function")
                return ast.CallExpr(
                    loc=loc,
                    function=ast.NameExpr(
                        loc=self.loc(function), name=node_text(function)
                    ),
                    arguments=(
                        self.build_expr(self._required(node, "receiver")),
                        *self._arguments(node),
                    ),
                )
            case "await_expr":
                call = self.build_expr(self._required(node, "call"))
                assert isinstance(call, ast.CallExpr)
                return ast.AwaitExpr(loc=loc, call=call)
            case "unary_expr":
                return self._unary(node, loc)
            case "binary_expr":
                operator = cast(
                    vocab.ExprBinaryOperator, self._field_text(node, "operator")
                )
                return ast.BinaryExpr(
                    loc=loc,
                    operator=operator,
                    left=self.build_expr(self._required(node, "left")),
                    right=self.build_expr(self._required(node, "right")),
                )
            case _:
                raise InternalError(f"unexpected expression node {node.type!r}", loc)

    def _definition(
        self, node: tree_sitter.Node, self_name: str | None
    ) -> ast.ExprNode:
        """The value that `node` binds: `= value`, or a function definition,
        which calls itself by `self_name`."""
        value = self._required(node, "value")
        if value.type == "function_definition":
            return self._lambda(value, self_name)
        return self.build_expr(value)

    def _lambda(self, node: tree_sitter.Node, self_name: str | None) -> ast.LambdaExpr:
        result = node.child_by_field_name("result")
        return ast.LambdaExpr(
            loc=self.loc(node),
            square=self._square_pack(node),
            round=self._round_pack(node),
            curly=self._curly_pack(node),
            result=self.build_expr(result) if result is not None else None,
            body=self.build_expr(self._required(node, "body")),
            self_name=self_name,
        )

    def _unary(self, node: tree_sitter.Node, loc: source.Loc) -> ast.ExprNode:
        operator = cast(vocab.UnaryOperator, self._field_text(node, "operator"))
        operand_node = self._required(node, "operand")
        if operator == "-" and operand_node.type == "int_expr":
            magnitude = parse_int_literal(self._field_text(operand_node, "value"), loc)
            # Keep `-0` as unary negation so unsigned types reject it.
            if magnitude > 0:
                return ast.LiteralExpr(loc=loc, value=-magnitude)
        if operator == "-" and operand_node.type == "float_expr":
            return ast.LiteralExpr(
                loc=loc, value=-float(self._field_text(operand_node, "value"))
            )
        return ast.UnaryExpr(
            loc=loc, operator=operator, operand=self.build_expr(operand_node)
        )

    def _block(self, node: tree_sitter.Node) -> ast.ExprNode:
        """`(a = e; f(a); g(a))` as nested lets. A block with no last
        expression is the unit value."""
        result = node.child_by_field_name("result")
        body: ast.ExprNode = (
            self.build_expr(result)
            if result is not None
            else ast.LiteralExpr(loc=self.loc(node), value=None)
        )
        for statement in reversed(node.children_by_field_name("statement")):
            name_node = statement.child_by_field_name("name")
            name = (
                node_text(name_node)
                if name_node is not None and name_node.type == "name"
                else None
            )
            body = ast.LetExpr(
                loc=self.loc(statement),
                name=name,
                value=self._definition(statement, name),
                body=body,
                is_impl=statement.type == "local_impl_binding",
            )
        return body

    def build_pattern(self, node: tree_sitter.Node) -> ast.PatternNode:
        loc = self.loc(node)
        match node.type:
            case "hole":
                return ast.WildcardPattern(loc=loc)
            case "bind_pattern":
                return ast.BindPattern(loc=loc, name=self._field_text(node, "name"))
            case "literal_pattern":
                return ast.LiteralPattern(loc=loc, value=self._literal_value(node, loc))
            case "path_pattern":
                has_braces = any(child.type == "{" for child in node.children)
                return ast.DataPattern(
                    loc=loc,
                    type=self.build_expr(self._required(node, "type")),
                    fields=self._field_patterns(node) if has_braces else None,
                )
            case _:
                raise InternalError(f"unexpected pattern node {node.type!r}", loc)

    def _literal_value(
        self, node: tree_sitter.Node, loc: source.Loc
    ) -> ast.LiteralValue:
        value = node.child_by_field_name("value")
        if value is None:
            return None
        sign = -1 if node.child_by_field_name("negative") is not None else 1
        text = node_text(value)
        match value.type:
            case "int_literal":
                return sign * parse_int_literal(text, loc)
            case "float_literal":
                return sign * float(text)
            case "string_literal":
                return decode_string(text, loc)
            case _:
                return text == "true"

    def _square_pack(self, node: tree_sitter.Node) -> tuple[ast.Param, ...]:
        pack = node.child_by_field_name("square")
        if pack is None:
            return ()
        return tuple(self._param(p) for p in pack.children_by_field_name("param"))

    def _round_pack(self, node: tree_sitter.Node) -> tuple[ast.Param, ...] | None:
        pack = node.child_by_field_name("round")
        if pack is None:
            return None
        return tuple(self._param(p) for p in pack.children_by_field_name("param"))

    def _curly_pack(self, node: tree_sitter.Node) -> tuple[ast.Param, ...] | None:
        pack = node.child_by_field_name("curly")
        if pack is None:
            return None
        return tuple(self._curly_param(p) for p in pack.children_by_field_name("param"))

    def _param(self, node: tree_sitter.Node) -> ast.Param:
        name_node = self._required(node, "name")
        type_node = node.child_by_field_name("type")
        return ast.Param(
            loc=self.loc(node),
            name=node_text(name_node) if name_node.type == "name" else None,
            type=self.build_expr(type_node) if type_node is not None else None,
        )

    def _curly_param(self, node: tree_sitter.Node) -> ast.Param:
        name_node = node.child_by_field_name("name")
        type_node = self._required(node, "type")
        return ast.Param(
            loc=self.loc(node),
            name=(
                node_text(name_node)
                if name_node is not None and name_node.type == "name"
                else None
            ),
            type=self.build_expr(type_node),
        )

    def _field_decls(self, node: tree_sitter.Node) -> tuple[ast.FieldDecl, ...]:
        return tuple(
            ast.FieldDecl(
                loc=self.loc(f),
                name=self._field_text(f, "name"),
                type=self.build_expr(self._required(f, "type")),
                is_impl=f.child_by_field_name("impl") is not None,
            )
            for f in node.children_by_field_name("field")
        )

    def _field_patterns(self, node: tree_sitter.Node) -> tuple[ast.FieldPattern, ...]:
        fields: list[ast.FieldPattern] = []
        for f in node.children_by_field_name("field"):
            name = self._field_text(f, "name")
            pattern_node = f.child_by_field_name("pattern")
            pattern = (
                self.build_pattern(pattern_node)
                if pattern_node is not None
                else ast.BindPattern(loc=self.loc(f), name=name)
            )
            fields.append(ast.FieldPattern(loc=self.loc(f), name=name, pattern=pattern))
        return tuple(fields)

    def _arguments(self, node: tree_sitter.Node) -> tuple[ast.ExprNode, ...]:
        arguments = self._required(node, "arguments")
        return tuple(
            self.build_expr(a) for a in arguments.children_by_field_name("argument")
        )

    def _names(self, node: tree_sitter.Node) -> tuple[str, ...]:
        return tuple(node_text(n) for n in node.children_by_field_name("name"))

    def _required(self, node: tree_sitter.Node, name: str) -> tree_sitter.Node:
        child = node.child_by_field_name(name)
        assert child is not None, f"{node.type} missing required field {name!r}"
        return child

    def _field_text(self, node: tree_sitter.Node, name: str) -> str:
        return node_text(self._required(node, name))


def parse_int_literal(text: str, loc: source.Loc) -> int:
    try:
        return int(text)
    except ValueError:
        raise UserError(
            loc, "literal-out-of-range", "integer literal is too large"
        ) from None


#
# Derived instances
#


def derive_instance(
    loc: source.Loc, class_name: str, binding: ast.Binding
) -> ast.ExprNode:
    """`class_name`'s instance for the struct or enum that `binding` names,
    written from its fields or cases. A type parameter of the binding needs
    an instance of its own."""
    if class_name != "Eq":
        raise UserError(loc, "not-derivable", f"{class_name} cannot be derived")
    assert binding.name is not None
    target: ast.ExprNode = ast.NameExpr(loc=loc, name=binding.name)
    params: list[ast.Param] = []
    implicits: list[ast.Param] = []
    data = binding.value
    while isinstance(data, ast.LambdaExpr):
        for p in data.square:
            params.append(ast.Param(loc=loc, name=p.name, type=p.type))
            if isinstance(p.type, ast.NameExpr) and p.type.name == "Type":
                implicits.append(
                    ast.Param(
                        loc=loc,
                        name=None,
                        type=class_of(loc, class_name, require_name(p)),
                    )
                )
        if data.round is not None:
            target = ast.CallExpr(
                loc=loc,
                function=target,
                arguments=tuple(
                    ast.NameExpr(loc=loc, name=require_name(p)) for p in data.round
                ),
            )
            for p in data.round:
                params.append(ast.Param(loc=loc, name=p.name, type=p.type))
                if isinstance(p.type, ast.NameExpr) and p.type.name == "Type":
                    implicits.append(
                        ast.Param(
                            loc=loc,
                            name=None,
                            type=class_of(loc, class_name, require_name(p)),
                        )
                    )
        if data.curly:
            implicits.extend(data.curly)
        data = data.body
    match data:
        case ast.StructExpr(fields=fields):
            body = derive_struct_eq(loc, fields)
            uses_params = bool(fields)
        case ast.EnumExpr(cases=cases):
            body = derive_enum_eq(loc, target, cases)
            uses_params = bool(cases)
        case _:
            raise UserError(
                loc,
                "not-derivable",
                f"{class_name} is derived for a struct or an enum,"
                f" which {binding.name} is not",
            )
    eq_params = (
        (ast.Param(loc=loc, name="$a"), ast.Param(loc=loc, name="$b"))
        if uses_params
        else (ast.Param(loc=loc, name=None), ast.Param(loc=loc, name=None))
    )
    instance = ast.ConstructionExpr(
        loc=loc,
        type=ast.CallExpr(
            loc=loc,
            function=ast.NameExpr(loc=loc, name=class_name),
            arguments=(target,),
        ),
        fields=(
            ast.FieldInit(
                loc=loc,
                name="eq",
                value=ast.LambdaExpr(
                    loc=loc,
                    round=eq_params,
                    body=body,
                ),
            ),
        ),
    )
    if not params and not implicits:
        return instance
    return ast.LambdaExpr(
        loc=loc,
        square=tuple(params),
        round=None,
        curly=tuple(implicits) if implicits else None,
        body=instance,
    )


def require_name(param: ast.Param) -> str:
    if param.name is None:
        raise UserError(
            param.loc, "not-derivable", "a derived type names every parameter"
        )
    return param.name


def class_of(loc: source.Loc, class_name: str, param_name: str) -> ast.ExprNode:
    return ast.CallExpr(
        loc=loc,
        function=ast.NameExpr(loc=loc, name=class_name),
        arguments=(ast.NameExpr(loc=loc, name=param_name),),
    )


def derive_struct_eq(loc: source.Loc, fields: Iterable[ast.FieldDecl]) -> ast.ExprNode:
    return all_equal(
        loc,
        [
            (
                ast.FieldExpr(
                    loc=loc, receiver=ast.NameExpr(loc=loc, name="$a"), member=f.name
                ),
                ast.FieldExpr(
                    loc=loc, receiver=ast.NameExpr(loc=loc, name="$b"), member=f.name
                ),
            )
            for f in fields
        ],
    )


def derive_enum_eq(
    loc: source.Loc, target: ast.ExprNode, cases: tuple[ast.CaseDecl, ...]
) -> ast.ExprNode:
    if not cases:
        return ast.LiteralExpr(loc=loc, value=True)

    def case_pattern(case: ast.CaseDecl, prefix: str) -> ast.DataPattern:
        return ast.DataPattern(
            loc=loc,
            type=ast.FieldExpr(loc=loc, receiver=target, member=case.name),
            fields=tuple(
                ast.FieldPattern(
                    loc=loc,
                    name=f.name,
                    pattern=ast.BindPattern(loc=loc, name=f"{prefix}{i}"),
                )
                for i, f in enumerate(case.fields)
            ),
        )

    arms: list[ast.MatchArm] = []
    for case in cases:
        same_case = ast.MatchArm(
            loc=loc,
            pattern=case_pattern(case, "$r"),
            body=all_equal(
                loc,
                [
                    (
                        ast.NameExpr(loc=loc, name=f"$l{i}"),
                        ast.NameExpr(loc=loc, name=f"$r{i}"),
                    )
                    for i in range(len(case.fields))
                ],
            ),
        )
        other_case = ast.MatchArm(
            loc=loc,
            pattern=ast.WildcardPattern(loc=loc),
            body=ast.LiteralExpr(loc=loc, value=False),
        )
        arms.append(
            ast.MatchArm(
                loc=loc,
                pattern=case_pattern(case, "$l"),
                body=ast.MatchExpr(
                    loc=loc,
                    subject=ast.NameExpr(loc=loc, name="$b"),
                    arms=(same_case, other_case) if len(cases) > 1 else (same_case,),
                ),
            )
        )
    return ast.MatchExpr(
        loc=loc, subject=ast.NameExpr(loc=loc, name="$a"), arms=tuple(arms)
    )


def all_equal(
    loc: source.Loc, pairs: list[tuple[ast.ExprNode, ast.ExprNode]]
) -> ast.ExprNode:
    if not pairs:
        return ast.LiteralExpr(loc=loc, value=True)
    tests: list[ast.ExprNode] = [
        ast.BinaryExpr(loc=loc, operator="==", left=left, right=right)
        for left, right in pairs
    ]
    expr = tests[-1]
    for test in reversed(tests[:-1]):
        expr = ast.BinaryExpr(loc=loc, operator="and", left=test, right=expr)
    return expr


#
# String escapes and formats
#


FORMAT = re.compile(r"(\{\{|\}\}|\{\})")
ESCAPE = re.compile(r"\\(u\{[0-9a-fA-F]{1,6}\}|.)")
ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "\\": "\\", '"': '"'}
