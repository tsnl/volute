"""Elaborate an AST and resolved module graph into checked Core (`(ast.Program, ModuleGraph) -> core.Program`)."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from . import ast, vocab
from .core import (
    BOOL,
    BYTE_SPAN,
    BYTES,
    NEVER,
    TYPE,
    TYPE_PRIMITIVES,
    UNIT,
    App,
    Case,
    Data,
    DataValue,
    Def,
    Definition,
    If,
    Lam,
    Let,
    Lit,
    Make,
    MakeValue,
    Name,
    PiValue,
    Prim,
    PrimValue,
    Program,
    Project,
    Term,
    Thunk,
    TypeFormer,
    Value,
    Var,
    Verdict,
    array_type,
    builtin_type,
)
from .core_calls import CallElaborator
from .core_coerce import Coercer
from .core_data import DataElaborator
from .core_demand import (
    Binder,
    LetBinder,
    demand,
    is_never,
    require_static,
    run_eval,
)
from .core_match import compile_match
from .core_nbe import (
    definition_value,
    describe,
    evaluate,
    force,
    is_io,
    is_static_only,
    lookup_opt,
    open_params,
    primitive_type,
    quote,
    round_float,
    scalar_name,
    split_params,
    unify,
)
from .core_ops import OpElaborator
from .core_search import (
    Context,
    Expected,
    InstanceSearcher,
    Local,
    OpenContext,
    Scope,
    is_numeric_literal_expr,
    likely,
    require_distinct,
)
from .excepts import UserError
from .modules import Item, Module, ModuleGraph, is_stdlib_module
from .source import Loc

__all__ = ["elaborate"]


#
# Public API
#


def elaborate(program: ast.Program, graph: ModuleGraph, entry: str) -> Program:
    """Check every binding of every module, and name the one that `entry` is."""
    elaborator = Elaborator(program, graph)
    for item in list(elaborator.items.values()):
        _ = elaborator.type_of(item.definition, item.definition.loc)
    for item in elaborator.anonymous:
        elaborator.check_orphan(item)
    return Program(elaborator.entry(entry), program.config)


#
# The elaborator
#


@dataclass
class Elaborator:
    program: ast.Program
    graph: ModuleGraph
    binders: dict[Name, Binder] = field(default_factory=dict)
    search: InstanceSearcher = field(init=False)
    coerce: Coercer = field(init=False)
    data_elab: DataElaborator = field(init=False)
    calls: CallElaborator = field(init=False)
    ops: OpElaborator = field(init=False)

    def __post_init__(self) -> None:
        self.search = InstanceSearcher(self, list(self.graph.anonymous))
        self.coerce = Coercer(self, self.search, self.binders)
        self.data_elab = DataElaborator(self, self.search, self.coerce, self.binders)
        self.calls = CallElaborator(
            self, self.search, self.coerce, self.data_elab, self.binders
        )
        self.ops = OpElaborator(self, self.search, self.binders)

    @property
    def modules(self) -> dict[str, Module]:
        return self.graph.modules

    @property
    def items(self) -> dict[Definition, Item]:
        return self.graph.items

    @property
    def anonymous(self) -> list[Item]:
        return self.graph.anonymous

    def exported(self, module: Module, name: str, loc: Loc) -> Definition | Module:
        return self.graph.exported(module, name, loc)

    def prelude_definition(self, name: str) -> Definition:
        return self.graph.prelude_definition(name)

    def entry(self, name: str) -> Definition:
        module = self.modules[self.program.entry]
        definition = module.own.get(name)
        if definition is None:
            raise UserError(
                module.file.loc, "invalid-entry", f"the program has no `{name}`"
            )
        type_ = force(self.type_of(definition, definition.loc))
        if not isinstance(type_, PiValue) or not isinstance(definition.term, Lam):
            raise UserError(
                definition.loc,
                "invalid-entry",
                f"`{name}` must be a function of no arguments (and at most `{{IO}}`)",
            )
        regular, ctx_param = split_params(type_.node.params)
        if regular or (
            ctx_param is not None
            and not is_io(
                run_eval(lambda: evaluate(ctx_param.type, type_.env), definition.loc)
            )
        ):
            raise UserError(
                definition.loc,
                "invalid-entry",
                f"`{name}` must be a function of no arguments (and at most `{{IO}}`)",
            )
        result = run_eval(
            lambda: evaluate(type_.node.result, type_.env), definition.loc
        )
        if run_eval(lambda: is_static_only(result), definition.loc):
            raise UserError(
                definition.loc,
                "invalid-entry",
                f"`{name}` cannot return a compile-time-only type ({describe(result)})",
            )
        return definition

    #
    # Bindings
    #

    def type_of(self, definition: Definition, loc: Loc) -> Value:
        """The type of a binding, which is checked on first use. Inside its
        own definition, that is the type its first line promises."""
        item = self.items[definition]
        if item.state == "new":
            self.search.settled(lambda: self.check_item(item))
        elif item.state == "running":
            item.observed = True
            if definition.type is None:
                definition.type = self.search.settled(
                    lambda: self.promised_type(item, loc)
                )
        assert definition.type is not None
        return definition.type

    def check_item(self, item: Item) -> None:
        syntax = item.syntax
        assert syntax is not None
        item.state = "running"
        definition = item.definition
        ctx = Context(item.module, definition.name)
        value = syntax.value

        def checked() -> tuple[Term, Value]:
            if isinstance(value, ast.LambdaExpr):
                return self.function(
                    value, ctx, None, item, is_impl_provider=syntax.is_impl
                )
            if syntax.is_impl and isinstance(value, ast.ConstructionExpr):
                type_term, data, case = self.constructed(value.type, ctx)
                return self.data_elab.make(
                    type_term,
                    data,
                    case,
                    value.fields,
                    ctx,
                    value.loc,
                    is_impl_provider=True,
                )
            return self.infer(value, ctx)

        term, type_ = run_eval(checked, value.loc)
        self.require_static(term, value.loc)
        if (
            item.observed
            and definition.type is not None
            and self.unify(type_, definition.type, value.loc) is Verdict.DIFFERENT
        ):
            raise UserError(
                value.loc,
                "signature-mismatch",
                f"{definition.name} was used recursively as"
                f" {describe(definition.type)}, but its definition has"
                f" type {describe(type_)}",
            )
        definition.term, definition.type = term, type_
        item.state = "done"

    def promised_type(self, item: Item, loc: Loc) -> Value:
        assert item.syntax is not None
        ctx = Context(item.module, item.definition.name)
        promised = self.predict(item.syntax.value, ctx)
        if promised is None:
            raise UserError(
                loc,
                "missing-annotation",
                f"{item.definition.name} is used in its own definition, so its"
                " type must be written: state the result type of the function",
            )
        return promised

    def predict(self, expr: ast.ExprNode, ctx: Context) -> Value | None:
        """The type that `expr` has by its form alone: a function with its
        result type stated, a type, or a construction, which names its type."""
        match expr:
            case (
                ast.StructExpr()
                | ast.EnumExpr()
                | ast.ExternStructExpr()
                | ast.PiExpr()
            ):
                return TYPE
            case ast.ConstructionExpr():
                _, data, _ = self.constructed(expr.type, ctx)
                return data
            case ast.LambdaExpr():
                params, inner, _, _ = self.calls.header(
                    expr.square, expr.round, expr.curly, ctx, None, None, expr.loc
                )
                if expr.result is not None:
                    result = self.check(expr.result, TYPE, inner)
                    predicted = self.evaluate(result, inner, expr.result.loc)
                else:
                    predicted = self.predict(expr.body, inner)
                    if predicted is None:
                        return None
                    result = quote(predicted)
                signature = self.calls.signature(expr, params, result, predicted, inner)
                return PiValue(signature, ctx.env)
            case _:
                return None

    def check_orphan(self, item: Item) -> None:
        """An anonymous instance is written with its typeclass or with a
        type it is for, so that no two modules can offer the same one.
        Every directly and indirectly offered instance (via `impl` fields)
        must satisfy the orphan rule."""
        if item.syntax is None or is_stdlib_module(item.module.name):
            return
        type_ = self.type_of(item.definition, item.definition.loc)
        local = item.module.name
        offered = self.search.offered(type_, item.syntax, item.definition.loc)
        if not offered:
            raise UserError(
                item.definition.loc,
                "orphan-impl",
                f"an anonymous `impl` must be a struct instance, not {describe(type_)}",
            )
        for head, _path, made in offered:
            arguments = [
                found
                for p in (head.maker.signature.params if head.maker is not None else ())
                if (found := lookup_opt(made.env, p.name)) is not None
            ]
            if head.module == local or any(
                node.module == local for a in arguments for node in data_nodes(a)
            ):
                continue
            raise UserError(
                item.definition.loc,
                "orphan-impl",
                f"an instance of {describe(made)} is written in the module"
                " of its typeclass or of a type it is for; give it a name to"
                " offer it only where that name is in scope",
            )

    #
    # Expressions
    #

    def check(self, expr: ast.ExprNode, expected: Value, ctx: Context) -> Term:
        """The term for `expr`, which must have the type `expected`."""
        if isinstance(expr, ast.NameExpr | ast.FieldExpr):
            term, actual = self.value_ref(expr, ctx)
            term, actual = self.coerce.as_value(expr, term, actual, expected, ctx)
        else:
            term, actual = self.infer(expr, ctx, Expected(expected, True))
            term, actual = self.coerce.as_value(expr, term, actual, expected, ctx)
        return self.coerce.expect(term, actual, expected, ctx, expr.loc)

    def value_ref(
        self, expr: ast.NameExpr | ast.FieldExpr, ctx: Context
    ) -> tuple[Term, Value]:
        """A name or field used in value position: keeps square packs open for
        `as_value`, while lifting second-class context fields to functions."""
        if isinstance(expr, ast.NameExpr):
            return self.name(expr, ctx, None, apply_square=False, as_callee=False)
        module = self.data_elab.module_named(expr.receiver, ctx)
        if module is not None:
            found = self.exported(module, expr.member, expr.loc)
            if isinstance(found, Definition):
                return Def(found), self.type_of(found, expr.loc)
        return self.data_elab.field(expr, ctx, None, as_callee=False)

    def infer(
        self, expr: ast.ExprNode, ctx: Context, expected: Expected | None = None
    ) -> tuple[Term, Value]:
        """The term for `expr` and its type. `expected` is the type it is
        expected to have, which settles what `expr` alone leaves open."""
        hint = expected.type if expected is not None else None
        match expr:
            case ast.LiteralExpr(value=value):
                return self.literal(value, hint, expr.loc)
            case ast.NameExpr():
                return self.name(expr, ctx, expected, apply_square=True)
            case ast.LambdaExpr():
                return self.function(expr, ctx, hint, None)
            case ast.PiExpr():
                return self.calls.function_type(expr, ctx)
            case ast.CallExpr():
                return self.calls.call(expr, ctx, expected)
            case ast.FieldExpr():
                return self.data_elab.field(expr, ctx, expected)
            case ast.IndexExpr():
                return self.ops.index(expr, ctx)
            case ast.ConstructionExpr():
                type_term, data, case = self.constructed(expr.type, ctx)
                return self.data_elab.make(
                    type_term, data, case, expr.fields, ctx, expr.loc
                )
            case ast.StructExpr():
                fields = self.data_elab.field_decls(expr.fields, ctx)
                return self.data_elab.data(
                    "struct", (Case(ctx.name, fields),), expr, ctx
                )
            case ast.EnumExpr():
                cases = tuple(
                    Case(case.name, self.data_elab.field_decls(case.fields, ctx))
                    for case in expr.cases
                )
                require_distinct(((c.name, c.loc) for c in expr.cases), "case")
                return self.data_elab.data("enum", cases, expr, ctx)
            case ast.ExternStructExpr():
                return self.data_elab.data("extern", (), expr, ctx)
            case ast.ExternExpr():
                return self.data_elab.extern(expr, ctx)
            case ast.IfExpr():
                return self.conditional(expr, ctx, expected)
            case ast.MatchExpr():
                return compile_match(self, expr, ctx, expected)
            case ast.LetExpr():
                name, value, inner = self.let_value(expr, ctx)
                body, type_ = self.infer(expr.body, inner, expected)
                return Let(name, value, body), type_
            case ast.ArrayExpr():
                return self.array(expr, ctx, hint)
            case ast.UnaryExpr():
                return self.ops.unary(expr, ctx, likely(hint))
            case ast.BinaryExpr():
                return self.ops.binary(expr, ctx, likely(hint))
            case ast.AwaitExpr():
                return self.calls.await_(expr, ctx)
            case ast.FmtExpr():
                return self.ops.fmt(expr, ctx)
            case ast.IncludeStrExpr():
                return self.literal(included_text(expr), None, expr.loc)
            case ast.IncludeBytesExpr():
                return Lit(included(expr), BYTES), BYTE_SPAN

    def literal(
        self, value: ast.LiteralValue, hint: Value | None, loc: Loc
    ) -> tuple[Term, Value]:
        scalar = scalar_name(hint) if hint is not None else None
        match value:
            case None:
                return Lit(None, "unit"), UNIT
            case bool():
                return Lit(value, "bool"), BOOL
            case str():
                text = self.prelude_definition("Text")
                bytes_ = Lit(value.encode("utf-8"), BYTES)
                return Make(Def(text), 0, (bytes_,)), self.value_of(text, loc)
            case float():
                float_type = scalar if scalar == "f32" else "f64"
                if not vocab.float_fits(value, float_type):
                    raise UserError(
                        loc,
                        "literal-out-of-range",
                        f"this literal is too large for a {float_type}",
                    )
                rounded = round_float(value, float_type)
                return Lit(rounded, float_type), builtin_type(float_type)
            case int():
                int_type = (
                    scalar if scalar is not None and scalar in vocab.INTEGERS else "i32"
                )
                if not vocab.literal_fits(value, int_type):
                    raise UserError(
                        loc, "literal-out-of-range", f"{value} is not a {int_type}"
                    )
                return Lit(value, int_type), builtin_type(int_type)

    def name(
        self,
        expr: ast.NameExpr,
        ctx: Context,
        expected: Expected | None,
        *,
        apply_square: bool,
        as_callee: bool = False,
    ) -> tuple[Term, Value]:
        term: Term
        found_local = self.lookup_scope_name(
            expr.name, ctx, expr.loc, as_callee=as_callee
        )
        if found_local is not None:
            term, type_ = found_local
        else:
            found = self.resolve(expr.name, ctx.module, expr.loc)
            if isinstance(found, Module):
                raise UserError(
                    expr.loc,
                    "missing-symbol",
                    f"{expr.name} is a module; name what is in it, as in"
                    f" `{expr.name}.name`",
                )
            if isinstance(found, TypeFormer):
                term, type_ = Prim(found), primitive_type(found)
            else:
                term, type_ = Def(found), self.type_of(found, expr.loc)
        if apply_square:
            return self.apply_square(term, type_, ctx, expr.loc, expected)
        return term, type_

    def lookup_scope_name(
        self,
        text: str,
        ctx: Context,
        loc: Loc,
        *,
        as_callee: bool,
    ) -> tuple[Term, Value] | None:
        """Resolve `text` in lexical scope: explicit locals first, then
        unqualified fields of lexical `{...}` / `impl` context objects."""
        local = ctx.find(text)
        if local is not None:
            if local.is_untyped_self:
                raise UserError(
                    loc,
                    "missing-annotation",
                    f"{text} is used in its own definition, so its type must be"
                    " written: state the result type of the function",
                )
            if local.is_context:
                raise UserError(
                    loc,
                    "context-escape",
                    f"`{text}` is an implicit context binding and cannot be used"
                    f" as a first-class value; access its fields with `{text}.field`",
                )
            return Var(local.name), local.type
        scope = ctx.scope
        while scope is not None:
            entry = scope[0]
            if entry.is_instance:
                pack_entries, scope = self.collect_context_pack(scope)
                matches = self.context_entries_field_matches(
                    pack_entries, text, loc, skip_impl_fields=True
                )
                if matches:
                    if len(matches) > 1:
                        types = ", ".join(describe(m[0]) for m in matches)
                        raise UserError(
                            loc,
                            "ambiguous-field",
                            f"`{text}` is ambiguous across implicits ({types});"
                            " name one of the context parameters to disambiguate",
                        )
                    owner_type, recv, idx, ftype = matches[0]
                    return self.coerce.lift_context_field(
                        owner_type, recv, idx, ftype, ctx, loc, as_callee=as_callee
                    )
                continue
            scope = scope[1]
        if ctx.open_context is not None:
            peeked = self.peek_open_context_field(text, ctx.open_context, loc)
            if peeked is not None:
                owner_type, recv, idx, ftype = peeked
                return self.coerce.lift_context_field(
                    owner_type, recv, idx, ftype, ctx, loc, as_callee=as_callee
                )
        return None

    def collect_context_pack(
        self, scope: Scope
    ) -> tuple[list[tuple[Term, Value]], Scope]:
        """Gather unpacked `(term, type)` entries for one `{...}` pack or local
        `impl` binding, returning the remaining outer scope."""
        assert scope is not None
        pack_name = scope[0].name
        entries: list[tuple[Term, Value]] = []
        while scope is not None and scope[0].name is pack_name:
            part = scope[0]
            if part.is_instance:
                owner_term = part.term or Var(part.name)
                entries.extend(self.search.unpack_context(owner_term, part.type))
            scope = scope[1]
        return entries, scope

    def peek_open_context_field(
        self, text: str, open_ctx: OpenContext, loc: Loc
    ) -> tuple[Value, Term, int, Value] | None:
        """When an inline `lambda` inherits an open context `?E`, an unqualified
        operation from the enclosing scope's implicits pulls its capability
        type into `?E` instead of capturing the outer handler."""
        scope = open_ctx.outer_ctx.scope
        while scope is not None:
            local = scope[0]
            if local.text == text and not local.is_context:
                return None
            if local.is_instance:
                pack_entries, scope = self.collect_context_pack(scope)
                matches = self.context_entries_field_matches(
                    pack_entries, text, loc, skip_impl_fields=True
                )
                if len(matches) == 1:
                    owner_type, _, idx, ftype = matches[0]
                    recv = self.search.record_open_lookup(open_ctx, owner_type, loc)
                    return owner_type, recv, idx, ftype
                if len(matches) > 1:
                    return None
                continue
            scope = scope[1]
        return None

    def context_field_matches(
        self,
        term: Term,
        type_: Value,
        member: str,
        loc: Loc,
        *,
        skip_impl_fields: bool = False,
    ) -> list[tuple[Value, Term, int, Value]]:
        """Fields named `member` offered by a context binding (unfolding `And`
        right-first, deduplicating identical capability types)."""
        return self.context_entries_field_matches(
            self.search.unpack_context(term, type_),
            member,
            loc,
            skip_impl_fields=skip_impl_fields,
        )

    def context_entries_field_matches(
        self,
        entries: list[tuple[Term, Value]],
        member: str,
        loc: Loc,
        *,
        skip_impl_fields: bool = False,
    ) -> list[tuple[Value, Term, int, Value]]:
        found: list[tuple[Value, Term, int, Value]] = []
        seen_types: list[Value] = []
        for entry_term, entry_type in entries:
            entry_type = force(entry_type)
            if any(unify(entry_type, prev) is Verdict.EQUAL for prev in seen_types):
                continue
            seen_types.append(entry_type)
            direct = self.data_elab.struct_field(
                entry_term,
                entry_type,
                member,
                loc,
                skip_impl_fields=skip_impl_fields,
            )
            if direct is not None:
                found.append((entry_type, entry_term, direct[0], direct[1]))
                continue
            if isinstance(entry_type, DataValue):
                for _, path, made in self.search.offered(entry_type, None, loc):
                    if not path:
                        continue
                    sub_term = entry_term
                    for step in path:
                        sub_term = Project(sub_term, step)
                    sub = self.data_elab.struct_field(
                        sub_term,
                        made,
                        member,
                        loc,
                        skip_impl_fields=skip_impl_fields,
                    )
                    if sub is not None:
                        found.append((made, sub_term, sub[0], sub[1]))
                        break
        return found

    def resolve(
        self, text: str, module: Module, loc: Loc
    ) -> Definition | TypeFormer | Module:
        found = module.visible.get(text) or TYPE_PRIMITIVES.get(text)
        if found is None:
            raise UserError(loc, "missing-symbol", f"nothing is named {text} here")
        return found

    def apply_square(
        self,
        term: Term,
        type_: Value,
        ctx: Context,
        loc: Loc,
        expected: Expected | None,
    ) -> tuple[Term, Value]:
        """A function with only a square pack is applied where it is named."""
        type_ = force(type_)
        while isinstance(type_, PiValue) and not type_.node.has_round_pack:
            term, type_ = self.apply_function(term, type_, (), ctx, loc, expected)
            type_ = force(type_)
        return term, type_

    def value_of(self, definition: Definition, loc: Loc) -> Value:
        _ = self.type_of(definition, loc)
        return run_eval(lambda: definition_value(definition), loc)

    #
    # Control flow and bindings
    #

    def conditional(
        self, expr: ast.IfExpr, ctx: Context, expected: Expected | None
    ) -> tuple[Term, Value]:
        """An `if`. Where its type is given, each arm is held to that type
        on its own, so that an arm may have a type that only its own copies
        make the same. Otherwise its type is that of the first arm that
        returns."""
        condition = self.check(expr.condition, BOOL, ctx)
        if expected is not None and expected.is_required:
            consequence = self.check(expr.consequence, expected.type, ctx)
            alternative = self.check(expr.alternative, expected.type, ctx)
            return If(condition, consequence, alternative), expected.type
        consequence, type_ = self.infer(expr.consequence, ctx, expected)
        if is_never(type_):
            alternative, type_ = self.infer(expr.alternative, ctx, expected)
        else:
            alternative = self.check(expr.alternative, type_, ctx)
        return If(condition, consequence, alternative), type_

    def let_value(self, expr: ast.LetExpr, ctx: Context) -> tuple[Name, Term, Context]:
        """The name and value that a binding binds, and the context of
        what follows it."""
        if expr.is_impl and isinstance(expr.value, ast.ConstructionExpr):
            type_term, data, case = self.constructed(expr.value.type, ctx)
            value, value_type = self.data_elab.make(
                type_term,
                data,
                case,
                expr.value.fields,
                ctx,
                expr.value.loc,
                is_impl_provider=True,
            )
        else:
            value, value_type = self.infer(expr.value, ctx)
        text = expr.name or "_"
        name = Name("$impl" if expr.is_impl and expr.name is None else text)
        inner = self.bind_let(
            ctx,
            Local(
                text,
                name,
                value_type,
                is_instance=expr.is_impl,
                is_context=expr.is_impl,
            ),
            value,
        )
        if run_eval(lambda: is_static_only(value_type), expr.loc):
            demand(self.binders, name, expr.loc)
        return name, value, inner

    def bind_let(self, ctx: Context, local: Local, value: Term) -> Context:
        """A binding's value is worked out here only if a type asks for it."""
        self.binders[local.name] = LetBinder(value)
        return ctx.bind(local, Thunk(lambda: evaluate(value, ctx.env)))

    def array(
        self, expr: ast.ArrayExpr, ctx: Context, hint: Value | None
    ) -> tuple[Term, Value]:
        element_type = array_element(hint)
        terms: list[Term | None] = [None] * len(expr.elements)
        if element_type is None:
            if not expr.elements:
                raise UserError(
                    expr.loc,
                    "cannot-infer",
                    "nothing here says what an empty array holds",
                )
            # A number takes its type from an element that has one, skipping
            # diverging (`never`) elements so `[trap(), 1]` infers `i32`.
            non_literals = [
                i for i, e in enumerate(expr.elements) if not is_numeric_literal_expr(e)
            ]
            for idx in non_literals:
                inferred_term, inferred_type = self.infer(expr.elements[idx], ctx)
                terms[idx] = inferred_term
                if not is_never(inferred_type):
                    element_type = inferred_type
                    break
            if element_type is None:
                for idx in range(len(expr.elements)):
                    if terms[idx] is None:
                        terms[idx], element_type = self.infer(expr.elements[idx], ctx)
                        break
            if element_type is None:
                element_type = NEVER
        for index, element in enumerate(expr.elements):
            if terms[index] is None:
                terms[index] = self.check(element, element_type, ctx)
        length = Lit(len(expr.elements), "usize")
        type_term = App(Prim(TYPE_PRIMITIVES["Arr"]), (quote(element_type), length))
        made = Make(type_term, 0, tuple(cast(list[Term], terms)))
        return made, array_type(element_type, length)

    #
    # Evaluation and comparison
    #

    def evaluate(self, term: Term, ctx: Context, loc: Loc) -> Value:
        """The value of a term that a type depends on, which makes every
        name the term mentions static."""
        self.require_static(term, loc)
        return run_eval(lambda: evaluate(term, ctx.env), loc)

    def function(
        self,
        expr: ast.LambdaExpr,
        ctx: Context,
        hint: Value | None,
        owner: Item | None,
        *,
        inherit_context: bool = False,
        is_impl_provider: bool = False,
    ) -> tuple[Term, Value]:
        return self.calls.function(
            expr,
            ctx,
            hint,
            owner,
            inherit_context=inherit_context,
            is_impl_provider=is_impl_provider,
        )

    def apply_function(
        self,
        function: Term,
        type_: PiValue,
        arguments: tuple[ast.ExprNode, ...],
        ctx: Context,
        loc: Loc,
        expected: Expected | None,
    ) -> tuple[Term, Value]:
        return self.calls.apply_function(function, type_, arguments, ctx, loc, expected)

    def constructed(
        self, type_expr: ast.ExprNode, ctx: Context
    ) -> tuple[Term, DataValue, int]:
        return self.data_elab.constructed(type_expr, ctx)

    def unify(self, left: Value, right: Value, loc: Loc) -> Verdict:
        return self.search.unify(left, right, loc)

    def require_static(
        self,
        term: Term,
        loc: Loc,
        *,
        allow_runtime: frozenset[Name] = frozenset(),
    ) -> None:
        require_static(self.binders, term, loc, allow_runtime=allow_runtime)


