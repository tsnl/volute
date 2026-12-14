"""Parse Volute source files and module graphs into syntax trees."""

import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import tree_sitter
import tree_sitter_volute

from . import ast, source
from .excepts import InternalError, UserError

__all__ = [
    "Parser",
    "check_syntax",
    "decode_format",
    "decode_string",
    "make_ts_parser",
    "node_loc",
    "node_text",
    "prelude",
]


#
# Public API
#


def make_ts_parser() -> tree_sitter.Parser:
    return tree_sitter.Parser(tree_sitter.Language(tree_sitter_volute.language()))


@dataclass(frozen=True)
class Parser:
    """Reuse one Tree-sitter parser across source files and module graphs."""

    tree_sitter_parser: tree_sitter.Parser = field(default_factory=make_ts_parser)

    def parse(self, file: source.File) -> ast.File:
        """Parse one supplied source file into an `ast.File`."""
        data = file.text.encode("utf-8")
        root = self.tree_sitter_parser.parse(data).root_node
        check_syntax(root, file)
        return Builder(file).build_file(root)

    def parse_program(self, entry: Path, src_root: Path) -> ast.Program:
        """Parse the entry module, every module its imports reach, and the prelude."""
        entry_name = entry_module_name(entry, src_root)
        if is_stdlib_module(entry_name):
            loc = self.read_file(entry, None).loc
            raise reserved_namespace_error(loc, entry_name)
        loaded = load_graph(self, src_root, entry_name, entry, initial=prelude())
        return ast.Program(entry_name, loaded)

    def program_from_file(self, name: str, file: ast.File) -> ast.Program:
        """Wrap an already-parsed entry file with the prelude."""
        if is_stdlib_module(name):
            raise reserved_namespace_error(file.loc, name)
        return ast.Program(name, {**prelude(), name: file})

    def read_file(self, path: Path, cause: ast.Import | None) -> ast.File:
        try:
            text = path.read_bytes().decode("utf-8")
        except FileNotFoundError:
            if cause is None:
                raise
            raise UserError(
                cause.loc, "missing-module", f"no module {cause.module} at {path}"
            ) from None
        return self.parse(source.File(path, text))


@cache
def prelude() -> Mapping[str, ast.File]:
    return load_graph(
        Parser(),
        STDLIB_ROOT,
        "prelude",
        resolve_module_path("prelude", STDLIB_ROOT),
    )


def check_syntax(root: tree_sitter.Node, file: source.File) -> None:
    """Raise a located error for the innermost invalid or missing node."""
    if not root.has_error:
        return
    for child in root.children:
        check_syntax(child, file)
    if root.is_missing:
        message = f"expected {root.type}"
    elif root.is_error and not root.named_children:
        message = f"unexpected {node_text(root)}"
    else:
        message = "invalid syntax"
    raise UserError(node_loc(file, root), "invalid-syntax", message)


