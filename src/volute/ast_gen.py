"""Lower concrete syntax trees into cfg-filtered abstract syntax trees (`cst.Program -> ast.Program`)."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

import tree_sitter

from . import cst, source, vocab
from .ast import (
    ArrayExpr,
    AwaitExpr,
    BinaryExpr,
    Binding,
    BindPattern,
    CallExpr,
    CaseDecl,
    CfgPredicate,
    ConstructionExpr,
    DataPattern,
    EnumExpr,
    Export,
    ExprNode,
    ExternExpr,
    ExternStructExpr,
    FieldDecl,
    FieldExpr,
    FieldInit,
    FieldPattern,
    File,
    FmtExpr,
    IfExpr,
    Import,
    IncludeBytesExpr,
    IncludeStrExpr,
    IndexExpr,
    LambdaExpr,
    LetExpr,
    LiteralExpr,
    LiteralPattern,
    LiteralValue,
    MatchArm,
    MatchExpr,
    NameExpr,
    Param,
    PatternNode,
    PiExpr,
    Program,
    StructExpr,
    UnaryExpr,
    WildcardPattern,
)
from .cst import decode_format, decode_string, node_loc, node_text
from .excepts import InternalError, UserError

__all__ = ["lower", "lower_file"]


#
# Public API
#


def lower(program: cst.Program) -> Program:
    """Lower a parsed CST module graph into a cfg-filtered `ast.Program`."""
    modules = {
        name: select_file(lower_file(file), program.config)
        for name, file in program.modules.items()
    }
    return Program(program.entry, modules, program.config)


def lower_file(file: cst.File) -> File:
    """Lower one concrete syntax tree into an `ast.File`."""
    return Builder(file.source, file.data).build_file(file.root)


#
# Cfg filtering and include_str/include_bytes resolution
#


def select_file(file: File, config: vocab.BuildConfig) -> File:
    """Validate all `cfg(...)` predicates in `file`, drop inactive imports and
    bindings, and load `include_str(...)` files referenced by active bindings."""
    imports = tuple(imp for imp in file.imports if cfg_matches(imp.cfgs, config))
    bindings = tuple(
        replace(b, value=resolve_includes(b.value, file.loc.source))
        for b in file.bindings
        if cfg_matches(b.cfgs, config)
    )
    return replace(file, imports=imports, bindings=bindings)


def cfg_matches(cfgs: tuple[CfgPredicate, ...], config: vocab.BuildConfig) -> bool:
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


def resolve_includes(expr: ExprNode, file: source.File) -> ExprNode:
    match expr:
        case IncludeStrExpr(path=path, text=None):
            return replace(expr, text=load_included_str(file, path, expr.loc))
        case IncludeBytesExpr(path=path, data=None):
            return replace(expr, data=load_included(file, path, expr.loc))
        case (
            LiteralExpr()
            | NameExpr()
            | ExternStructExpr()
            | IncludeStrExpr()
            | IncludeBytesExpr()
        ):
            return expr
        case LambdaExpr(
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
        case PiExpr(square=square, round=round_, curly=curly, result=result):
            return replace(
                expr,
                square=resolve_params(square, file),
                round=resolve_params(round_, file) if round_ is not None else None,
                curly=resolve_params(curly, file),
                result=resolve_includes(result, file),
            )
        case CallExpr(function=function, arguments=arguments):
            return replace(
                expr,
                function=resolve_includes(function, file),
                arguments=tuple(resolve_includes(a, file) for a in arguments),
            )
        case FieldExpr(receiver=receiver):
            return replace(expr, receiver=resolve_includes(receiver, file))
        case IndexExpr(receiver=receiver, index=index):
            return replace(
                expr,
                receiver=resolve_includes(receiver, file),
                index=resolve_includes(index, file),
            )
        case ConstructionExpr(type=type_, fields=fields):
            return replace(
                expr,
                type=resolve_includes(type_, file),
                fields=tuple(
                    replace(f, value=resolve_includes(f.value, file)) for f in fields
                ),
            )
        case StructExpr(fields=fields):
            return replace(
                expr,
                fields=tuple(
                    replace(f, type=resolve_includes(f.type, file)) for f in fields
                ),
            )
        case EnumExpr(cases=cases):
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
        case ExternExpr(type=type_):
            return replace(expr, type=resolve_includes(type_, file))
        case IfExpr(condition=cond, consequence=cons, alternative=alt):
            return replace(
                expr,
                condition=resolve_includes(cond, file),
                consequence=resolve_includes(cons, file),
                alternative=resolve_includes(alt, file),
            )
        case MatchExpr(subject=subject, arms=arms):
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
        case LetExpr(value=value, body=body):
            return replace(
                expr,
                value=resolve_includes(value, file),
                body=resolve_includes(body, file),
            )
        case ArrayExpr(elements=elements):
            return replace(
                expr, elements=tuple(resolve_includes(e, file) for e in elements)
            )
        case UnaryExpr(operand=operand):
            return replace(expr, operand=resolve_includes(operand, file))
        case BinaryExpr(left=left, right=right):
            return replace(
                expr,
                left=resolve_includes(left, file),
                right=resolve_includes(right, file),
            )
        case AwaitExpr(call=call):
            resolved = resolve_includes(call, file)
            assert isinstance(resolved, CallExpr)
            return replace(expr, call=resolved)
        case FmtExpr(arguments=arguments):
            return replace(
                expr, arguments=tuple(resolve_includes(a, file) for a in arguments)
            )


def resolve_params(params: tuple[Param, ...], file: source.File) -> tuple[Param, ...]:
    return tuple(
        replace(p, type=resolve_includes(p.type, file) if p.type is not None else None)
        for p in params
    )


def resolve_pattern_includes(pattern: PatternNode, file: source.File) -> PatternNode:
    match pattern:
        case DataPattern(type=type_, fields=fields):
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


#
# CST -> syntax tree
#


@dataclass(frozen=True)
class Builder:
    file: source.File
    data: bytes

    def loc(self, node: tree_sitter.Node) -> source.Loc:
        return node_loc(self.file, node, self.data)

    def build_file(self, root: tree_sitter.Node) -> File:
        export_node = root.child_by_field_name("export")
        export = (
            Export(loc=self.loc(export_node), names=self._names(export_node))
            if export_node is not None
            else None
        )
        import_node = root.child_by_field_name("import")
        imports = (
            tuple(
                Import(
                    loc=self.loc(g),
                    module=self._field_text(g, "module"),
                    filter_names=(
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
        bindings: list[Binding] = []
        for node in root.children_by_field_name("item"):
            bindings.extend(self.build_bindings(node))
        return File(
            loc=self.loc(root),
            export=export,
            imports=imports,
            bindings=tuple(bindings),
        )

    def build_bindings(self, node: tree_sitter.Node) -> list[Binding]:
        """The binding `node` writes, then one instance for each class it derives."""
        loc = self.loc(node)
        cfgs = self._cfgs(node.child_by_field_name("cfg"))
        name_node = self._required(node, "name")
        value = self._definition(node, None)
        binding = Binding(
            loc=loc,
            name=node_text(name_node) if name_node.type == "name" else None,
            value=value,
            is_impl=node.type == "impl_binding",
            cfgs=cfgs,
        )
        seen_classes: set[str] = set()
        derived: list[Binding] = []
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
                    Binding(
                        loc=class_loc,
                        name=None,
                        value=derive_instance(class_loc, class_name, binding),
                        is_impl=True,
                        cfgs=cfgs,
                    )
                )
        return [binding, *derived]

    def _cfgs(self, node: tree_sitter.Node | None) -> tuple[CfgPredicate, ...]:
        if node is None:
            return ()
        return tuple(
            CfgPredicate(
                loc=self.loc(pred),
                key=self._field_text(pred, "key"),
                value=self._field_text(pred, "value"),
            )
            for attr in node.named_children
            if attr.type == "cfg_attribute"
            for pred in attr.children_by_field_name("predicate")
        )

    def build_expr(self, node: tree_sitter.Node) -> ExprNode:
        loc = self.loc(node)
        match node.type:
            case "int_expr":
                return LiteralExpr(
                    loc=loc,
                    value=parse_int_literal(self._field_text(node, "value"), loc),
                )
            case "float_expr":
                return LiteralExpr(
                    loc=loc, value=float(self._field_text(node, "value"))
                )
            case "string_expr":
                return LiteralExpr(
                    loc=loc,
                    value=decode_string(self._field_text(node, "value"), loc),
                )
            case "bool_expr":
                return LiteralExpr(
                    loc=loc, value=self._field_text(node, "value") == "true"
                )
            case "name_expr":
                return NameExpr(loc=loc, name=self._field_text(node, "name"))
            case "block_expr":
                return self._block(node)
            case "lambda_expr":
                return self._lambda(node, None)
            case "pi_expr":
                return PiExpr(
                    loc=loc,
                    square=self._square_pack(node),
                    round=self._round_pack(node),
                    curly=self._curly_pack(node) or (),
                    result=self.build_expr(self._required(node, "result")),
                )
            case "if_expr":
                return IfExpr(
                    loc=loc,
                    condition=self.build_expr(self._required(node, "condition")),
                    consequence=self.build_expr(self._required(node, "consequence")),
                    alternative=self.build_expr(self._required(node, "alternative")),
                )
            case "extern_expr" | "intrinsic_expr":
                return ExternExpr(
                    loc=loc,
                    type=self.build_expr(self._required(node, "type")),
                    link_name=decode_string(self._field_text(node, "link_name"), loc),
                    is_intrinsic=node.type == "intrinsic_expr",
                )
            case "extern_struct_expr":
                return ExternStructExpr(loc=loc)
            case "struct_expr":
                return StructExpr(loc=loc, fields=self._field_decls(node))
            case "enum_expr":
                return EnumExpr(
                    loc=loc,
                    cases=tuple(
                        CaseDecl(
                            loc=self.loc(case),
                            name=self._field_text(case, "name"),
                            fields=self._field_decls(case),
                        )
                        for case in node.children_by_field_name("case")
                    ),
                )
            case "match_expr":
                return MatchExpr(
                    loc=loc,
                    subject=self.build_expr(self._required(node, "subject")),
                    arms=tuple(
                        MatchArm(
                            loc=self.loc(arm),
                            pattern=self.build_pattern(self._required(arm, "pattern")),
                            body=self.build_expr(self._required(arm, "body")),
                        )
                        for arm in node.children_by_field_name("arm")
                    ),
                )
            case "array_expr":
                return ArrayExpr(
                    loc=loc,
                    elements=tuple(
                        self.build_expr(e)
                        for e in node.children_by_field_name("element")
                    ),
                )
            case "construction_expr":
                return ConstructionExpr(
                    loc=loc,
                    type=self.build_expr(self._required(node, "type")),
                    fields=tuple(
                        FieldInit(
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
                return FmtExpr(loc=loc, pieces=pieces, arguments=arguments)
            case "include_str_expr":
                path_str = decode_string(self._field_text(node, "path"), loc)
                return IncludeStrExpr(loc=loc, path=path_str)
            case "include_bytes_expr":
                path_str = decode_string(self._field_text(node, "path"), loc)
                return IncludeBytesExpr(loc=loc, path=path_str)
            case "index_expr":
                return IndexExpr(
                    loc=loc,
                    receiver=self.build_expr(self._required(node, "receiver")),
                    index=self.build_expr(self._required(node, "index")),
                )
            case "field_expr":
                return FieldExpr(
                    loc=loc,
                    receiver=self.build_expr(self._required(node, "receiver")),
                    member=self._field_text(node, "member"),
                )
            case "call_expr":
                return CallExpr(
                    loc=loc,
                    function=self.build_expr(self._required(node, "function")),
                    arguments=self._arguments(node),
                )
            case "colon_call_expr":
                function = self._required(node, "function")
                return CallExpr(
                    loc=loc,
                    function=NameExpr(loc=self.loc(function), name=node_text(function)),
                    arguments=(
                        self.build_expr(self._required(node, "receiver")),
                        *self._arguments(node),
                    ),
                )
            case "await_expr":
                call = self.build_expr(self._required(node, "call"))
                assert isinstance(call, CallExpr)
                return AwaitExpr(loc=loc, call=call)
            case "unary_expr":
                return self._unary(node, loc)
            case "binary_expr":
                operator = cast(
                    vocab.ExprBinaryOperator, self._field_text(node, "operator")
                )
                return BinaryExpr(
                    loc=loc,
                    operator=operator,
                    left=self.build_expr(self._required(node, "left")),
                    right=self.build_expr(self._required(node, "right")),
                )
            case _:
                raise InternalError(f"unexpected expression node {node.type!r}", loc)

    def _definition(self, node: tree_sitter.Node, self_name: str | None) -> ExprNode:
        """The value that `node` binds: `= value`, or a function definition,
        which calls itself by `self_name`."""
        value = self._required(node, "value")
        if value.type == "function_definition":
            return self._lambda(value, self_name)
        return self.build_expr(value)

    def _lambda(self, node: tree_sitter.Node, self_name: str | None) -> LambdaExpr:
        result = node.child_by_field_name("result")
        return LambdaExpr(
            loc=self.loc(node),
            square=self._square_pack(node),
            round=self._round_pack(node),
            curly=self._curly_pack(node),
            result=self.build_expr(result) if result is not None else None,
            body=self.build_expr(self._required(node, "body")),
            self_name=self_name,
        )

    def _unary(self, node: tree_sitter.Node, loc: source.Loc) -> ExprNode:
        operator = cast(vocab.UnaryOperator, self._field_text(node, "operator"))
        operand_node = self._required(node, "operand")
        if operator == "-" and operand_node.type == "int_expr":
            magnitude = parse_int_literal(self._field_text(operand_node, "value"), loc)
            # Keep `-0` as unary negation so unsigned types reject it.
            if magnitude > 0:
                return LiteralExpr(loc=loc, value=-magnitude)
        if operator == "-" and operand_node.type == "float_expr":
            return LiteralExpr(
                loc=loc, value=-float(self._field_text(operand_node, "value"))
            )
        return UnaryExpr(
            loc=loc, operator=operator, operand=self.build_expr(operand_node)
        )

    def _block(self, node: tree_sitter.Node) -> ExprNode:
        """`(a = e; f(a); g(a))` as nested lets. A block with no last
        expression is the unit value."""
        result = node.child_by_field_name("result")
        body: ExprNode = (
            self.build_expr(result)
            if result is not None
            else LiteralExpr(loc=self.loc(node), value=None)
        )
        for statement in reversed(node.children_by_field_name("statement")):
            name_node = statement.child_by_field_name("name")
            name = (
                node_text(name_node)
                if name_node is not None and name_node.type == "name"
                else None
            )
            body = LetExpr(
                loc=self.loc(statement),
                name=name,
                value=self._definition(statement, name),
                body=body,
                is_impl=statement.type == "local_impl_binding",
            )
        return body

    def build_pattern(self, node: tree_sitter.Node) -> PatternNode:
        loc = self.loc(node)
        match node.type:
            case "hole":
                return WildcardPattern(loc=loc)
            case "bind_pattern":
                return BindPattern(loc=loc, name=self._field_text(node, "name"))
            case "literal_pattern":
                return LiteralPattern(loc=loc, value=self._literal_value(node, loc))
            case "path_pattern":
                has_braces = any(child.type == "{" for child in node.children)
                return DataPattern(
                    loc=loc,
                    type=self.build_expr(self._required(node, "type")),
                    fields=self._field_patterns(node) if has_braces else None,
                )
            case _:
                raise InternalError(f"unexpected pattern node {node.type!r}", loc)

    def _literal_value(self, node: tree_sitter.Node, loc: source.Loc) -> LiteralValue:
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

    def _square_pack(self, node: tree_sitter.Node) -> tuple[Param, ...]:
        pack = node.child_by_field_name("square")
        if pack is None:
            return ()
        return tuple(self._param(p) for p in pack.children_by_field_name("param"))

    def _round_pack(self, node: tree_sitter.Node) -> tuple[Param, ...] | None:
        pack = node.child_by_field_name("round")
        if pack is None:
            return None
        return tuple(self._param(p) for p in pack.children_by_field_name("param"))

    def _curly_pack(self, node: tree_sitter.Node) -> tuple[Param, ...] | None:
        pack = node.child_by_field_name("curly")
        if pack is None:
            return None
        return tuple(self._curly_param(p) for p in pack.children_by_field_name("param"))

    def _param(self, node: tree_sitter.Node) -> Param:
        name_node = self._required(node, "name")
        type_node = node.child_by_field_name("type")
        return Param(
            loc=self.loc(node),
            name=node_text(name_node) if name_node.type == "name" else None,
            type=self.build_expr(type_node) if type_node is not None else None,
        )

    def _curly_param(self, node: tree_sitter.Node) -> Param:
        name_node = node.child_by_field_name("name")
        type_node = self._required(node, "type")
        return Param(
            loc=self.loc(node),
            name=(
                node_text(name_node)
                if name_node is not None and name_node.type == "name"
                else None
            ),
            type=self.build_expr(type_node),
        )

    def _field_decls(self, node: tree_sitter.Node) -> tuple[FieldDecl, ...]:
        return tuple(
            FieldDecl(
                loc=self.loc(f),
                name=self._field_text(f, "name"),
                type=self.build_expr(self._required(f, "type")),
                is_impl=f.child_by_field_name("impl") is not None,
            )
            for f in node.children_by_field_name("field")
        )

    def _field_patterns(self, node: tree_sitter.Node) -> tuple[FieldPattern, ...]:
        fields: list[FieldPattern] = []
        for f in node.children_by_field_name("field"):
            name = self._field_text(f, "name")
            pattern_node = f.child_by_field_name("pattern")
            pattern = (
                self.build_pattern(pattern_node)
                if pattern_node is not None
                else BindPattern(loc=self.loc(f), name=name)
            )
            fields.append(FieldPattern(loc=self.loc(f), name=name, pattern=pattern))
        return tuple(fields)

    def _arguments(self, node: tree_sitter.Node) -> tuple[ExprNode, ...]:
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


def derive_instance(loc: source.Loc, class_name: str, binding: Binding) -> ExprNode:
    """`class_name`'s instance for the struct or enum that `binding` names,
    written from its fields or cases. A type parameter of the binding needs
    an instance of its own."""
    if class_name != "Eq":
        raise UserError(loc, "not-derivable", f"{class_name} cannot be derived")
    assert binding.name is not None
    target: ExprNode = NameExpr(loc=loc, name=binding.name)
    params: list[Param] = []
    implicits: list[Param] = []
    data = binding.value
    while isinstance(data, LambdaExpr):
        for p in data.square:
            params.append(Param(loc=loc, name=p.name, type=p.type))
            if isinstance(p.type, NameExpr) and p.type.name == "Type":
                implicits.append(
                    Param(
                        loc=loc,
                        name=None,
                        type=class_of(loc, class_name, require_name(p)),
                    )
                )
        if data.round is not None:
            target = CallExpr(
                loc=loc,
                function=target,
                arguments=tuple(
                    NameExpr(loc=loc, name=require_name(p)) for p in data.round
                ),
            )
            for p in data.round:
                params.append(Param(loc=loc, name=p.name, type=p.type))
                if isinstance(p.type, NameExpr) and p.type.name == "Type":
                    implicits.append(
                        Param(
                            loc=loc,
                            name=None,
                            type=class_of(loc, class_name, require_name(p)),
                        )
                    )
        if data.curly:
            implicits.extend(data.curly)
        data = data.body
    match data:
        case StructExpr(fields=fields):
            body = derive_struct_eq(loc, fields)
            uses_params = bool(fields)
        case EnumExpr(cases=cases):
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
        (Param(loc=loc, name="$a"), Param(loc=loc, name="$b"))
        if uses_params
        else (Param(loc=loc, name=None), Param(loc=loc, name=None))
    )
    instance = ConstructionExpr(
        loc=loc,
        type=CallExpr(
            loc=loc,
            function=NameExpr(loc=loc, name=class_name),
            arguments=(target,),
        ),
        fields=(
            FieldInit(
                loc=loc,
                name="eq",
                value=LambdaExpr(
                    loc=loc,
                    round=eq_params,
                    body=body,
                ),
            ),
        ),
    )
    if not params and not implicits:
        return instance
    return LambdaExpr(
        loc=loc,
        square=tuple(params),
        round=None,
        curly=tuple(implicits) if implicits else None,
        body=instance,
    )


def require_name(param: Param) -> str:
    if param.name is None:
        raise UserError(
            param.loc, "not-derivable", "a derived type names every parameter"
        )
    return param.name


def class_of(loc: source.Loc, class_name: str, param_name: str) -> ExprNode:
    return CallExpr(
        loc=loc,
        function=NameExpr(loc=loc, name=class_name),
        arguments=(NameExpr(loc=loc, name=param_name),),
    )


def derive_struct_eq(loc: source.Loc, fields: Iterable[FieldDecl]) -> ExprNode:
    return all_equal(
        loc,
        [
            (
                FieldExpr(
                    loc=loc, receiver=NameExpr(loc=loc, name="$a"), member=f.name
                ),
                FieldExpr(
                    loc=loc, receiver=NameExpr(loc=loc, name="$b"), member=f.name
                ),
            )
            for f in fields
        ],
    )


def derive_enum_eq(
    loc: source.Loc, target: ExprNode, cases: tuple[CaseDecl, ...]
) -> ExprNode:
    if not cases:
        return LiteralExpr(loc=loc, value=True)

    def case_pattern(case: CaseDecl, prefix: str) -> DataPattern:
        return DataPattern(
            loc=loc,
            type=FieldExpr(loc=loc, receiver=target, member=case.name),
            fields=tuple(
                FieldPattern(
                    loc=loc,
                    name=f.name,
                    pattern=BindPattern(loc=loc, name=f"{prefix}{i}"),
                )
                for i, f in enumerate(case.fields)
            ),
        )

    arms: list[MatchArm] = []
    for case in cases:
        same_case = MatchArm(
            loc=loc,
            pattern=case_pattern(case, "$r"),
            body=all_equal(
                loc,
                [
                    (
                        NameExpr(loc=loc, name=f"$l{i}"),
                        NameExpr(loc=loc, name=f"$r{i}"),
                    )
                    for i in range(len(case.fields))
                ],
            ),
        )
        other_case = MatchArm(
            loc=loc,
            pattern=WildcardPattern(loc=loc),
            body=LiteralExpr(loc=loc, value=False),
        )
        arms.append(
            MatchArm(
                loc=loc,
                pattern=case_pattern(case, "$l"),
                body=MatchExpr(
                    loc=loc,
                    subject=NameExpr(loc=loc, name="$b"),
                    arms=(same_case, other_case) if len(cases) > 1 else (same_case,),
                ),
            )
        )
    return MatchExpr(loc=loc, subject=NameExpr(loc=loc, name="$a"), arms=tuple(arms))


def all_equal(loc: source.Loc, pairs: list[tuple[ExprNode, ExprNode]]) -> ExprNode:
    if not pairs:
        return LiteralExpr(loc=loc, value=True)
    tests: list[ExprNode] = [
        BinaryExpr(loc=loc, operator="==", left=left, right=right)
        for left, right in pairs
    ]
    expr = tests[-1]
    for test in reversed(tests[:-1]):
        expr = BinaryExpr(loc=loc, operator="and", left=test, right=expr)
    return expr