#
# Helpers
#


def included_text(expr: ast.IncludeStrExpr) -> str:
    try:
        return included(expr).decode("utf-8")
    except UnicodeDecodeError as error:
        raise UserError(
            expr.loc,
            "include-failed",
            f"{expr.path} is not valid UTF-8: {error.reason}",
        ) from None


def included(expr: ast.IncludeStrExpr | ast.IncludeBytesExpr) -> bytes:
    """The bytes of the file that `expr` names, beside the file it is written in."""
    relative = Path(expr.path)
    if not expr.path or relative.is_absolute() or relative.anchor:
        raise UserError(
            expr.loc,
            "include-failed",
            f"an included path must be relative to the source file: {expr.path!r}",
        )
    target = expr.loc.source.path.parent / relative
    try:
        return target.read_bytes()
    except OSError as error:
        raise UserError(
            expr.loc,
            "include-failed",
            f"cannot read {target}: {error.strerror or error}",
        ) from None


def array_element(hint: Value | None) -> Value | None:
    hint = force(hint) if hint is not None else None
    if (
        isinstance(hint, PrimValue)
        and hint.primitive is TYPE_PRIMITIVES["Arr"]
        and len(hint.arguments) == 2
    ):
        return hint.arguments[0]
    return None


def data_nodes(value: Value) -> Iterator[Data]:
    """The nominal types that `value` is made of."""
    value = force(value)
    match value:
        case DataValue(node=node, env=env):
            yield node
            maker = node.maker
            while maker is not None:
                for param in maker.signature.params:
                    found = lookup_opt(env, param.name)
                    if found is not None:
                        yield from data_nodes(found)
                maker = maker.maker
        case PrimValue(arguments=arguments):
            for argument in arguments:
                yield from data_nodes(argument)
        case PiValue(node=node, env=env):
            inner, _, param_types = open_params(node.params, env)
            for pt in param_types:
                yield from data_nodes(pt)
            yield from data_nodes(evaluate(node.result, inner))
        case MakeValue(type=type_, fields=fields):
            yield from data_nodes(type_)
            for item in fields:
                yield from data_nodes(item)
        case _:
            pass