def node_loc(file: source.File, node: tree_sitter.Node) -> source.Loc:
    return source.Loc(
        file,
        source.Span(
            source.Cursor(
                node.start_byte, node.start_point.row, node.start_point.column
            ),
            source.Cursor(node.end_byte, node.end_point.row, node.end_point.column),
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
# Module graph loading
#


STDLIB_ROOT = Path(__file__).parent / "lib"
STDLIB_NAMESPACES = frozenset(("prelude", "std"))


def load_graph(
    parser: Parser,
    src_root: Path,
    entry_name: str,
    entry_path: Path,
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
        parsed = parser.read_file(path, cause)
        loaded[name] = parsed
        for imp in parsed.imports:
            target = resolve_module_path(imp.module, src_root)
            if imp.cfgs and not target.is_file():
                continue
            pending.append((imp.module, target, imp))
    return loaded


def entry_module_name(entry: Path, src_root: Path) -> str:
    try:
        relative = entry.resolve().relative_to(src_root.resolve())
    except ValueError:
        return "<entry>"
    return ".".join(relative.with_suffix("").parts)


def is_stdlib_module(name: str) -> bool:
    return name.split(".", 1)[0] in STDLIB_NAMESPACES


def reserved_namespace_error(loc: source.Loc, name: str) -> UserError:
    namespace = name.split(".", 1)[0]
    return UserError(
        loc,
        "duplicate-name",
        f"a module cannot be named {namespace}: that namespace is reserved"
        " for the standard library",
    )


def resolve_module_path(name: str, src_root: Path) -> Path:
    root = STDLIB_ROOT if is_stdlib_module(name) else src_root
    return root.joinpath(*name.split(".")).with_suffix(".volute")


#
# CST -> syntax tree
#


@dataclass(frozen=True)
class Builder:
    file: source.File

    def loc(self, node: tree_sitter.Node) -> source.Loc:
        return node_loc(self.file, node)

    def build_file(self, root: tree_sitter.Node) -> ast.File:
        export_node = root.child_by_field_name("export")
        export = (
            ast.Export(loc=self.loc(export_node), names=self._names(export_node))
            if export_node is not None
            else None
        )
        imports = tuple(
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
            for n in root.children_by_field_name("import")
            for g in n.children_by_field_name("group")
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
        value = self.build_expr(self._required(node, "value"))
        binding = ast.Binding(
            loc=loc,
            name=node_text(name_node) if name_node.type == "name" else None,
            value=value,
            is_impl=node.type == "impl_binding",
            cfgs=cfgs,
        )
        derived = [
            ast.Binding(
                loc=self.loc(class_node),
                name=None,
                value=derive_instance(
                    self.loc(class_node), node_text(class_node), binding
                ),
                is_impl=True,
                cfgs=cfgs,
            )
            for attribute in node.children_by_field_name("derive")
            for class_node in attribute.children_by_field_name("class")
        ]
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
                    loc=loc, value=int(self._field_text(node, "value"))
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
                result = node.child_by_field_name("result")
                return ast.LambdaExpr(
                    loc=loc,
                    params=self._params(node),
                    has_round_pack=node.child_by_field_name("round") is not None,
                    is_effectful=node.child_by_field_name("effect") is not None,
                    result=self.build_expr(result) if result is not None else None,
                    body=self.build_expr(self._required(node, "body")),
                )
            case "pi_expr":
                return ast.PiExpr(
                    loc=loc,
                    params=self._params(node),
                    has_round_pack=node.child_by_field_name("round") is not None,
                    is_effectful=node.child_by_field_name("effect") is not None,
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
                            value=self.build_expr(self._required(f, "value")),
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
                operator = self._field_text(node, "operator")
                operand_node = self._required(node, "operand")
                if operator == "-" and operand_node.type == "int_expr":
                    return ast.LiteralExpr(
                        loc=loc, value=-int(self._field_text(operand_node, "value"))
                    )
                if operator == "-" and operand_node.type == "float_expr":
                    return ast.LiteralExpr(
                        loc=loc, value=-float(self._field_text(operand_node, "value"))
                    )
                return ast.UnaryExpr(
                    loc=loc, operator=operator, operand=self.build_expr(operand_node)
                )
            case "binary_expr":
                return ast.BinaryExpr(
                    loc=loc,
                    operator=self._field_text(node, "operator"),
                    left=self.build_expr(self._required(node, "left")),
                    right=self.build_expr(self._required(node, "right")),
                )
            case _:
                raise InternalError(f"unexpected expression node {node.type!r}", loc)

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
            body = ast.LetExpr(
                loc=self.loc(statement),
                name=(
                    node_text(name_node)
                    if name_node is not None and name_node.type == "name"
                    else None
                ),
                value=self.build_expr(self._required(statement, "value")),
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
                return sign * int(text)
            case "float_literal":
                return sign * float(text)
            case "string_literal":
                return decode_string(text, loc)
            case _:
                return text == "true"

    def _params(self, node: tree_sitter.Node) -> tuple[ast.Param, ...]:
        """The square pack's parameters, then the round pack's."""
        return tuple(
            self._param(param, is_square=pack_name == "square")
            for pack_name in ("square", "round")
            for pack in node.children_by_field_name(pack_name)
            for param in pack.children_by_field_name("param")
        )

    def _param(self, node: tree_sitter.Node, *, is_square: bool) -> ast.Param:
        name_node = self._required(node, "name")
        type_node = node.child_by_field_name("type")
        return ast.Param(
            loc=self.loc(node),
            name=node_text(name_node) if name_node.type == "name" else None,
            type=self.build_expr(type_node) if type_node is not None else None,
            is_square=is_square,
            is_impl=node.child_by_field_name("impl") is not None,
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
    data = binding.value
    while isinstance(data, ast.LambdaExpr):
        target = ast.CallExpr(
            loc=loc,
            function=target,
            arguments=tuple(
                ast.NameExpr(loc=loc, name=require_name(p)) for p in data.params
            ),
        )
        for p in data.params:
            params.append(ast.Param(loc=loc, name=p.name, type=p.type, is_square=True))
            if isinstance(p.type, ast.NameExpr) and p.type.name == "Type":
                params.append(
                    ast.Param(
                        loc=loc,
                        name=f"$eq_{p.name}",
                        type=class_of(loc, class_name, require_name(p)),
                        is_square=True,
                        is_impl=True,
                    )
                )
        data = data.body
    match data:
        case ast.StructExpr(fields=fields):
            body = derive_struct_eq(loc, fields)
        case ast.EnumExpr(cases=cases):
            body = derive_enum_eq(loc, target, cases)
        case _:
            raise UserError(
                loc,
                "not-derivable",
                f"{class_name} is derived for a struct or an enum,"
                f" which {binding.name} is not",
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
                    params=(
                        ast.Param(loc=loc, name="$a"),
                        ast.Param(loc=loc, name="$b"),
                    ),
                    body=body,
                ),
            ),
        ),
    )
    if not params:
        return instance
    return ast.LambdaExpr(
        loc=loc, params=tuple(params), has_round_pack=False, body=instance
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
