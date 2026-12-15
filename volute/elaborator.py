"""Elaborate a parsed program into checked core (`ast.Program -> core.Program`).

Every binding is checked once, against its binders as unknowns. A type is an
expression like any other, so checking evaluates: `core.evaluate` runs the
types and the arguments they mention. What a type mentions is static: each
copy of the function knows its value, and `core.Name.is_static` records it.
A comparison of two types that is stuck on such a value is left in the term
as a `core.Same`, which each copy asks again.
"""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Literal, cast

from . import ast, core, vocab
from .core import Verdict
from .excepts import InternalError, UserError
from .source import Loc

__all__ = ["elaborate"]


#
# Public API
#


def elaborate(program: ast.Program, entry: str) -> core.Program:
    """Check every binding of every module, and name the one that `entry` is."""
    elaborator = Elaborator(program)
    elaborator.declare_modules()
    elaborator.synthesize_instances()
    for item in list(elaborator.items.values()):
        elaborator.type_of(item.definition, item.definition.loc)
    for item in elaborator.anonymous:
        elaborator.check_orphan(item)
    return core.Program(elaborator.entry(entry), program.config)


#
# Modules, items and scopes
#


@dataclass(eq=False)
class Module:
    name: str
    file: ast.File
    # What a name means here: this module's bindings, then what it imports,
    # then the prelude. A module imported whole is here under its last name.
    visible: dict[str, core.Definition | Module] = field(default_factory=dict)
    own: dict[str, core.Definition] = field(default_factory=dict)
    named_instances: list[core.Definition] = field(default_factory=list)


@dataclass(eq=False)
class Item:
    """A top-level binding on its way to being checked. `observed` says that
    its type was read while it was running, which fixes that type."""

    definition: core.Definition
    module: Module
    syntax: ast.Binding | None
    state: Literal["new", "running", "done"] = "new"
    observed: bool = False


@dataclass(frozen=True)
class Local:
    text: str
    name: core.Name
    type: core.Value
    is_instance: bool = False
    is_context: bool = False
    term: core.Term | None = None
    # A function in a block that calls itself, with no result type written.
    is_untyped_self: bool = False


type Scope = tuple[Local, Scope] | None


@dataclass(frozen=True)
class PendingLookup:
    meta: core.Meta
    needed: core.Value
    ctx_param: core.Name
    ctx_type: core.Term
    ctx_env: core.Env
    loc: Loc


@dataclass(frozen=True)
class PendingCoercion:
    meta: core.Meta
    term: core.Term
    actual: core.PiValue
    expected: core.PiValue
    ctx: Context
    loc: Loc


@dataclass
class ContextAccum:
    """An open context meta `?E` accumulating capabilities from callbacks."""

    meta: core.Meta
    items: list[core.Value] = field(default_factory=list)
    coercions: list[PendingCoercion] = field(default_factory=list)
    lookups: list[PendingLookup] = field(default_factory=list)
    finalized: bool = False


@dataclass(frozen=True)
class OpenContext:
    accum: ContextAccum
    outer_ctx: Context
    ctx_param: core.Name
    ctx_type: core.Term
    ctx_env: core.Env


@dataclass(frozen=True)
class Context:
    module: Module
    # What a function or a type written here is called.
    name: str
    scope: Scope = None
    env: core.Env = None
    open_context: OpenContext | None = None

    def bind(self, local: Local, value: core.Value | core.Thunk) -> Context:
        return replace(
            self,
            scope=(local, self.scope),
            env=core.bind(self.env, local.name, value),
        )

    def bind_scope(self, local: Local) -> Context:
        return replace(self, scope=(local, self.scope))

    def without_local_implicits(self) -> Context:
        """Scope for a nested `lambda`: keep ordinary locals, drop local `impl`s
        and `{...}` context bindings so effects can never be captured."""
        kept: list[Local] = []
        scope = self.scope
        while scope is not None:
            if not scope[0].is_instance and not scope[0].is_context:
                kept.append(scope[0])
            scope = scope[1]
        rebuilt: Scope = None
        for local in reversed(kept):
            rebuilt = (local, rebuilt)
        return replace(self, scope=rebuilt, open_context=None)

    def find(self, text: str) -> Local | None:
        scope = self.scope
        while scope is not None:
            if scope[0].text == text:
                return scope[0]
            scope = scope[1]
        return None

    def instances(self) -> Iterator[Local]:
        scope = self.scope
        while scope is not None:
            if scope[0].is_instance:
                yield scope[0]
            scope = scope[1]


@dataclass(frozen=True)
class ParamBinder:
    """A parameter. `owner` is the binding whose header it is in, if any."""

    owner: Item | None


@dataclass(frozen=True)
class ContextBinder:
    """A context parameter containing `IO`, whose `IO` leaf cannot be demanded static."""


@dataclass(frozen=True)
class LetBinder:
    value: core.Term


@dataclass(frozen=True)
class ArmBinder:
    scrutinee: core.Term


type Binder = ParamBinder | ContextBinder | LetBinder | ArmBinder

type Wrap = Callable[[core.Term], core.Term]


@dataclass(frozen=True)
class Goal:
    """An instance that search owes: `meta` stands for it until it is found."""

    meta: core.Meta
    type: core.Value
    is_static: bool = False


@dataclass(frozen=True)
class Deferred:
    """An argument checked after the others, which settle its type: a
    number (rank 0), then a function with a parameter of unwritten type.
    Its term goes in `terms[slot]`."""

    terms: list[core.Term | None]
    slot: int
    argument: ast.ExprNode
    type: core.Value
    rank: int


@dataclass(frozen=True)
class Expected:
    """The type an expression is expected to have: one it must have, where
    it is checked against it, or one it is only likely to have."""

    type: core.Value
    is_required: bool = False


@dataclass
class Pending:
    """What a call has yet to infer: the square arguments nothing has said
    yet, the instances search owes, and the arguments that wait for those."""

    ctx: Context
    loc: Loc
    holes: list[core.Meta] = field(default_factory=list)
    goals: list[Goal] = field(default_factory=list)
    deferred: list[Deferred] = field(default_factory=list)
    accums: list[ContextAccum] = field(default_factory=list)


@dataclass(frozen=True)
class Candidate:
    """A value offered to search, and the path of `impl` fields into it."""

    term: core.Term
    type: core.Value
    path: tuple[int, ...]


#
# The elaborator
#


type Mark = tuple[int, int]
type Snapshot = tuple[
    list[tuple[core.Meta, core.Value | None, core.Term | None]],
    list[tuple[ContextAccum, PendingLookup]],
]


@dataclass
class Elaborator:
    program: ast.Program
    modules: dict[str, Module] = field(default_factory=dict)
    items: dict[core.Definition, Item] = field(default_factory=dict)
    anonymous: list[Item] = field(default_factory=list)
    # Anonymous instances by the typeclass they are of, once their type is known.
    offers: dict[core.Data, list[Candidate]] = field(default_factory=dict)
    unindexed: list[Item] = field(default_factory=list)
    binders: dict[core.Name, Binder] = field(default_factory=dict)
    trail: list[core.Meta] = field(default_factory=list)
    open_trail: list[tuple[ContextAccum, bool, PendingLookup]] = field(
        default_factory=list
    )
    accums: dict[core.Meta, ContextAccum] = field(default_factory=dict)

    #
    # Declarations
    #

    def declare_modules(self) -> None:
        for name, file in self.program.modules.items():
            self.modules[name] = Module(name, file)
        for module in self.modules.values():
            self.declare_bindings(module)
        prelude = self.modules["prelude"]
        for module in self.modules.values():
            if not is_stdlib_module(module.name):
                module.visible.update(self.exports(prelude))
            imported_names: set[str] = set()
            for group in module.file.imports:
                imported = self.modules[group.module]
                if group.names is None:
                    self.declare_import(
                        module, group, last_name(group.module), imported, imported_names
                    )
                for name in group.names or ():
                    found = self.exported(imported, name, group.loc, 0)
                    self.declare_import(module, group, name, found, imported_names)
            module.visible.update(module.own)
            module.named_instances = [
                definition
                for definition in module.visible.values()
                if isinstance(definition, core.Definition)
                and (syntax := self.items[definition].syntax) is not None
                and syntax.is_impl
            ]

    def declare_bindings(self, module: Module) -> None:
        for index, binding in enumerate(module.file.bindings):
            definition = core.Definition(
                binding.name or f"impl#{index}", module.name, binding.loc
            )
            item = Item(definition, module, binding)
            self.items[definition] = item
            if binding.name is None:
                self.anonymous.append(item)
                self.unindexed.append(item)
                continue
            if binding.name in module.own or binding.name in core.TYPE_PRIMITIVES:
                raise UserError(
                    binding.loc, "duplicate-name", f"{binding.name} is already bound"
                )
            module.own[binding.name] = definition

    def declare_import(
        self,
        module: Module,
        group: ast.Import,
        name: str,
        found: core.Definition | Module,
        imported_names: set[str],
    ) -> None:
        if name in module.own:
            raise UserError(
                group.loc, "duplicate-name", f"{name} is bound here and imported"
            )
        if name in core.TYPE_PRIMITIVES:
            raise UserError(
                group.loc, "duplicate-name", f"{name} is a builtin type name"
            )
        if name in imported_names:
            raise UserError(
                group.loc, "duplicate-name", f"{name} is imported more than once"
            )
        imported_names.add(name)
        module.visible[name] = found

    def exports(self, module: Module) -> dict[str, core.Definition | Module]:
        export = module.file.export
        if export is None:
            return {}
        return {
            name: self.exported(module, name, export.loc, 0) for name in export.names
        }

    def exported(
        self, module: Module, name: str, loc: Loc, depth: int
    ) -> core.Definition | Module:
        export = module.file.export
        if export is None or name not in export.names or depth > len(self.modules):
            raise UserError(
                loc, "missing-symbol", f"module {module.name} does not export {name}"
            )
        if name in module.own:
            return module.own[name]
        for group in module.file.imports:
            imported = self.modules[group.module]
            if group.names is None and last_name(group.module) == name:
                return imported
            if name in (group.names or ()):
                return self.exported(imported, name, group.loc, depth + 1)
        raise UserError(
            export.loc, "missing-symbol", f"module {module.name} has no {name}"
        )

    def prelude_definition(self, name: str) -> core.Definition:
        """A binding that the compiler knows by name. `text.join` is one of
        the prelude module `text`."""
        module = self.modules["prelude"]
        *path, last = name.split(".")
        for step in path:
            found = module.visible[step]
            assert isinstance(found, Module)
            module = found
        definition = module.visible[last]
        assert isinstance(definition, core.Definition)
        return definition

    def entry(self, name: str) -> core.Definition:
        module = self.modules[self.program.entry]
        definition = module.own.get(name)
        if definition is None:
            raise UserError(
                module.file.loc, "invalid-entry", f"the program has no `{name}`"
            )
        type_ = core.force(self.type_of(definition, definition.loc))
        if not isinstance(type_, core.PiValue) or not isinstance(
            definition.term, core.Lam
        ):
            raise UserError(
                definition.loc,
                "invalid-entry",
                f"`{name}` must be a function of no arguments (and at most `{{IO}}`)",
            )
        regular, ctx_param = core.split_params(type_.node.params)
        if regular or (
            ctx_param is not None
            and not core.is_io(
                self.run(
                    lambda: core.evaluate(ctx_param.type, type_.env), definition.loc
                )
            )
        ):
            raise UserError(
                definition.loc,
                "invalid-entry",
                f"`{name}` must be a function of no arguments (and at most `{{IO}}`)",
            )
        result = self.run(
            lambda: core.evaluate(type_.node.result, type_.env), definition.loc
        )
        if self.run(lambda: core.is_static_only(result), definition.loc):
            raise UserError(
                definition.loc,
                "invalid-entry",
                f"`{name}` cannot return a compile-time-only type ({core.describe(result)})",
            )
        return definition

    #
    # Bindings
    #

    def type_of(self, definition: core.Definition, loc: Loc) -> core.Value:
        """The type of a binding, which is checked on first use. Inside its
        own definition, that is the type its first line promises."""
        item = self.items[definition]
        if item.state == "new":
            self.settled(lambda: self.check_item(item))
        elif item.state == "running":
            item.observed = True
            if definition.type is None:
                definition.type = self.settled(lambda: self.promised_type(item, loc))
        assert definition.type is not None
        return definition.type

    def settled[T](self, check: Callable[[], T]) -> T:
        """Run a check whose inferences stand whatever comes of the search
        that asked for it: a search undoes what it inferred for an instance
        it then does not take, and only that."""
        trail, self.trail = self.trail, []
        open_trail, self.open_trail = self.open_trail, []
        try:
            return check()
        finally:
            self.trail = trail
            self.open_trail = open_trail

    def check_item(self, item: Item) -> None:
        syntax = item.syntax
        assert syntax is not None
        item.state = "running"
        definition = item.definition
        ctx = Context(item.module, definition.name)
        value = syntax.value

        def checked() -> tuple[core.Term, core.Value]:
            if isinstance(value, ast.LambdaExpr):
                return self.function(
                    value, ctx, None, item, is_impl_provider=syntax.is_impl
                )
            if syntax.is_impl and isinstance(value, ast.ConstructionExpr):
                type_term, data, case = self.constructed(value.type, ctx)
                return self.make(
                    type_term,
                    data,
                    case,
                    value.fields,
                    ctx,
                    value.loc,
                    is_impl_provider=True,
                )
            return self.infer(value, ctx)

        term, type_ = self.run(checked, value.loc)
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
                f" {core.describe(definition.type)}, but its definition has"
                f" type {core.describe(type_)}",
            )
        definition.term, definition.type = term, type_
        item.state = "done"

    def promised_type(self, item: Item, loc: Loc) -> core.Value:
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

    def predict(self, expr: ast.ExprNode, ctx: Context) -> core.Value | None:
        """The type that `expr` has by its form alone: a function with its
        result type stated, a type, or a construction, which names its type."""
        match expr:
            case (
                ast.StructExpr()
                | ast.EnumExpr()
                | ast.ExternStructExpr()
                | ast.PiExpr()
            ):
                return core.TYPE
            case ast.ConstructionExpr():
                _, data, _ = self.constructed(expr.type, ctx)
                return data
            case ast.LambdaExpr():
                params, inner, _, _ = self.header(
                    expr.square, expr.round, expr.curly, ctx, None, None, expr.loc
                )
                if expr.result is not None:
                    result = self.check(expr.result, core.TYPE, inner)
                    predicted = self.evaluate(result, inner, expr.result.loc)
                else:
                    predicted = self.predict(expr.body, inner)
                    if predicted is None:
                        return None
                    result = core.quote(predicted)
                signature = self.signature(expr, params, result, predicted, inner)
                return core.PiValue(signature, ctx.env)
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
        offered = self.offered(type_, item.syntax, item.definition.loc)
        if not offered:
            raise UserError(
                item.definition.loc,
                "orphan-impl",
                f"an anonymous `impl` must be a struct instance, not {core.describe(type_)}",
            )
        for head, _path, made in offered:
            arguments = [
                found
                for p in (head.maker.signature.params if head.maker is not None else ())
                if (found := core.lookup_opt(made.env, p.name)) is not None
            ]
            if head.module == local or any(
                node.module == local for a in arguments for node in data_nodes(a)
            ):
                continue
            raise UserError(
                item.definition.loc,
                "orphan-impl",
                f"an instance of {core.describe(made)} is written in the module"
                " of its typeclass or of a type it is for; give it a name to"
                " offer it only where that name is in scope",
            )

    def synthesize_instances(self) -> None:
        """The operator typeclasses' instances for numbers and `bool`."""
        prelude = self.modules["prelude"]

        def offer(
            class_name: str, arguments: list[str], fields: dict[str, core.Term]
        ) -> core.Definition:
            class_definition = self.prelude_definition(class_name)
            self.type_of(class_definition, class_definition.loc)
            type_term = core.App(
                core.Def(class_definition),
                tuple(core.Prim(core.TYPE_PRIMITIVES[a]) for a in arguments),
            )
            type_ = core.evaluate(type_term, None)
            assert isinstance(type_, core.DataValue)
            definition = core.Definition(
                f"{class_name}({', '.join(arguments)})", "prelude", prelude.file.loc
            )
            definition.type = type_
            definition.term = core.Make(
                type_term,
                0,
                tuple(fields[decl.text] for decl in type_.node.cases[0].fields),
            )
            item = Item(definition, prelude, None, "done")
            self.items[definition] = item
            self.anonymous.append(item)
            self.unindexed.append(item)
            return definition

        for scalar in core.SCALARS.values():
            for binary, (class_name, field_name) in vocab.BINARY_CLASSES.items():
                result = vocab.binary_result(binary, scalar)
                if result is not None:
                    operator = core.Prim(core.binary_primitive(binary, scalar))
                    offer(class_name, [scalar, scalar, result], {field_name: operator})
            for unary, (class_name, field_name) in vocab.UNARY_CLASSES.items():
                if vocab.unary_result(unary, scalar) is not None:
                    operator = core.Prim(core.unary_primitive(unary, scalar))
                    offer(class_name, [scalar, scalar], {field_name: operator})
            equal = offer(
                "Eq", [scalar], {"eq": core.Prim(core.binary_primitive("==", scalar))}
            )
            if vocab.binary_result("<", scalar) is not None:
                less = core.Prim(core.binary_primitive("<", scalar))
                offer("Ord", [scalar], {"eq": core.Def(equal), "lt": less})

    #
    # Expressions
    #

    def check(
        self, expr: ast.ExprNode, expected: core.Value, ctx: Context
    ) -> core.Term:
        """The term for `expr`, which must have the type `expected`."""
        if isinstance(expr, ast.NameExpr | ast.FieldExpr):
            term, actual = self.value_ref(expr, ctx)
            term, actual = self.as_value(expr, term, actual, expected, ctx)
        else:
            term, actual = self.infer(expr, ctx, Expected(expected, True))
            term, actual = self.as_value(expr, term, actual, expected, ctx)
        return self.expect(term, actual, expected, ctx, expr.loc)

    def value_ref(
        self, expr: ast.NameExpr | ast.FieldExpr, ctx: Context
    ) -> tuple[core.Term, core.Value]:
        """A name or field used in value position: keeps square packs open for
        `as_value`, while lifting second-class context fields to functions."""
        if isinstance(expr, ast.NameExpr):
            return self.name(expr, ctx, None, apply_square=False, as_callee=False)
        module = self.module_named(expr.receiver, ctx)
        if module is not None:
            found = self.exported(module, expr.member, expr.loc, 0)
            if isinstance(found, core.Definition):
                return core.Def(found), self.type_of(found, expr.loc)
        return self.field(expr, ctx, None, as_callee=False)

    def as_value(
        self,
        expr: ast.ExprNode,
        term: core.Term,
        actual: core.Value,
        expected: core.Value,
        ctx: Context,
    ) -> tuple[core.Term, core.Value]:
        """A function where a value is expected. One with only a square pack
        is applied. One with both packs has its square pack inferred from the
        function type expected (unless `expected` itself has a square pack)."""
        actual, expected = core.force(actual), core.force(expected)
        while isinstance(actual, core.PiValue) and not actual.node.has_round_pack:
            if isinstance(expected, core.PiValue) and not expected.node.has_round_pack:
                return term, actual
            required = Expected(expected, True)
            term, actual = self.apply_function(
                term, actual, (), ctx, expr.loc, required
            )
            actual = core.force(actual)
        if not isinstance(actual, core.PiValue) or not any(
            p.is_square for p in actual.node.params
        ):
            return term, actual
        if not isinstance(expected, core.PiValue) or any(
            p.is_square for p in expected.node.params
        ):
            return term, actual
        env = actual.env
        holes: list[core.Meta] = []
        for param in actual.node.params:
            if not param.is_square:
                break
            param_type = self.run(
                lambda param=param, env=env: core.evaluate(param.type, env), expr.loc
            )
            meta = core.Meta(param.name.text, param_type)
            holes.append(meta)
            env = core.bind(env, param.name, core.MetaValue(meta))
        rest_params = actual.node.params[len(holes) :]
        rest = replace(actual.node, params=rest_params)
        waiting = core.PiValue(rest, env)
        self.unify_function_non_context(waiting, expected, expr.loc)
        for hole in holes:
            if hole.term is None:
                raise UserError(
                    expr.loc, "cannot-infer", f"nothing here says what {hole.text} is"
                )
        square_terms = tuple(core.MetaTerm(h) for h in holes)
        if is_builtin(term):
            return core.App(term, square_terms, expr.loc), waiting
        # Evaluate `term` once outside the eta-wrapper so receiver side effects
        # (e.g. `get_dict().poly_method`) do not re-run on every call.
        fn_name = core.Name("$fn")
        self.binders[fn_name] = LetBinder(term)
        inner_env = env
        round_names: list[core.Name] = []
        lam_params: list[core.Param] = []
        for index, param in enumerate(rest_params):
            pt = self.run(
                lambda param=param, inner_env=inner_env: core.evaluate(
                    param.type, inner_env
                ),
                expr.loc,
            )
            rname = core.Name(f"$e{index}", is_static=param.name.is_static)
            round_names.append(rname)
            lam_params.append(core.Param(rname, core.quote(pt), False, param.is_impl))
            inner_env = core.bind(
                inner_env,
                param.name,
                core.NVar(rname, pending=not core.is_type_former(pt)),
            )
        res_type = self.run(
            lambda: core.evaluate(actual.node.result, inner_env), expr.loc
        )
        sig = core.Pi(tuple(lam_params), core.quote(res_type))
        call_args = (*square_terms, *(core.Var(n) for n in round_names))
        if isinstance(term, core.Var | core.Def):
            direct_body = core.App(term, call_args, expr.loc)
            return core.Lam(sig, direct_body, f"{ctx.name}.lambda", expr.loc), waiting
        body = core.App(core.Var(fn_name), call_args, expr.loc)
        eta = core.Lam(sig, body, f"{ctx.name}.lambda", expr.loc)
        return core.Let(fn_name, term, eta), waiting

    def infer(
        self, expr: ast.ExprNode, ctx: Context, expected: Expected | None = None
    ) -> tuple[core.Term, core.Value]:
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
                return self.function_type(expr, ctx)
            case ast.CallExpr():
                return self.call(expr, ctx, expected)
            case ast.FieldExpr():
                return self.field(expr, ctx, expected)
            case ast.IndexExpr():
                return self.index(expr, ctx)
            case ast.ConstructionExpr():
                type_term, data, case = self.constructed(expr.type, ctx)
                return self.make(type_term, data, case, expr.fields, ctx, expr.loc)
            case ast.StructExpr():
                fields = self.field_decls(expr.fields, ctx)
                return self.data("struct", (core.Case(ctx.name, fields),), expr, ctx)
            case ast.EnumExpr():
                cases = tuple(
                    core.Case(case.name, self.field_decls(case.fields, ctx))
                    for case in expr.cases
                )
                require_distinct(((c.name, c.loc) for c in expr.cases), "case")
                return self.data("enum", cases, expr, ctx)
            case ast.ExternStructExpr():
                return self.data("extern", (), expr, ctx)
            case ast.ExternExpr():
                return self.extern(expr, ctx)
            case ast.IfExpr():
                return self.conditional(expr, ctx, expected)
            case ast.MatchExpr():
                return Matcher(self, expr, expected).compile(ctx)
            case ast.LetExpr():
                name, value, inner = self.let_value(expr, ctx)
                body, type_ = self.infer(expr.body, inner, expected)
                return core.Let(name, value, body), type_
            case ast.ArrayExpr():
                return self.array(expr, ctx, hint)
            case ast.UnaryExpr():
                return self.unary(expr, ctx, likely(hint))
            case ast.BinaryExpr():
                return self.binary(expr, ctx, likely(hint))
            case ast.AwaitExpr():
                return self.await_(expr, ctx)
            case ast.FmtExpr():
                return self.fmt(expr, ctx)
            case ast.IncludeStrExpr():
                assert expr.text is not None
                return self.literal(expr.text, None, expr.loc)
            case ast.IncludeBytesExpr():
                assert expr.data is not None
                return core.Lit(expr.data, core.BYTES), BYTE_SPAN

    def literal(
        self, value: ast.LiteralValue, hint: core.Value | None, loc: Loc
    ) -> tuple[core.Term, core.Value]:
        scalar = core.scalar_name(hint) if hint is not None else None
        match value:
            case None:
                return core.Lit(None, "unit"), core.UNIT
            case bool():
                return core.Lit(value, "bool"), core.BOOL
            case str():
                text = self.prelude_definition("Text")
                bytes_ = core.Lit(value.encode("utf-8"), core.BYTES)
                return core.Make(core.Def(text), 0, (bytes_,)), self.value_of(text, loc)
            case float():
                float_type = scalar if scalar == "f32" else "f64"
                if not vocab.float_fits(value, float_type):
                    raise UserError(
                        loc,
                        "literal-out-of-range",
                        f"this literal is too large for a {float_type}",
                    )
                rounded = core.round_float(value, float_type)
                return core.Lit(rounded, float_type), core.builtin_type(float_type)
            case int():
                int_type = (
                    scalar if scalar is not None and scalar in vocab.INTEGERS else "i32"
                )
                if not vocab.literal_fits(value, int_type):
                    raise UserError(
                        loc, "literal-out-of-range", f"{value} is not a {int_type}"
                    )
                return core.Lit(value, int_type), core.builtin_type(int_type)

    def name(
        self,
        expr: ast.NameExpr,
        ctx: Context,
        expected: Expected | None,
        *,
        apply_square: bool,
        as_callee: bool = False,
    ) -> tuple[core.Term, core.Value]:
        term: core.Term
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
            if isinstance(found, core.TypeFormer):
                term, type_ = core.Prim(found), core.primitive_type(found)
            else:
                term, type_ = core.Def(found), self.type_of(found, expr.loc)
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
    ) -> tuple[core.Term, core.Value] | None:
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
            return core.Var(local.name), local.type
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
                        types = ", ".join(core.describe(m[0]) for m in matches)
                        raise UserError(
                            loc,
                            "ambiguous-field",
                            f"`{text}` is ambiguous across implicits ({types});"
                            " name one of the context parameters to disambiguate",
                        )
                    owner_type, recv, idx, ftype = matches[0]
                    return self.lift_context_field(
                        owner_type, recv, idx, ftype, ctx, loc, as_callee=as_callee
                    )
                continue
            scope = scope[1]
        if ctx.open_context is not None:
            peeked = self.peek_open_context_field(text, ctx.open_context, loc)
            if peeked is not None:
                owner_type, recv, idx, ftype = peeked
                return self.lift_context_field(
                    owner_type, recv, idx, ftype, ctx, loc, as_callee=as_callee
                )
        return None

    def collect_context_pack(
        self, scope: Scope
    ) -> tuple[list[tuple[core.Term, core.Value]], Scope]:
        """Gather unpacked `(term, type)` entries for one `{...}` pack or local
        `impl` binding, returning the remaining outer scope."""
        assert scope is not None
        pack_name = scope[0].name
        entries: list[tuple[core.Term, core.Value]] = []
        while scope is not None and scope[0].name is pack_name:
            part = scope[0]
            if part.is_instance:
                owner_term = part.term or core.Var(part.name)
                entries.extend(self.unpack_context(owner_term, part.type))
            scope = scope[1]
        return entries, scope

    def peek_open_context_field(
        self, text: str, open_ctx: OpenContext, loc: Loc
    ) -> tuple[core.Value, core.Term, int, core.Value] | None:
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
                    recv = self.record_open_lookup(open_ctx, owner_type, loc)
                    return owner_type, recv, idx, ftype
                if len(matches) > 1:
                    return None
                continue
            scope = scope[1]
        return None

    def context_field_matches(
        self,
        term: core.Term,
        type_: core.Value,
        member: str,
        loc: Loc,
        *,
        skip_impl_fields: bool = False,
    ) -> list[tuple[core.Value, core.Term, int, core.Value]]:
        """Fields named `member` offered by a context binding (unfolding `And`
        right-first, deduplicating identical capability types)."""
        return self.context_entries_field_matches(
            self.unpack_context(term, type_),
            member,
            loc,
            skip_impl_fields=skip_impl_fields,
        )

    def context_entries_field_matches(
        self,
        entries: list[tuple[core.Term, core.Value]],
        member: str,
        loc: Loc,
        *,
        skip_impl_fields: bool = False,
    ) -> list[tuple[core.Value, core.Term, int, core.Value]]:
        found: list[tuple[core.Value, core.Term, int, core.Value]] = []
        seen_types: list[core.Value] = []
        for entry_term, entry_type in entries:
            entry_type = core.force(entry_type)
            if any(
                core.unify(entry_type, prev) is Verdict.EQUAL for prev in seen_types
            ):
                continue
            seen_types.append(entry_type)
            direct = self.struct_field(
                entry_term,
                entry_type,
                member,
                loc,
                skip_impl_fields=skip_impl_fields,
            )
            if direct is not None:
                found.append((entry_type, entry_term, direct[0], direct[1]))
                continue
            if isinstance(entry_type, core.DataValue):
                for _, path, made in self.offered(entry_type, None, loc):
                    if not path:
                        continue
                    sub_term = entry_term
                    for step in path:
                        sub_term = core.Project(sub_term, step)
                    sub = self.struct_field(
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

    def struct_field(
        self,
        receiver: core.Term,
        type_: core.Value,
        member: str,
        loc: Loc,
        *,
        skip_impl_fields: bool = False,
    ) -> tuple[int, core.Value] | None:
        type_ = core.force(type_)
        if not isinstance(type_, core.DataValue) or type_.node.kind != "struct":
            return None
        env = type_.env
        for index, decl in enumerate(type_.node.cases[0].fields):
            if decl.text == member and not (skip_impl_fields and decl.is_impl):
                field_type = self.run(
                    lambda decl=decl, env=env: core.evaluate(decl.type, env), loc
                )
                return index, field_type
            env = core.bind(
                env,
                decl.name,
                core.NVar(decl.name, pending=True),
            )
        return None

    def lift_context_field(
        self,
        owner_type: core.Value,
        owner_term: core.Term,
        field_index: int,
        field_type: core.Value,
        ctx: Context,
        loc: Loc,
        *,
        as_callee: bool,
    ) -> tuple[core.Term, core.Value]:
        """Use a field of a second-class context binding. A direct call uses
        `Project(owner_term, field_index)`. A function field taken as a value
        keeps `{owner_type}` in its type so the handler cannot escape."""
        if as_callee:
            return core.Project(owner_term, field_index), field_type
        forced = core.force(field_type)
        if isinstance(forced, core.PiValue):
            return self.eta_lift_operation(owner_type, field_index, forced, ctx, loc)
        if contains_function(forced):
            raise UserError(
                loc,
                "context-escape",
                f"cannot take a function-bearing field of `{core.describe(owner_type)}`"
                " as a first-class value",
            )
        return core.Project(owner_term, field_index), field_type

    def eta_lift_operation(
        self,
        owner_type: core.Value,
        field_index: int,
        field_pi: core.PiValue,
        ctx: Context,
        loc: Loc,
    ) -> tuple[core.Term, core.Value]:
        """Turn `log.write : Pi (s: Text) unit` (from `log: Log`) into
        `lambda (s: Text) {$c: Log} => $c.write(s)` of type `Pi (s: Text) {Log} unit`."""
        regular, inner_impl = core.split_params(field_pi.node.params)
        env = field_pi.env
        lam_params: list[core.Param] = []
        call_args: list[core.Term] = []
        for param in regular:
            pt = self.run(
                lambda param=param, env=env: core.evaluate(param.type, env), loc
            )
            pname = core.Name(param.name.text, is_static=param.name.is_static)
            lam_params.append(core.Param(pname, core.quote(pt), param.is_square, False))
            call_args.append(core.Var(pname))
            env = core.bind(
                env, param.name, core.NVar(pname, pending=not core.is_type_former(pt))
            )
        if inner_impl is not None:
            inner_ctx_type = self.run(lambda: core.evaluate(inner_impl.type, env), loc)
            lifted_ctx = core.and_type(inner_ctx_type, owner_type)
            ctx_name = core.Name("$ctx")
            lam_params.append(core.Param(ctx_name, core.quote(lifted_ctx), False, True))
            if core.is_and(lifted_ctx):
                lt, rt = core.quote(inner_ctx_type), core.quote(owner_type)
                owner_proj: core.Term = core.Split(lt, rt, core.Var(ctx_name), 1)
                inner_proj: core.Term = core.Split(lt, rt, core.Var(ctx_name), 0)
            else:
                owner_proj = core.Var(ctx_name)
                inner_proj = core.Lit(None, "unit")
            call_args.append(inner_proj)
            env = core.bind(env, inner_impl.name, core.NVar(core.Name("$inner")))
        else:
            ctx_name = core.Name("$ctx")
            lam_params.append(core.Param(ctx_name, core.quote(owner_type), False, True))
            owner_proj = core.Var(ctx_name)
        res_type = self.run(lambda: core.evaluate(field_pi.node.result, env), loc)
        sig = core.Pi(
            tuple(lam_params), core.quote(res_type), field_pi.node.has_round_pack
        )
        body = core.App(core.Project(owner_proj, field_index), tuple(call_args), loc)
        return core.Lam(sig, body, f"{ctx.name}.op", loc), core.PiValue(sig, ctx.env)

    def resolve(
        self, text: str, module: Module, loc: Loc
    ) -> core.Definition | core.TypeFormer | Module:
        found = module.visible.get(text) or core.TYPE_PRIMITIVES.get(text)
        if found is None:
            raise UserError(loc, "missing-symbol", f"nothing is named {text} here")
        return found

    def apply_square(
        self,
        term: core.Term,
        type_: core.Value,
        ctx: Context,
        loc: Loc,
        expected: Expected | None,
    ) -> tuple[core.Term, core.Value]:
        """A function with only a square pack is applied where it is named."""
        type_ = core.force(type_)
        while isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
            term, type_ = self.apply_function(term, type_, (), ctx, loc, expected)
            type_ = core.force(type_)
        return term, type_

    def value_of(self, definition: core.Definition, loc: Loc) -> core.Value:
        self.type_of(definition, loc)
        return self.run(lambda: core.definition_value(definition), loc)

    #
    # Functions and function types
    #

    def function(
        self,
        expr: ast.LambdaExpr,
        ctx: Context,
        hint: core.Value | None,
        owner: Item | None,
        *,
        inherit_context: bool = False,
        is_impl_provider: bool = False,
    ) -> tuple[core.Term, core.Value]:
        expected = fitting_function_type(expr, hint)
        if expected is None and hint is not None:
            require_written_types(expr, hint)
        self_name = None
        if expr.self_name is not None:
            ctx, self_name = self.with_self(expr, expr.self_name, ctx)
        base_ctx = ctx if inherit_context else ctx.without_local_implicits()
        params, inner, expected_env, wrap = self.header(
            expr.square,
            expr.round,
            expr.curly,
            base_ctx,
            expected,
            owner,
            expr.loc,
            outer_ctx=ctx if expr.curly is None else None,
        )
        if not isinstance(
            expr.body,
            ast.LambdaExpr | ast.StructExpr | ast.EnumExpr | ast.ExternStructExpr,
        ):
            # A function written inside this one's body is named after it.
            inner = replace(inner, name=f"{ctx.name}.lambda")
        has_round_pack = expr.round is not None
        result: core.Value | None = None
        result_term: core.Term | None = None
        if expr.result is not None:
            result_term = self.check(expr.result, core.TYPE, inner)
            result = self.evaluate(result_term, inner, expr.result.loc)
        elif expected is not None:
            promised = expected.node.result
            result = self.run(lambda: core.evaluate(promised, expected_env), expr.loc)
            result_term = core.quote(result)
        if result is not None and result_term is not None:
            signature = self.signature(expr, params, result_term, result, inner)
            if owner is not None:
                owner.definition.type = core.PiValue(signature, ctx.env)
            if isinstance(expr.body, ast.LambdaExpr):
                body_term, body_type = self.function(
                    expr.body,
                    inner,
                    result,
                    owner,
                    inherit_context=not has_round_pack,
                    is_impl_provider=is_impl_provider,
                )
                body = self.expect(body_term, body_type, result, inner, expr.body.loc)
            elif is_impl_provider and isinstance(expr.body, ast.ConstructionExpr):
                type_term, data, case = self.constructed(expr.body.type, inner)
                body_term, body_type = self.make(
                    type_term,
                    data,
                    case,
                    expr.body.fields,
                    inner,
                    expr.body.loc,
                    is_impl_provider=True,
                )
                body = self.expect(body_term, body_type, result, inner, expr.body.loc)
            else:
                body = self.check(expr.body, result, inner)
        else:
            if isinstance(expr.body, ast.LambdaExpr):
                body, result = self.function(
                    expr.body,
                    inner,
                    None,
                    owner,
                    inherit_context=not has_round_pack,
                    is_impl_provider=is_impl_provider,
                )
            elif is_impl_provider and isinstance(expr.body, ast.ConstructionExpr):
                type_term, data, case = self.constructed(expr.body.type, inner)
                body, result = self.make(
                    type_term,
                    data,
                    case,
                    expr.body.fields,
                    inner,
                    expr.body.loc,
                    is_impl_provider=True,
                )
            else:
                body, result = self.infer(expr.body, inner)
            signature = self.signature(expr, params, core.quote(result), result, inner)
        regular_core, ctx_core = core.split_params(params)
        if self.run(lambda: core.is_static_only(result), expr.body.loc):
            self.require_static(body, expr.body.loc)
        elif not has_round_pack:
            # Square-only functions with a curly pack may receive a run-time
            # instance, so only outer names and static-only results are forced
            # static here; types inside `body` still demand what they mention.
            allow: frozenset[core.Name] = (
                frozenset({ctx_core.name}) if ctx_core is not None else frozenset()
            )
            self.require_static(body, expr.body.loc, allow_runtime=allow)
        check_used_params(
            (*expr.square, *(expr.round or ())),
            regular_core,
            signature.result,
            body,
            ctx_core,
        )
        function = core.Lam(
            signature, wrap(body), ctx.name, expr.loc, self_name=self_name
        )
        if isinstance(body, core.Lam | core.Data) and body.maker is None:
            body.maker = function
        return function, core.PiValue(signature, ctx.env)

    def with_self(
        self, expr: ast.LambdaExpr, text: str, ctx: Context
    ) -> tuple[Context, core.Name]:
        """`ctx` with the name a function defined in a block calls itself by,
        of the type its first line shows."""
        name = core.Name(text)
        predicted = self.predict(expr, ctx)
        local = (
            Local(text, name, predicted)
            if predicted is not None
            else Local(text, name, core.UNIT, is_untyped_self=True)
        )
        return ctx.bind(local, core.NVar(name)), name

    def function_type(
        self, expr: ast.PiExpr, ctx: Context
    ) -> tuple[core.Term, core.Value]:
        params, inner, _, _ = self.header(
            expr.square, expr.round, expr.curly or None, ctx, None, None, expr.loc
        )
        result = self.check(expr.result, core.TYPE, inner)
        result_type = self.evaluate(result, inner, expr.result.loc)
        return self.signature(expr, params, result, result_type, inner), core.TYPE

    def signature(
        self,
        expr: ast.LambdaExpr | ast.PiExpr,
        params: tuple[core.Param, ...],
        result: core.Term,
        result_type: core.Value,
        inner: Context,
    ) -> core.Pi:
        """The function type that `expr` writes. A function whose result
        exists only while compiling, as a type does, runs then, as one with
        only a square pack does: it needs every argument then, and cannot
        require `IO`."""
        runs_while_compiling = expr.round is None
        if self.run(lambda: core.is_static_only(result_type), expr.loc):
            runs_while_compiling = True
            for param in params:
                param.name.is_static = True
        _, ctx_param = core.split_params(params)
        if ctx_param is not None:
            ctx_type = self.run(
                lambda: core.evaluate(ctx_param.type, inner.env), expr.loc
            )
            if runs_while_compiling and has_io(ctx_type):
                raise UserError(
                    expr.loc,
                    "signature-mismatch",
                    "a function that gives a type, or has only a square pack,"
                    " runs while compiling and cannot require `IO`",
                )
        return core.Pi(params, result, expr.round is not None)

    def header(
        self,
        square: tuple[ast.Param, ...],
        round_: tuple[ast.Param, ...] | None,
        curly: tuple[ast.Param, ...] | None,
        ctx: Context,
        expected: core.PiValue | None,
        owner: Item | None,
        loc: Loc,
        *,
        outer_ctx: Context | None = None,
    ) -> tuple[tuple[core.Param, ...], Context, core.Env, Wrap]:
        """The parameters of a function or function type, and the context
        of what follows them. A parameter's type is written, or is the one
        `expected` has for it."""
        all_params = [
            *((p, True) for p in square),
            *((p, False) for p in (round_ or ())),
        ]
        curly_names = [(p.name, p.loc) for p in (curly or ()) if p.name is not None]
        require_distinct(
            (
                *((p.name, p.loc) for p, _ in all_params if p.name is not None),
                *curly_names,
            ),
            "parameter",
        )
        built: list[core.Param] = []
        wraps: list[Wrap] = []
        expected_env = expected.env if expected is not None else None
        expected_regular, expected_impl = (
            core.split_params(expected.node.params)
            if expected is not None
            else ((), None)
        )
        for index, (param, is_square) in enumerate(all_params):
            hinted = expected_regular[index] if expected is not None else None
            hinted_type: core.Value | None = None
            if hinted is not None:
                promised = hinted.type
                env = expected_env
                hinted_type = self.run(
                    lambda promised=promised, env=env: core.evaluate(promised, env),
                    param.loc,
                )
            if param.type is not None:
                type_term = self.check(param.type, core.TYPE, ctx)
                type_ = self.evaluate(type_term, ctx, param.type.loc)
                if hinted_type is not None:
                    wraps.append(self.same(type_, hinted_type, param.loc))
            elif hinted_type is not None:
                type_, type_term = hinted_type, core.quote(hinted_type)
            else:
                raise UserError(
                    param.loc,
                    "missing-annotation",
                    f"the type of {param.name or 'this parameter'} is not known"
                    " here; write it",
                )
            text = param.name or "_"
            is_static_only = core.is_static_only(type_)
            name = core.Name(
                text,
                is_static=is_square
                or is_static_only
                or (hinted is not None and hinted.name.is_static),
            )
            self.binders[name] = ParamBinder(owner)
            variable = core.NVar(name, pending=not core.is_type_former(type_))
            ctx = ctx.bind(Local(text, name, type_), variable)
            if hinted is not None:
                expected_env = core.bind(expected_env, hinted.name, variable)
            built.append(core.Param(name, type_term, is_square, False))
        # Curly context pack (explicit `{...}` or inherited from expected `Pi`).
        if curly is not None:
            entries: list[tuple[ast.Param, core.Value]] = []
            for cparam in curly:
                assert cparam.type is not None
                ct_term = self.check(cparam.type, core.TYPE, ctx)
                ct_val = self.evaluate(ct_term, ctx, cparam.type.loc)
                if not core.is_unit(ct_val):
                    entries.append((cparam, ct_val))
            if entries:
                combined = entries[0][1]
                prefixes: list[core.Value] = [combined]
                for _, ev in entries[1:]:
                    combined = core.and_type(combined, ev)
                    prefixes.append(combined)
                ctx_name = core.Name("$ctx")
                self.binders[ctx_name] = (
                    ContextBinder() if has_io(combined) else ParamBinder(owner)
                )
                ctx_var = core.NVar(ctx_name, pending=True)
                ctx = replace(ctx, env=core.bind(ctx.env, ctx_name, ctx_var))
                if expected_impl is not None:
                    expected_env = core.bind(expected_env, expected_impl.name, ctx_var)
                # Build projection terms left-to-right for left-nested And(..., e_k).
                proj_terms: list[core.Term] = []
                cur_term: core.Term = core.Var(ctx_name)
                for idx in range(len(entries) - 1, 0, -1):
                    lt = core.quote(prefixes[idx - 1])
                    rt = core.quote(entries[idx][1])
                    proj_terms.append(core.Split(lt, rt, cur_term, 1))
                    cur_term = core.Split(lt, rt, cur_term, 0)
                proj_terms.append(cur_term)
                proj_terms.reverse()
                for (cparam, ev), pterm in zip(entries, proj_terms, strict=True):
                    text = cparam.name or "_"
                    ctx = ctx.bind_scope(
                        Local(
                            text,
                            ctx_name,
                            ev,
                            is_instance=True,
                            is_context=True,
                            term=pterm,
                        )
                    )
                built.append(core.Param(ctx_name, core.quote(combined), False, True))
        elif expected_impl is not None:
            promised_ctx = expected_impl.type
            env = expected_env
            inherited_type = self.run(
                lambda promised_ctx=promised_ctx, env=env: core.evaluate(
                    promised_ctx, env
                ),
                loc,
            )
            if not core.is_unit(inherited_type):
                ctx_name = core.Name("$ctx")
                self.binders[ctx_name] = (
                    ContextBinder() if has_io(inherited_type) else ParamBinder(owner)
                )
                ctx_var = core.NVar(ctx_name, pending=True)
                ctx_type_term = core.quote(inherited_type)
                ctx = ctx.bind(
                    Local(
                        "_",
                        ctx_name,
                        inherited_type,
                        is_instance=True,
                        is_context=True,
                    ),
                    ctx_var,
                )
                expected_env = core.bind(expected_env, expected_impl.name, ctx_var)
                open_meta = find_open_context_meta(inherited_type, self.accums)
                if open_meta is not None and outer_ctx is not None:
                    accum = self.accums[open_meta]
                    ctx = replace(
                        ctx,
                        open_context=OpenContext(
                            accum, outer_ctx, ctx_name, ctx_type_term, ctx.env
                        ),
                    )
                built.append(core.Param(ctx_name, ctx_type_term, False, True))
        return tuple(built), ctx, expected_env, compose(wraps)

    #
    # Calls
    #

    def call(
        self,
        expr: ast.CallExpr,
        ctx: Context,
        expected: Expected | None,
        *,
        apply_result: bool = True,
    ) -> tuple[core.Term, core.Value]:
        """A call. Where the function has only a square pack and gives a
        function, as `lambda (k: i32) => lambda [T: Type] {s: Scale(T, k)} => lambda (it: T) …`
        does once `k` is given, the call's arguments are what the square
        pack is inferred from."""
        callee = expr.function
        function, type_ = self.callee(callee, ctx)
        type_ = core.force(type_)
        pending = Pending(ctx, expr.loc)
        while isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
            terms, type_, _ = self.open_pack(type_, (), pending, False)
            function = core.App(function, as_terms(terms), callee.loc)
            type_ = core.force(type_)
        if isinstance(type_, core.PiValue):
            terms, result, _ = self.open_pack(type_, expr.arguments, pending, False)
            self.settle(pending, result, expected)
            called = core.App(function, as_terms(terms), expr.loc)
            if apply_result:
                return self.apply_square(called, result, ctx, expr.loc, expected)
            return called, result
        if self.unify(type_, core.TYPE, callee.loc) is Verdict.EQUAL:
            return self.conversion(function, expr, ctx)
        raise UserError(
            callee.loc, "type-mismatch", f"{core.describe(type_)} is not a function"
        )

    def callee(self, expr: ast.ExprNode, ctx: Context) -> tuple[core.Term, core.Value]:
        """The function of a call, whose square pack the call fills in."""
        if isinstance(expr, ast.NameExpr):
            return self.name(expr, ctx, None, apply_square=False, as_callee=True)
        if isinstance(expr, ast.CallExpr):
            return self.call(expr, ctx, None, apply_result=False)
        if isinstance(expr, ast.FieldExpr):
            module = self.module_named(expr.receiver, ctx)
            if module is not None:
                found = self.exported(module, expr.member, expr.loc, 0)
                if isinstance(found, core.Definition):
                    return core.Def(found), self.type_of(found, expr.loc)
            return self.field(expr, ctx, None, as_callee=True)
        return self.infer(expr, ctx)

    def conversion(
        self, type_term: core.Term, expr: ast.CallExpr, ctx: Context
    ) -> tuple[core.Term, core.Value]:
        """`i64(n)`: a number type applied to a number converts it."""
        target_type = self.evaluate(type_term, ctx, expr.function.loc)
        target = core.scalar_name(target_type)
        if target is None or target == "bool" or len(expr.arguments) != 1:
            raise UserError(
                expr.loc,
                "invalid-conversion",
                f"{core.describe(target_type)} is a type, not a function; only a"
                " number type converts the one number it is applied to",
            )
        (argument,) = expr.arguments
        operand, operand_type = self.infer(argument, ctx)
        source = core.scalar_name(operand_type)
        if source is None or source == "bool":
            raise UserError(
                argument.loc,
                "invalid-conversion",
                f"cannot convert {core.describe(operand_type)} to {target}",
            )
        if source == target:
            return operand, target_type
        convert = core.Prim(core.convert_primitive(source, target))
        return core.App(convert, (operand,), expr.loc), target_type

    def apply_function(
        self,
        function: core.Term,
        type_: core.PiValue,
        arguments: tuple[ast.ExprNode, ...],
        ctx: Context,
        loc: Loc,
        expected: Expected | None,
    ) -> tuple[core.Term, core.Value]:
        pending = Pending(ctx, loc)
        terms, result, _ = self.open_pack(type_, arguments, pending, False)
        self.settle(pending, result, expected)
        called = core.App(function, as_terms(terms), loc)
        return called, result

    def open_pack(
        self,
        type_: core.PiValue,
        arguments: tuple[ast.ExprNode, ...],
        pending: Pending,
        awaiting: bool,
    ) -> tuple[list[core.Term | None], core.Value, core.Value | None]:
        """Check a call's arguments against a function type, leaving in
        `pending` what its square pack does not say and the arguments that
        wait for it. The answer is a term for each parameter, the result
        type, and the type of the last round parameter when `awaiting` leaves
        that one to the task's continuation."""
        node, ctx, loc = type_.node, pending.ctx, pending.loc
        written = sum(not p.is_square and not p.is_impl for p in node.params) - awaiting
        if len(arguments) != written:
            raise UserError(
                loc,
                "argument-count",
                f"this takes {written} arguments, and {len(arguments)} are written",
            )
        cont_index = (
            max(
                (
                    i
                    for i, p in enumerate(node.params)
                    if not p.is_square and not p.is_impl
                ),
                default=-1,
            )
            if awaiting
            else -1
        )
        env = type_.env
        terms: list[core.Term | None] = []
        continuation: core.Value | None = None
        remaining = iter(arguments)
        # Register any square meta of type `Type` that appears in a context slot
        # as a context accumulator so callbacks can infer effect sets order-independently.
        ctx_metas = self.context_meta_names(node)
        for position, param in enumerate(node.params):
            param_type = self.run(
                lambda param=param, env=env: core.evaluate(param.type, env), loc
            )
            if param.is_square:
                meta = core.Meta(param.name.text, param_type)
                terms.append(core.MetaTerm(meta))
                pending.holes.append(meta)
                if param.name in ctx_metas:
                    accum = ContextAccum(meta)
                    self.accums[meta] = accum
                    pending.accums.append(accum)
                env = core.bind(env, param.name, core.MetaValue(meta))
                continue
            if param.is_impl:
                meta = core.Meta(param.name.text, param_type)
                terms.append(core.MetaTerm(meta))
                pending.goals.append(
                    Goal(meta, param_type, is_static=param.name.is_static)
                )
                env = core.bind(env, param.name, core.MetaValue(meta))
                continue
            if awaiting and position == cont_index:
                continuation = param_type
                env = core.bind(
                    env,
                    param.name,
                    core.NVar(core.Name(param.name.text), pending=True),
                )
                continue
            argument = next(remaining)
            is_static = param.name.is_static or core.is_static_only(param_type)
            value: core.Value | core.Thunk = core.NVar(
                core.Name(param.name.text), pending=True
            )
            rank = None if is_static else deferral(argument, param_type)
            if rank is not None:
                pending.deferred.append(
                    Deferred(terms, len(terms), argument, param_type, rank)
                )
                terms.append(None)
            else:
                term = self.check(argument, param_type, ctx)
                terms.append(term)
                if is_static:
                    self.require_static(term, argument.loc)
                    value = core.Thunk(lambda term=term: core.evaluate(term, ctx.env))
            env = core.bind(env, param.name, value)
        result = self.run(lambda: core.evaluate(node.result, env), loc)
        return terms, result, continuation

    def context_meta_names(self, node: core.Pi) -> set[core.Name]:
        """Square parameters that appear directly as a context leaf (`{E}` or
        `{E | Log}`) in a parameter's `{...}` slot or the function's own `{...}`
        slot (not inside a type application like `Eq(T)`)."""
        square_names = {p.name for p in node.params if p.is_square}
        in_context: set[core.Name] = set()
        for param in node.params:
            if param.is_impl:
                collect_context_leaf_vars(param.type, square_names, in_context)
            elif not param.is_square:
                self.collect_context_names(param.type, square_names, in_context)
        return in_context

    def collect_context_names(
        self, term: core.Term, square_names: set[core.Name], out: set[core.Name]
    ) -> None:
        if isinstance(term, core.Pi):
            for p in term.params:
                if p.is_impl:
                    collect_context_leaf_vars(p.type, square_names, out)
                elif not p.is_square:
                    self.collect_context_names(p.type, square_names, out)
            self.collect_context_names(term.result, square_names, out)

    def settle(
        self, pending: Pending, result: core.Value, expected: Expected | None
    ) -> None:
        """Infer what a call left open. A type the call must have settles
        its square arguments before a number is given its default type; a
        type it is only likely to have does so after."""
        ctx, loc = pending.ctx, pending.loc
        if expected is not None and expected.is_required:
            self.unify(result, expected.type, loc)
        numbers = [d for d in pending.deferred if d.rank == 0]
        self.solve_goals(pending.goals, ctx, loc, numbers, final=False)
        for late in sorted(pending.deferred, key=lambda d: d.rank):
            late.terms[late.slot] = self.check(late.argument, late.type, ctx)
        if expected is not None and not expected.is_required:
            mark = self.mark()
            if self.unify(result, expected.type, loc) is Verdict.DIFFERENT:
                self.undo(mark)
        self.finalize_accums(pending)
        self.solve_goals(pending.goals, ctx, loc, [], final=True)
        for hole in pending.holes:
            if hole.term is None:
                raise UserError(
                    loc, "cannot-infer", f"nothing here says what {hole.text} is"
                )

    def finalize_accums(self, pending: Pending) -> None:
        """Solve every open context accumulator `?E` to the conjunction of its
        collected capabilities (or `Pure`), then resolve any deferred lookups
        and callback coercions that waited on `?E`."""
        for accum in pending.accums:
            if accum.finalized:
                continue
            accum.finalized = True
            self.accums.pop(accum.meta, None)
            if accum.meta.solution is None:
                solved: core.Value = core.UNIT
                for item in accum.items:
                    solved = core.and_type(solved, item)
                accum.meta.assign(solved, core.quote(solved))
                self.trail.append(accum.meta)
            for lookup in accum.lookups:
                ctx_val = self.run(
                    lambda lookup=lookup: core.evaluate(
                        lookup.ctx_type, lookup.ctx_env
                    ),
                    lookup.loc,
                )
                lctx = Context(
                    pending.ctx.module, pending.ctx.name, env=lookup.ctx_env
                ).bind(
                    Local("_", lookup.ctx_param, ctx_val, is_instance=True),
                    core.NVar(lookup.ctx_param, pending=True),
                )
                found_term = self.find_instance(lookup.needed, lctx, lookup.loc)
                lookup.meta.assign(
                    core.NVar(core.Name(lookup.meta.text), pending=True), found_term
                )
                self.trail.append(lookup.meta)
            for coercion in accum.coercions:
                coerced = self.coerce_function(
                    coercion.term,
                    coercion.actual,
                    coercion.expected,
                    coercion.ctx,
                    coercion.loc,
                )
                coercion.meta.assign(
                    core.NVar(core.Name(coercion.meta.text), pending=True), coerced
                )
                self.trail.append(coercion.meta)

    def await_(self, expr: ast.AwaitExpr, ctx: Context) -> tuple[core.Term, core.Value]:
        self.find_instance(core.IO, ctx, expr.loc)
        call = expr.call
        callee = call.function
        function, type_ = self.callee(callee, ctx)
        type_ = core.force(type_)
        pending = Pending(ctx, expr.loc)
        while isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
            terms, type_, _ = self.open_pack(type_, (), pending, False)
            function = core.App(function, as_terms(terms), callee.loc)
            type_ = core.force(type_)
        if not isinstance(type_, core.PiValue) or not any(
            not p.is_square and not p.is_impl for p in type_.node.params
        ):
            raise UserError(
                callee.loc,
                "type-mismatch",
                "`await` calls a function whose last parameter is a `Cont(T)`",
            )
        opened, result, continuation = self.open_pack(
            type_, call.arguments, pending, True
        )
        self.settle(pending, result, None)
        terms = as_terms(opened)
        assert continuation is not None
        resumed = core.force(continuation)
        if (
            not isinstance(resumed, core.PrimValue)
            or not is_continuation(resumed)
            or self.unify(result, core.UNIT, expr.loc) is not Verdict.EQUAL
        ):
            raise UserError(
                callee.loc,
                "type-mismatch",
                "`await` calls a function whose last parameter is a `Cont(T)`"
                " and whose result is unit",
            )
        return core.Await(function, terms, expr.loc), resumed.arguments[0]

    #
    # Instance search
    #

    def solve_goals(
        self,
        goals: list[Goal],
        ctx: Context,
        loc: Loc,
        numbers: list[Deferred],
        *,
        final: bool,
    ) -> None:
        """Find the instance for each goal that has exactly one. Before the
        last round a goal may wait: a number still to be checked only rules
        out the instances whose type for it no number of its kind has."""
        progress = True
        while progress:
            progress = False
            for goal in goals:
                if goal.meta.term is not None:
                    continue

                def accept() -> bool:
                    return all(map(number_may_fit, numbers))

                fits = self.instances_for(goal.type, ctx, loc, 0, accept)
                if len(fits) == 1:
                    found = fits[0]()
                    if goal.is_static:
                        self.require_static(found, loc)
                    self.fill(goal.meta, found, ctx, loc)
                    progress = True
                elif final:
                    raise self.diagnose_no_instance(goal.type, ctx, loc, accept)

    def find_instance(self, goal: core.Value, ctx: Context, loc: Loc) -> core.Term:
        fits = self.instances_for(goal, ctx, loc, 0, lambda: True)
        if len(fits) != 1:
            raise self.diagnose_no_instance(goal, ctx, loc, lambda: True)
        return fits[0]()

    def diagnose_no_instance(
        self,
        goal: core.Value,
        ctx: Context,
        loc: Loc,
        accept: Callable[[], bool],
    ) -> UserError:
        """Report the failing leaf of a compound `A | B` goal with its own count."""
        forced = core.force(goal)
        if core.is_and(forced):
            assert isinstance(forced, core.PrimValue)
            for side in forced.arguments:
                fits = self.instances_for(side, ctx, loc, 0, accept)
                if len(fits) != 1:
                    return self.diagnose_no_instance(side, ctx, loc, accept)
        fits = self.instances_for(forced, ctx, loc, 0, accept)
        return self.no_instance(forced, len(fits), loc)

    def record_open_lookup(
        self, open_ctx: OpenContext, needed: core.Value, loc: Loc
    ) -> core.Term:
        """Accumulate `needed` into an open `?E` and return a placeholder term
        that `finalize_accums` resolves once `?E` is finalized."""
        needed = core.force(needed)
        added = not any(
            core.unify(needed, existing) is Verdict.EQUAL
            for existing in open_ctx.accum.items
        )
        if added:
            open_ctx.accum.items.append(needed)
        meta = core.Meta(f"$open_{len(open_ctx.accum.lookups)}", needed)
        lookup = PendingLookup(
            meta,
            needed,
            open_ctx.ctx_param,
            open_ctx.ctx_type,
            open_ctx.ctx_env,
            loc,
        )
        open_ctx.accum.lookups.append(lookup)
        self.open_trail.append((open_ctx.accum, added, lookup))
        return core.MetaTerm(meta)

    def unpack_context(
        self, term: core.Term, type_: core.Value
    ) -> list[tuple[core.Term, core.Value]]:
        """Unpack a context binding into `(term, type)` leaves in rightward order."""
        type_ = core.force(type_)
        if core.is_unit(type_):
            return []
        if core.is_and(type_):
            assert isinstance(type_, core.PrimValue)
            lt, rt = core.quote(type_.arguments[0]), core.quote(type_.arguments[1])
            return [
                *self.unpack_context(core.Split(lt, rt, term, 1), type_.arguments[1]),
                *self.unpack_context(core.Split(lt, rt, term, 0), type_.arguments[0]),
            ]
        if isinstance(type_, core.MetaValue) and type_.meta in self.accums:
            return []
        return [(term, type_)]

    def no_instance(self, goal: core.Value, found: int, loc: Loc) -> UserError:
        if is_open_goal(goal):
            return UserError(
                loc,
                "cannot-infer",
                f"nothing here says which {core.describe(goal)} is meant",
            )
        if found:
            return UserError(
                loc,
                "overlapping-impls",
                f"more than one instance of {core.describe(goal)} fits here",
            )
        return UserError(
            loc, "missing-implementation", f"no instance of {core.describe(goal)}"
        )

    def fill(self, meta: core.Meta, term: core.Term, ctx: Context, loc: Loc) -> None:
        def value() -> core.Value:
            try:
                return core.evaluate(term, ctx.env)
            except core.Incomplete:
                # An instance that is found inside its own definition.
                return core.NVar(core.Name(meta.text))

        meta.assign(self.run(value, loc), term)
        self.trail.append(meta)

    def instances_for(
        self,
        goal: core.Value,
        ctx: Context,
        loc: Loc,
        depth: int,
        accept: Callable[[], bool],
    ) -> list[Callable[[], core.Term]]:
        """Every instance that fits `goal`, each as the step that takes it.
        A nearer one hides the rest: a binder or local instance, then a
        named instance in scope, then the anonymous ones. Among those, an
        instance itself hides one that another instance holds in a field."""
        if depth > SEARCH_DEPTH:
            raise UserError(
                loc,
                "bound-cycle",
                f"the search for an instance of {core.describe(goal)} does not end",
            )
        forced_goal = core.force(goal)
        if core.is_unit(forced_goal):
            return [lambda: core.Lit(None, "unit")]
        if core.is_and(forced_goal):
            assert isinstance(forced_goal, core.PrimValue)
            left_fits = self.instances_for(
                forced_goal.arguments[0], ctx, loc, depth + 1, accept
            )
            if len(left_fits) != 1:
                return []
            right_fits = self.instances_for(
                forced_goal.arguments[1], ctx, loc, depth + 1, accept
            )
            if len(right_fits) != 1:
                return []
            return [
                lambda lf=left_fits[0], rf=right_fits[0], g=forced_goal: core.Join(
                    core.quote(g.arguments[0]),
                    core.quote(g.arguments[1]),
                    lf(),
                    rf(),
                )
            ]
        if core.is_io(forced_goal) or isinstance(forced_goal, core.NVar):
            for local in ctx.instances():
                owner_term = local.term or core.Var(local.name)
                for cand_term, cand_type in self.unpack_context(owner_term, local.type):
                    mark = self.mark()
                    if (
                        self.unify(cand_type, forced_goal, loc) is Verdict.EQUAL
                        and accept()
                    ):
                        snapshot = self.snapshot(mark)
                        self.undo(mark)
                        return [
                            lambda term=cand_term, snapshot=snapshot: (
                                self.replay_snapshot(term, snapshot)
                            )
                        ]
                    self.undo(mark)
            if ctx.open_context is not None and accept():
                return [
                    lambda g=forced_goal, oc=ctx.open_context: self.record_open_lookup(
                        oc, g, loc
                    )
                ]
            return []
        if is_open_goal(forced_goal):
            return []
        for tier, first_wins in self.candidate_tiers(forced_goal, ctx, loc):
            fits: list[tuple[Candidate, core.Term, Snapshot]] = []
            for candidate in tier:
                mark = self.mark()
                found = self.try_candidate(
                    candidate, forced_goal, ctx, loc, depth, accept
                )
                if found is not None:
                    fits.append((candidate, found, self.snapshot(mark)))
                self.undo(mark)
            if fits:
                nearest = min(len(candidate.path) for candidate, _, _ in fits)
                fits = [entry for entry in fits if len(entry[0].path) == nearest]
                chosen = fits[:1] if first_wins else fits
                return [
                    lambda term=term, snapshot=snapshot: self.replay_snapshot(
                        term, snapshot
                    )
                    for _, term, snapshot in chosen
                ]
        if (
            ctx.open_context is not None
            and isinstance(forced_goal, core.DataValue)
            and accept()
        ):
            return [
                lambda g=forced_goal, oc=ctx.open_context: self.record_open_lookup(
                    oc, g, loc
                )
            ]
        return []

    def mark(self) -> Mark:
        return len(self.trail), len(self.open_trail)

    def snapshot(self, mark: Mark) -> Snapshot:
        trail_mark, open_mark = mark
        metas = [(m, m.solution, m.term) for m in self.trail[trail_mark:]]
        opens = [(accum, lookup) for accum, _, lookup in self.open_trail[open_mark:]]
        return metas, opens

    def replay_snapshot(self, term: core.Term, snapshot: Snapshot) -> core.Term:
        metas, opens = snapshot
        for meta, solution, meta_term in metas:
            assert solution is not None and meta_term is not None
            meta.assign(solution, meta_term)
            self.trail.append(meta)
        for accum, lookup in opens:
            added = not any(
                core.unify(lookup.needed, existing) is Verdict.EQUAL
                for existing in accum.items
            )
            if added:
                accum.items.append(lookup.needed)
            accum.lookups.append(lookup)
            self.open_trail.append((accum, added, lookup))
        return term

    def candidate_tiers(
        self, goal: core.Value, ctx: Context, loc: Loc
    ) -> list[tuple[list[Candidate], bool]]:
        goal = core.force(goal)
        if not isinstance(goal, core.DataValue):
            return []
        head = goal.node
        lexical = [
            Candidate(entry_term, entry_type, path)
            for local in ctx.instances()
            for entry_term, entry_type in self.unpack_context(
                local.term or core.Var(local.name), local.type
            )
            for found, path, _ in self.offered(entry_type, None, loc)
            if found is head
        ]
        named = [
            Candidate(core.Def(definition), type_, path)
            for definition in ctx.module.named_instances
            if (type_ := self.instance_type(self.items[definition], loc)) is not None
            for found, path, _ in self.offered(
                type_, self.items[definition].syntax, loc
            )
            if found is head
        ]
        self.index_instances(loc)
        return [
            (lexical, True),
            (named, False),
            (self.offers.get(head, []), False),
        ]

    def index_instances(self, _loc: Loc) -> None:
        """Enter each anonymous instance under its typeclass. One is taken
        off the list before its type is asked for, since that may search."""
        waiting: list[Item] = []
        while self.unindexed:
            item = self.unindexed.pop()
            item_loc = item.definition.loc
            type_ = self.instance_type(item, item_loc)
            if type_ is None:
                waiting.append(item)
                continue
            for head, path, _ in self.offered(type_, item.syntax, item_loc):
                self.offers.setdefault(head, []).append(
                    Candidate(core.Def(item.definition), type_, path)
                )
        self.unindexed.extend(waiting)

    def instance_type(self, item: Item, loc: Loc) -> core.Value | None:
        """The type of an instance: the one its first line promises, so that
        it can be found inside its own definition; nothing yet for one that
        is being checked and promises none."""
        definition = item.definition
        syntax = item.syntax
        if definition.type is None and syntax is not None:
            ctx = Context(item.module, definition.name)
            predicted = self.settled(lambda: self.predict(syntax.value, ctx))
            if predicted is not None:
                item.observed = True
                definition.type = predicted
        if definition.type is None:
            if item.state == "running":
                return None
            return self.type_of(definition, loc)
        return definition.type

    def offered(
        self, type_: core.Value, binding: ast.Binding | None, loc: Loc
    ) -> list[tuple[core.Data, tuple[int, ...], core.DataValue]]:
        """The typeclasses a value of `type_` is an instance of: its own, and
        through its `impl` fields those of the instances it holds. A field
        that `binding`, which makes the value, leaves out is not one: search
        fills it, so the instance in it is found without this one."""
        made = binding.value if binding is not None else None
        return self.run(lambda: self.offered_by(type_, made), loc)

    def offered_by(
        self, type_: core.Value, made: ast.ExprNode | None
    ) -> list[tuple[core.Data, tuple[int, ...], core.DataValue]]:
        type_ = core.force(type_)
        while isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
            inner, _, _ = core.open_params(type_.node.params, type_.env)
            type_ = core.force(core.evaluate(type_.node.result, inner))
        found: list[tuple[core.Data, tuple[int, ...], core.DataValue]] = []
        pending: list[tuple[core.Value, tuple[int, ...], ast.ExprNode | None]] = [
            (type_, (), made)
        ]
        while pending:
            current, path, made = pending.pop()
            current = core.force(current)
            if not isinstance(current, core.DataValue) or len(path) > SEARCH_DEPTH:
                continue
            found.append((current.node, path, current))
            if current.node.kind != "struct":
                continue
            written = written_fields(made)
            for index, (decl, field_type, _) in enumerate(core.field_types(current, 0)):
                if not decl.is_impl:
                    continue
                if written is None:
                    pending.append((field_type, (*path, index), None))
                elif decl.text in written:
                    pending.append((field_type, (*path, index), written[decl.text]))
        return found

    def try_candidate(
        self,
        candidate: Candidate,
        goal: core.Value,
        ctx: Context,
        loc: Loc,
        depth: int,
        accept: Callable[[], bool],
    ) -> core.Term | None:
        """The term for `candidate` as an instance of `goal`, if it is one.
        `accept` is asked once the candidate's type is known to be the
        goal's, before the instances it needs in turn are searched for."""
        return self.run(
            lambda: self.candidate_term(candidate, goal, ctx, loc, depth, accept), loc
        )

    def candidate_term(
        self,
        candidate: Candidate,
        goal: core.Value,
        ctx: Context,
        loc: Loc,
        depth: int,
        accept: Callable[[], bool],
    ) -> core.Term | None:
        term, type_ = candidate.term, core.force(candidate.type)
        holes: list[core.Meta] = []
        goals: list[Goal] = []
        while isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
            env = type_.env
            arguments: list[core.Term] = []
            for param in type_.node.params:
                param_type = core.evaluate(param.type, env)
                meta = core.Meta(param.name.text, param_type)
                arguments.append(core.MetaTerm(meta))
                if param.is_impl:
                    goals.append(Goal(meta, param_type, is_static=param.name.is_static))
                else:
                    holes.append(meta)
                env = core.bind(env, param.name, core.MetaValue(meta))
            term = core.App(term, tuple(arguments), loc)
            type_ = core.force(core.evaluate(type_.node.result, env))
        for index in candidate.path:
            assert isinstance(type_, core.DataValue)
            _, field_type, _ = list(core.field_types(type_, 0))[index]
            term, type_ = core.Project(term, index), core.force(field_type)
        if self.unify(type_, goal, loc) is not Verdict.EQUAL or not accept():
            return None
        progress = True
        while progress:
            progress = False
            for subgoal in goals:
                if subgoal.meta.term is not None:
                    continue
                fits = self.instances_for(
                    subgoal.type, ctx, loc, depth + 1, lambda: True
                )
                if len(fits) == 1:
                    found = fits[0]()
                    if subgoal.is_static:
                        self.require_static(found, loc)
                    self.fill(subgoal.meta, found, ctx, loc)
                    progress = True
        if any(subgoal.meta.term is None for subgoal in goals):
            return None
        if any(hole.term is None for hole in holes):
            return None
        if isinstance(candidate.term, core.Def):
            self.type_of(candidate.term.definition, loc)
        return term

    def undo(self, mark: Mark) -> None:
        trail_mark, open_mark = mark
        while len(self.trail) > trail_mark:
            self.trail.pop().clear()
        while len(self.open_trail) > open_mark:
            accum, added, _ = self.open_trail.pop()
            accum.lookups.pop()
            if added:
                accum.items.pop()

    def class_method(
        self,
        class_name: str,
        field_name: str,
        operands: list[tuple[core.Term, core.Value] | ast.ExprNode],
        ctx: Context,
        loc: Loc,
        hint: Expected | None = None,
    ) -> tuple[core.Term, core.Value]:
        """A call of the function that a prelude typeclass holds in
        `field_name`, for the instance that the operands' types select. An
        operand that is still syntax is a number, whose type the instance
        gives."""
        definition = self.prelude_definition(class_name)
        maker = core.force(self.value_of(definition, loc))
        assert isinstance(maker, core.LamValue)
        maker_env = maker.env
        metas_list: list[core.MetaValue] = []
        for p in maker.node.signature.params:
            pt = self.run(
                lambda p=p, maker_env=maker_env: core.evaluate(p.type, maker_env), loc
            )
            mv = core.MetaValue(core.Meta(p.name.text, pt))
            metas_list.append(mv)
            maker_env = core.bind(maker_env, p.name, mv)
        metas = tuple(metas_list)
        goal = self.run(lambda: core.apply(maker, metas), loc)
        assert isinstance(goal, core.DataValue)
        index, method = next(
            (index, core.force(type_))
            for index, (decl, type_, _) in enumerate(core.field_types(goal, 0))
            if decl.text == field_name
        )
        assert isinstance(method, core.PiValue)
        env = method.env
        numbers: list[Deferred] = []
        terms: list[core.Term | None] = [
            operand[0] if isinstance(operand, tuple) else None for operand in operands
        ]
        for slot, (param, operand) in enumerate(
            zip(method.node.params, operands, strict=True)
        ):
            param_type = self.run(
                lambda param=param, env=env: core.evaluate(param.type, env), loc
            )
            if isinstance(operand, tuple):
                if self.unify(operand[1], param_type, loc) is Verdict.DIFFERENT:
                    raise self.no_instance(goal, 0, loc)
            else:
                numbers.append(Deferred(terms, slot, operand, param_type, 0))
            env = core.bind(env, param.name, core.NVar(core.Name(param.name.text)))
        fits = self.instances_for(
            goal, ctx, loc, 0, lambda: all(map(number_may_fit, numbers))
        )
        if len(fits) > 1 and hint is not None:
            expected_res = self.run(lambda: core.evaluate(method.node.result, env), loc)
            mark = self.mark()
            if self.unify(expected_res, hint.type, loc) is Verdict.EQUAL:
                narrowed = self.instances_for(
                    goal, ctx, loc, 0, lambda: all(map(number_may_fit, numbers))
                )
                if len(narrowed) == 1:
                    fits = narrowed
                else:
                    self.undo(mark)
            else:
                self.undo(mark)
        if len(fits) != 1:
            raise self.no_instance(goal, len(fits), loc)
        instance = fits[0]()
        for number in numbers:
            terms[number.slot] = self.check(number.argument, number.type, ctx)
        result = self.run(lambda: core.evaluate(method.node.result, env), loc)
        return core.App(core.Project(instance, index), as_terms(terms), loc), result

    #
    # Types, their values and their fields
    #

    def data(
        self,
        kind: Literal["struct", "enum", "extern"],
        cases: tuple[core.Case, ...],
        expr: ast.StructExpr | ast.EnumExpr | ast.ExternStructExpr,
        ctx: Context,
    ) -> tuple[core.Term, core.Value]:
        return core.Data(kind, cases, ctx.name, ctx.module.name, expr.loc), core.TYPE

    def field_decls(
        self, fields: tuple[ast.FieldDecl, ...], ctx: Context
    ) -> tuple[core.FieldDecl, ...]:
        """A field's type may mention the fields before it."""
        require_distinct(((f.name, f.loc) for f in fields), "field")
        built: list[core.FieldDecl] = []
        for decl in fields:
            type_term = self.check(decl.type, core.TYPE, ctx)
            self.require_static(type_term, decl.type.loc)

            def eval_field_type(
                t: core.Term = type_term, env: core.Env = ctx.env, n: str = decl.name
            ) -> core.Value:
                try:
                    return core.evaluate(t, env)
                except core.Incomplete:
                    # The type is part of the one being defined.
                    return core.NVar(core.Name(n))

            type_ = self.run(eval_field_type, decl.type.loc)
            name = core.Name(decl.name, is_static=core.is_static_only(type_))
            self.binders[name] = ParamBinder(None)
            variable = core.NVar(name, pending=not core.is_type_former(type_))
            ctx = ctx.bind(Local(decl.name, name, type_), variable)
            built.append(core.FieldDecl(decl.name, name, type_term, decl.is_impl))
        return tuple(built)

    def constructed(
        self, type_expr: ast.ExprNode, ctx: Context
    ) -> tuple[core.Term, core.DataValue, int]:
        """The struct that `type_expr` names, or the enum and case that
        `Enum.Case` names."""
        if isinstance(type_expr, ast.FieldExpr):
            found = self.case_of(type_expr, ctx)
            if found is not None:
                return found
        term = self.check(type_expr, core.TYPE, ctx)
        value = core.force(self.evaluate(term, ctx, type_expr.loc))
        if not isinstance(value, core.DataValue) or value.node.kind == "enum":
            raise UserError(
                type_expr.loc,
                "not-a-struct",
                f"{core.describe(value)} is not a struct; a case of an enum is"
                " written `Enum.Case`",
            )
        if value.node.kind == "extern":
            raise UserError(
                type_expr.loc,
                "extern-struct-construction",
                f"{core.describe(value)} is a handle that only the host makes",
            )
        return term, value, 0

    def case_of(
        self, expr: ast.FieldExpr, ctx: Context
    ) -> tuple[core.Term, core.DataValue, int] | None:
        if self.module_named(expr.receiver, ctx) is not None:
            return None
        term, type_ = self.infer(expr.receiver, ctx)
        if core.unify(type_, core.TYPE) is not Verdict.EQUAL:
            return None
        value = core.force(self.evaluate(term, ctx, expr.receiver.loc))
        if not isinstance(value, core.DataValue) or value.node.kind != "enum":
            return None
        return term, value, self.case_index(value, expr.member, expr.loc)

    def case_index(self, enum: core.DataValue, case: str, loc: Loc) -> int:
        for index, shape in enumerate(enum.node.cases):
            if shape.name == case:
                return index
        raise UserError(
            loc, "missing-case", f"{core.describe(enum)} has no case {case}"
        )

    def make(
        self,
        type_term: core.Term,
        data: core.DataValue,
        case: int,
        inits: tuple[ast.FieldInit, ...],
        ctx: Context,
        loc: Loc,
        *,
        is_impl_provider: bool = False,
    ) -> tuple[core.Term, core.Value]:
        """A value of a struct or case. Its fields are checked in the order
        the type has them, since a field's type may mention an earlier
        field's value, and run in the order they are written."""
        require_distinct(((i.name, i.loc) for i in inits), "field")
        written = {init.name: init for init in inits}
        shape = data.node.cases[case]
        env = data.env
        fields: list[core.Term] = []
        for decl in shape.fields:
            field_type = self.run(
                lambda decl=decl, env=env: core.evaluate(decl.type, env), loc
            )
            init = written.pop(decl.text, None)
            if init is not None:
                named = replace(ctx, name=f"{core.describe(data)}.{decl.text}")
                if is_impl_provider and isinstance(
                    core.force(field_type), core.PiValue
                ):
                    term = self.check_provider_field(
                        init.value, core.force(field_type), named
                    )
                elif (
                    is_impl_provider
                    and decl.is_impl
                    and isinstance(init.value, ast.ConstructionExpr)
                ):
                    sub_term, sub_data, sub_case = self.constructed(
                        init.value.type, named
                    )
                    made_term, made_type = self.make(
                        sub_term,
                        sub_data,
                        sub_case,
                        init.value.fields,
                        named,
                        init.value.loc,
                        is_impl_provider=True,
                    )
                    term = self.expect(
                        made_term, made_type, field_type, named, init.value.loc
                    )
                else:
                    term = self.check(init.value, field_type, named)
            elif decl.is_impl:
                term = self.find_instance(field_type, ctx, loc)
            else:
                raise UserError(
                    loc,
                    "missing-field",
                    f"{core.describe(data)} needs its field {decl.text}",
                )
            if decl.name.is_static:
                self.require_static(term, loc)
            fields.append(term)
            env = core.bind(
                env,
                decl.name,
                core.Thunk(lambda term=term: core.evaluate(term, ctx.env)),
            )
        for extra in written.values():
            raise UserError(
                extra.loc,
                "field-mismatch",
                f"{core.describe(data)} has no field {extra.name}",
            )
        order = [
            decl.text for decl in shape.fields if decl.text in {i.name for i in inits}
        ]
        if order == [init.name for init in inits]:
            return core.Make(type_term, case, tuple(fields)), data
        return self.make_in_written_order(type_term, case, shape, inits, fields), data

    def check_provider_field(
        self, expr: ast.ExprNode, expected: core.Value, ctx: Context
    ) -> core.Term:
        """Check a function field inside `impl _ = T { field = expr }`:
        its implementation may use implicits from the enclosing scope `ctx`,
        closing over them while keeping the resulting handler second-class."""
        assert isinstance(expected, core.PiValue)
        if isinstance(expr, ast.LambdaExpr):
            if expr.curly is None:
                term, actual = self.function(
                    expr, ctx, expected, None, inherit_context=True
                )
            else:
                term, actual = self.function(expr, ctx, expected, None)
            return self.expect(term, actual, expected, ctx, expr.loc)
        if isinstance(expr, ast.NameExpr | ast.FieldExpr):
            term, actual = self.value_ref(expr, ctx)
            term, actual = self.as_value(expr, term, actual, expected, ctx)
        else:
            term, actual = self.infer(expr, ctx, Expected(expected, True))
            term, actual = self.as_value(expr, term, actual, expected, ctx)
        actual = core.force(actual)
        if isinstance(actual, core.PiValue):
            return self.satisfy_provider_field(term, actual, expected, ctx, expr.loc)
        return self.expect(term, actual, expected, ctx, expr.loc)

    def satisfy_provider_field(
        self,
        term: core.Term,
        actual: core.PiValue,
        expected: core.PiValue,
        ctx: Context,
        loc: Loc,
    ) -> core.Term:
        """Close over outer implicits from `ctx` to satisfy `actual`'s context
        requirements when filling an `impl` handler field of type `expected`."""
        wrap = self.unify_function_non_context(actual, expected, loc)
        term = wrap(term)
        act_regular, act_impl = core.split_params(actual.node.params)
        exp_regular, exp_impl = core.split_params(expected.node.params)
        if act_impl is None:
            return self.expect(term, actual, expected, ctx, loc)
        env_act, env_exp = actual.env, expected.env
        lam_params: list[core.Param] = []
        call_args: list[core.Term] = []
        for index, (ap, ep) in enumerate(zip(act_regular, exp_regular, strict=True)):
            pt = self.run(
                lambda ep=ep, env_exp=env_exp: core.evaluate(ep.type, env_exp), loc
            )
            pname = core.Name(f"$p{index}", is_static=ep.name.is_static)
            lam_params.append(core.Param(pname, core.quote(pt), ep.is_square, False))
            call_args.append(core.Var(pname))
            var = core.NVar(pname, pending=not core.is_type_former(pt))
            env_act = core.bind(env_act, ap.name, var)
            env_exp = core.bind(env_exp, ep.name, var)
        act_ctx_type = self.run(lambda: core.evaluate(act_impl.type, env_act), loc)
        wrap_ctx = ctx
        exp_ctx_type: core.Value | None = None
        if exp_impl is not None:
            exp_ctx_type = self.run(lambda: core.evaluate(exp_impl.type, env_exp), loc)
            c_name = core.Name("$ctx")
            lam_params.append(core.Param(c_name, core.quote(exp_ctx_type), False, True))
            c_var = core.NVar(c_name, pending=True)
            wrap_ctx = wrap_ctx.bind(
                Local("_", c_name, exp_ctx_type, is_instance=True, is_context=True),
                c_var,
            )
            env_exp = core.bind(env_exp, exp_impl.name, c_var)
        # If `act_ctx_type` is already identical to `exp_ctx_type`, return directly.
        if (
            exp_ctx_type is not None
            and self.unify(act_ctx_type, exp_ctx_type, loc) is Verdict.EQUAL
        ):
            return term
        act_ctx_term = self.find_instance(act_ctx_type, wrap_ctx, loc)
        call_args.append(act_ctx_term)
        res_type = self.run(lambda: core.evaluate(expected.node.result, env_exp), loc)
        sig = core.Pi(
            tuple(lam_params), core.quote(res_type), expected.node.has_round_pack
        )
        if isinstance(term, core.Var | core.Def | core.Prim):
            return core.Lam(
                sig, core.App(term, tuple(call_args), loc), f"{ctx.name}.lambda", loc
            )
        fn_name = core.Name("$fn")
        self.binders[fn_name] = LetBinder(term)
        body = core.App(core.Var(fn_name), tuple(call_args), loc)
        return core.Let(fn_name, term, core.Lam(sig, body, f"{ctx.name}.lambda", loc))

    def make_in_written_order(
        self,
        type_term: core.Term,
        case: int,
        shape: core.Case,
        inits: tuple[ast.FieldInit, ...],
        fields: list[core.Term],
    ) -> core.Term:
        position = {decl.text: index for index, decl in enumerate(shape.fields)}
        decls = {decl.text: decl for decl in shape.fields}
        names = {
            init.name: core.Name(init.name, is_static=decls[init.name].name.is_static)
            for init in inits
        }
        made: core.Term = core.Make(
            type_term,
            case,
            tuple(
                core.Var(names[decl.text]) if decl.text in names else fields[index]
                for index, decl in enumerate(shape.fields)
            ),
        )
        for init in reversed(inits):
            value = fields[position[init.name]]
            self.binders[names[init.name]] = LetBinder(value)
            made = core.Let(names[init.name], value, made)
        return made

    def field(
        self,
        expr: ast.FieldExpr,
        ctx: Context,
        expected: Expected | None = None,
        *,
        as_callee: bool = False,
    ) -> tuple[core.Term, core.Value]:
        module = self.module_named(expr.receiver, ctx)
        if module is not None:
            found = self.exported(module, expr.member, expr.loc, 0)
            if isinstance(found, Module):
                raise UserError(
                    expr.loc, "missing-symbol", f"{expr.member} is a module"
                )
            return self.apply_square(
                core.Def(found), self.type_of(found, expr.loc), ctx, expr.loc, expected
            )
        ctx_recv = self.context_receiver(expr.receiver, ctx)
        if ctx_recv is not None:
            parent_type, parent_term = ctx_recv
            owner_type, recv, idx, ftype = self.select_context_field(
                parent_term, parent_type, expr.member, expr.loc
            )
            return self.lift_context_field(
                owner_type, recv, idx, ftype, ctx, expr.loc, as_callee=as_callee
            )
        receiver, type_ = self.infer(expr.receiver, ctx)
        type_ = core.force(type_)
        if core.unify(type_, core.TYPE) is Verdict.EQUAL:
            return self.case_value(receiver, expr, ctx)
        if isinstance(type_, core.DataValue) and type_.node.kind == "struct":
            env = type_.env
            earlier_terms: dict[core.Name, core.Term] = {}
            for index, decl in enumerate(type_.node.cases[0].fields):
                if decl.text == expr.member:
                    for needed in core.free_names(decl.type):
                        if needed in earlier_terms:
                            self.require_static(earlier_terms[needed], expr.loc)
                    field_type = self.run(
                        lambda decl=decl, env=env: core.evaluate(decl.type, env),
                        expr.loc,
                    )
                    return core.Project(receiver, index), field_type
                earlier = core.Project(receiver, index)
                earlier_terms[decl.name] = earlier
                env = core.bind(
                    env,
                    decl.name,
                    core.Thunk(lambda earlier=earlier: core.evaluate(earlier, ctx.env)),
                )
        if isinstance(type_, core.PiValue):
            raise UserError(
                expr.loc,
                "missing-field",
                f"{expr.member} is asked of a function, which has no fields; a"
                " type that takes arguments is given them first, as in"
                f" `Option(i32).{expr.member}`",
            )
        raise UserError(
            expr.loc,
            "missing-field",
            f"{core.describe(type_)} has no field {expr.member}",
        )

    def context_receiver(
        self, expr: ast.ExprNode, ctx: Context
    ) -> tuple[core.Value, core.Term] | None:
        """A second-class context binding or chained field projection from one,
        kept second-class until a leaf field becomes a call or value."""
        if (
            isinstance(expr, ast.NameExpr)
            and (local := ctx.find(expr.name)) is not None
            and local.is_context
        ):
            return local.type, local.term or core.Var(local.name)
        if isinstance(expr, ast.FieldExpr):
            parent = self.context_receiver(expr.receiver, ctx)
            if parent is not None:
                parent_type, parent_term = parent
                _, recv, idx, ftype = self.select_context_field(
                    parent_term, parent_type, expr.member, expr.loc
                )
                return ftype, core.Project(recv, idx)
        return None

    def select_context_field(
        self,
        term: core.Term,
        type_: core.Value,
        member: str,
        loc: Loc,
    ) -> tuple[core.Value, core.Term, int, core.Value]:
        matches = self.context_field_matches(term, type_, member, loc)
        if not matches:
            raise UserError(
                loc,
                "missing-field",
                f"{core.describe(type_)} has no field {member}",
            )
        if len(matches) > 1:
            types = ", ".join(core.describe(m[0]) for m in matches)
            raise UserError(
                loc,
                "ambiguous-field",
                f"`{member}` is ambiguous across `{core.describe(type_)}` ({types})",
            )
        return matches[0]

    def module_named(self, expr: ast.ExprNode, ctx: Context) -> Module | None:
        """The module that `expr` names, if it is the name of one."""
        if isinstance(expr, ast.NameExpr) and ctx.find(expr.name) is None:
            found = ctx.module.visible.get(expr.name)
            if isinstance(found, Module):
                return found
        return None

    def case_value(
        self, receiver: core.Term, expr: ast.FieldExpr, ctx: Context
    ) -> tuple[core.Term, core.Value]:
        """`Enum.Case` for a case with no fields."""
        value = core.force(self.evaluate(receiver, ctx, expr.receiver.loc))
        if not isinstance(value, core.DataValue) or value.node.kind != "enum":
            raise UserError(
                expr.loc,
                "not-an-enum",
                f"{core.describe(value)} is not an enum, so it has no case"
                f" {expr.member}",
            )
        case = self.case_index(value, expr.member, expr.loc)
        if value.node.cases[case].fields:
            raise UserError(
                expr.loc,
                "missing-field",
                f"the case {expr.member} has fields: write"
                f" `{core.describe(value)}.{expr.member} {{ … }}`",
            )
        return core.Make(receiver, case, ()), value

    def extern(
        self, expr: ast.ExternExpr, ctx: Context
    ) -> tuple[core.Term, core.Value]:
        what = "an intrinsic" if expr.is_intrinsic else "an extern"
        if expr.is_intrinsic and not is_stdlib_module(ctx.module.name):
            raise UserError(
                expr.loc,
                "intrinsic-outside-stdlib",
                "only the standard library binds a compiler intrinsic",
            )
        type_term = self.check(expr.type, core.TYPE, ctx)
        type_ = core.force(self.evaluate(type_term, ctx, expr.type.loc))
        if not isinstance(type_, core.PiValue) or core.free_names(type_term):
            raise UserError(
                expr.type.loc,
                "extern-signature",
                f"{what} is given a function type that mentions no name bound"
                " around it",
            )
        if not expr.is_intrinsic and any(p.is_square for p in type_.node.params):
            raise UserError(
                expr.type.loc, "extern-signature", "an extern has no square pack"
            )
        inner, _, params = self.run(
            lambda: core.open_params(type_.node.params, type_.env), expr.type.loc
        )
        result = self.run(
            lambda: core.evaluate(type_.node.result, inner), expr.type.loc
        )
        if not expr.is_intrinsic:
            _, ctx_param = core.split_params(type_.node.params)
            if ctx_param is not None:
                ctx_val = self.run(
                    lambda: core.evaluate(ctx_param.type, inner), expr.type.loc
                )
                if not core.is_io(ctx_val) and not core.is_unit(ctx_val):
                    raise UserError(
                        expr.type.loc,
                        "extern-signature",
                        f"an extern may only require `IO`, not `{core.describe(ctx_val)}`",
                    )
            check_types = tuple(
                t
                for p, t in zip(type_.node.params, params, strict=True)
                if not p.is_impl
            )
            if any(map(is_continuation, (*check_types, result))):
                raise UserError(
                    expr.type.loc,
                    "extern-signature",
                    "an extern cannot take or return a `Cont(T)`: only Volute code"
                    " resumes a task",
                )
            if any(
                self.run(lambda t=t: core.is_static_only(t), expr.type.loc)
                for t in (*check_types, result)
            ):
                raise UserError(
                    expr.type.loc,
                    "extern-signature",
                    "an extern cannot take or return a compile-time-only type",
                )
        supplied = core.Supplied(expr.link_name, expr.is_intrinsic, type_, expr.loc)
        return core.Prim(supplied), type_

    #
    # Control flow and bindings
    #

    def conditional(
        self, expr: ast.IfExpr, ctx: Context, expected: Expected | None
    ) -> tuple[core.Term, core.Value]:
        """An `if`. Where its type is given, each arm is held to that type
        on its own, so that an arm may have a type that only its own copies
        make the same. Otherwise its type is that of the first arm that
        returns."""
        condition = self.check(expr.condition, core.BOOL, ctx)
        if expected is not None and expected.is_required:
            consequence = self.check(expr.consequence, expected.type, ctx)
            alternative = self.check(expr.alternative, expected.type, ctx)
            return core.If(condition, consequence, alternative), expected.type
        consequence, type_ = self.infer(expr.consequence, ctx, expected)
        if is_never(type_):
            alternative, type_ = self.infer(expr.alternative, ctx, expected)
        else:
            alternative = self.check(expr.alternative, type_, ctx)
        return core.If(condition, consequence, alternative), type_

    def let_value(
        self, expr: ast.LetExpr, ctx: Context
    ) -> tuple[core.Name, core.Term, Context]:
        """The name and value that a binding binds, and the context of
        what follows it."""
        if expr.is_impl and isinstance(expr.value, ast.ConstructionExpr):
            type_term, data, case = self.constructed(expr.value.type, ctx)
            value, value_type = self.make(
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
        name = core.Name("$impl" if expr.is_impl and expr.name is None else text)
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
        if self.run(lambda: core.is_static_only(value_type), expr.loc):
            self.demand(name, expr.loc)
        return name, value, inner

    def bind_let(self, ctx: Context, local: Local, value: core.Term) -> Context:
        """A binding's value is worked out here only if a type asks for it."""
        self.binders[local.name] = LetBinder(value)
        return ctx.bind(local, core.Thunk(lambda: core.evaluate(value, ctx.env)))

    def array(
        self, expr: ast.ArrayExpr, ctx: Context, hint: core.Value | None
    ) -> tuple[core.Term, core.Value]:
        element_type = array_element(hint)
        terms: list[core.Term | None] = [None] * len(expr.elements)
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
                element_type = core.NEVER
        for index, element in enumerate(expr.elements):
            if terms[index] is None:
                terms[index] = self.check(element, element_type, ctx)
        length = core.Lit(len(expr.elements), "usize")
        type_term = core.App(
            core.Prim(core.TYPE_PRIMITIVES["Arr"]), (core.quote(element_type), length)
        )
        made = core.Make(type_term, 0, tuple(cast(list[core.Term], terms)))
        return made, core.array_type(element_type, length)

    #
    # Operators
    #

    def unary(
        self, expr: ast.UnaryExpr, ctx: Context, hint: Expected | None
    ) -> tuple[core.Term, core.Value]:
        operator = expr.operator
        operand, type_ = self.infer(expr.operand, ctx, hint)
        scalar = core.scalar_name(type_)
        if scalar is not None and vocab.unary_result(operator, scalar) is not None:
            negate = core.Prim(core.unary_primitive(operator, scalar))
            return core.App(negate, (operand,), expr.loc), type_
        class_name, field_name = vocab.UNARY_CLASSES[operator]
        return self.class_method(
            class_name, field_name, [(operand, type_)], ctx, expr.loc
        )

    def binary(
        self, expr: ast.BinaryExpr, ctx: Context, hint: Expected | None
    ) -> tuple[core.Term, core.Value]:
        if expr.operator == "and" or expr.operator == "or":
            left = self.check(expr.left, core.BOOL, ctx)
            right = self.check(expr.right, core.BOOL, ctx)
            if expr.operator == "and":
                return core.If(left, right, core.Lit(False, "bool")), core.BOOL
            return core.If(left, core.Lit(True, "bool"), right), core.BOOL
        operator = expr.operator
        operand_hint = hint if operator in vocab.BINARY_CLASSES else None
        left, right = self.operands(expr, ctx, operand_hint)
        if isinstance(left, tuple) and is_never(left[1]):
            return left
        if isinstance(right, tuple) and is_never(right[1]):
            if not isinstance(left, tuple):
                left = self.infer(left, ctx, operand_hint)
            return core.Let(core.Name("_"), left[0], right[0]), core.NEVER
        if isinstance(left, tuple) and isinstance(right, tuple):
            if (
                operator == "|"
                and self.unify(left[1], core.TYPE, expr.loc) is Verdict.EQUAL
                and self.unify(right[1], core.TYPE, expr.loc) is Verdict.EQUAL
            ):
                self.require_static(left[0], expr.left.loc)
                self.require_static(right[0], expr.right.loc)
                return (
                    core.App(
                        core.Prim(core.TYPE_PRIMITIVES["And"]),
                        (left[0], right[0]),
                        expr.loc,
                    ),
                    core.TYPE,
                )
            scalar = core.scalar_name(left[1])
            if scalar is not None and scalar == core.scalar_name(right[1]):
                result = vocab.binary_result(operator, scalar)
                if result is not None:
                    primitive = core.Prim(core.binary_primitive(operator, scalar))
                    return (
                        core.App(primitive, (left[0], right[0]), expr.loc),
                        core.builtin_type(result),
                    )
        if operator in vocab.BINARY_CLASSES:
            class_name, field_name = vocab.BINARY_CLASSES[operator]
            return self.class_method(
                class_name, field_name, [left, right], ctx, expr.loc, operand_hint
            )
        return self.comparison(operator, left, right, ctx, expr.loc)

    def operands(
        self, expr: ast.BinaryExpr, ctx: Context, hint: Expected | None
    ) -> tuple[
        tuple[core.Term, core.Value] | ast.ExprNode,
        tuple[core.Term, core.Value] | ast.ExprNode,
    ]:
        """The two operands. A number beside an operand of a number type
        has that type; beside any other operand it stays syntax, for the
        typeclass instance to say."""
        left_number = is_numeric_literal_expr(expr.left)
        right_number = is_numeric_literal_expr(expr.right)
        if left_number == right_number:
            return self.infer(expr.left, ctx, hint), self.infer(expr.right, ctx, hint)
        typed_expr, number = (
            (expr.right, expr.left) if left_number else (expr.left, expr.right)
        )
        typed = self.infer(typed_expr, ctx, hint)
        scalar = core.scalar_name(typed[1])
        operand: tuple[core.Term, core.Value] | ast.ExprNode = number
        if scalar is not None and numeric_literal_matches(number, scalar):
            operand = self.infer(number, ctx, likely(typed[1]))
        elif scalar is not None:
            operand = self.infer(number, ctx)
        return (operand, typed) if left_number else (typed, operand)

    def comparison(
        self,
        operator: vocab.BinaryOperator,
        left: tuple[core.Term, core.Value] | ast.ExprNode,
        right: tuple[core.Term, core.Value] | ast.ExprNode,
        ctx: Context,
        loc: Loc,
    ) -> tuple[core.Term, core.Value]:
        """`==` is `Eq.eq` and `<` is `Ord.lt`; the other four are written
        with those, and run their operands once, left first."""
        if not isinstance(left, tuple):
            left = self.infer(left, ctx)
        if not isinstance(right, tuple):
            right = self.infer(right, ctx)
        a, b = core.Name("a"), core.Name("b")
        self.binders[a], self.binders[b] = LetBinder(left[0]), LetBinder(right[0])
        first: tuple[core.Term, core.Value] = (core.Var(a), left[1])
        second: tuple[core.Term, core.Value] = (core.Var(b), right[1])

        def equal() -> core.Term:
            return self.class_method("Eq", "eq", [first, second], ctx, loc)[0]

        def less(
            x: tuple[core.Term, core.Value], y: tuple[core.Term, core.Value]
        ) -> core.Term:
            return self.class_method("Ord", "lt", [x, y], ctx, loc)[0]

        def less_or_equal(
            x: tuple[core.Term, core.Value], y: tuple[core.Term, core.Value]
        ) -> core.Term:
            """Use `Ord`'s own `eq` field so `<=`/`>=` stay consistent with `<`."""
            ord_def = self.prelude_definition("Ord")
            maker = core.force(self.value_of(ord_def, loc))
            assert isinstance(maker, core.LamValue)
            goal = self.run(lambda: core.apply(maker, (x[1],)), loc)
            assert isinstance(goal, core.DataValue)
            if self.unify(x[1], y[1], loc) is Verdict.DIFFERENT:
                raise self.no_instance(goal, 0, loc)
            ord_inst = self.find_instance(goal, ctx, loc)
            eq_idx = next(
                i
                for i, (d, _, _) in enumerate(core.field_types(goal, 0))
                if d.text == "eq"
            )
            lt_idx = next(
                i
                for i, (d, _, _) in enumerate(core.field_types(goal, 0))
                if d.text == "lt"
            )
            lt_call = core.App(core.Project(ord_inst, lt_idx), (x[0], y[0]), loc)
            eq_call = core.App(
                core.Project(core.Project(ord_inst, eq_idx), 0), (x[0], y[0]), loc
            )
            return core.If(lt_call, true, eq_call)

        true = core.Lit(True, "bool")
        match operator:
            case "==":
                test = equal()
            case "!=":
                negate = core.Prim(core.unary_primitive("!", "bool"))
                test = core.App(negate, (equal(),), loc)
            case "<":
                test = less(first, second)
            case ">":
                test = less(second, first)
            case "<=":
                test = less_or_equal(first, second)
            case ">=":
                test = less_or_equal(second, first)
            case _:
                raise InternalError(f"no comparison {operator}", loc)
        return core.Let(a, left[0], core.Let(b, right[0], test)), core.BOOL

    def index(self, expr: ast.IndexExpr, ctx: Context) -> tuple[core.Term, core.Value]:
        receiver = self.infer(expr.receiver, ctx)
        key: tuple[core.Term, core.Value] | ast.ExprNode = expr.index
        if not is_numeric_literal_expr(expr.index):
            key = self.infer(expr.index, ctx)
        return self.class_method("Index", "index", [receiver, key], ctx, expr.loc)

    def fmt(self, expr: ast.FmtExpr, ctx: Context) -> tuple[core.Term, core.Value]:
        """The format's pieces and each value's `Display.display`, joined."""
        parts: list[core.Term] = []
        for piece, argument in zip(expr.pieces, (*expr.arguments, None), strict=True):
            if piece:
                parts.append(self.literal(piece, None, expr.loc)[0])
            if argument is not None:
                shown = self.infer(argument, ctx)
                parts.append(
                    self.class_method("Display", "display", [shown], ctx, argument.loc)[
                        0
                    ]
                )
        text = self.prelude_definition("Text")
        text_type = self.value_of(text, expr.loc)
        if not parts:
            return self.literal("", None, expr.loc)
        if len(parts) == 1:
            return parts[0], text_type
        length = core.Lit(len(parts), "usize")
        array = core.App(
            core.Prim(core.TYPE_PRIMITIVES["Arr"]), (core.Def(text), length)
        )
        join = self.prelude_definition("text.join")
        self.type_of(join, expr.loc)
        joined = core.App(
            core.Def(join), (length, core.Make(array, 0, tuple(parts))), expr.loc
        )
        return joined, text_type

    #
    # Evaluation and comparison
    #

    def evaluate(self, term: core.Term, ctx: Context, loc: Loc) -> core.Value:
        """The value of a term that a type depends on, which makes every
        name the term mentions static."""
        self.require_static(term, loc)
        return self.run(lambda: core.evaluate(term, ctx.env), loc)

    def run[T](self, compute: Callable[[], T], loc: Loc) -> T:
        try:
            return compute()
        except core.Incomplete as error:
            raise UserError(
                loc,
                "comptime-cycle",
                f"the value of {error.definition.name} is needed here, inside"
                " its own definition",
            ) from None
        except core.StaticTrap as error:
            raise UserError(loc, "not-comptime", error.message) from None
        except core.SameFailed as error:
            raise UserError(
                error.node.loc, "type-mismatch", same_failed_message(error)
            ) from None
        except RecursionError:
            raise UserError(
                loc,
                "comptime-cycle",
                "this is worked out while compiling, and it does not end",
            ) from None

    def unify(self, left: core.Value, right: core.Value, loc: Loc) -> Verdict:
        return self.run(lambda: core.unify(left, right, self.trail), loc)

    def expect(
        self,
        term: core.Term,
        actual: core.Value,
        expected: core.Value,
        ctx: Context,
        loc: Loc,
    ) -> core.Term:
        """`term`, of type `actual`, where an `expected` is wanted. A function
        requiring fewer implicits is taken where more are available."""
        if is_never(actual):
            return term
        actual_f, expected_f = core.force(actual), core.force(expected)
        if isinstance(actual_f, core.PiValue) and isinstance(expected_f, core.PiValue):
            return self.expect_function(term, actual_f, expected_f, ctx, loc)
        return self.same(actual, expected, loc)(term)

    def expect_function(
        self,
        term: core.Term,
        actual: core.PiValue,
        expected: core.PiValue,
        ctx: Context,
        loc: Loc,
    ) -> core.Term:
        """Match two function types, inferring open context metas `?E` and
        wrapping `term` when `actual` needs fewer or differently ordered
        implicits than `expected` provides."""
        act_regular, act_impl = core.split_params(actual.node.params)
        exp_regular, exp_impl = core.split_params(expected.node.params)
        if (
            len(act_regular) != len(exp_regular)
            or actual.node.has_round_pack != expected.node.has_round_pack
        ):
            raise UserError(
                loc,
                "type-mismatch",
                f"expected {core.describe(expected)}, found {core.describe(actual)}",
            )
        wraps = self.unify_function_non_context(actual, expected, loc)
        env_act, env_exp = actual.env, expected.env
        for ap, ep in zip(act_regular, exp_regular, strict=True):
            pt = self.run(
                lambda ap=ap, env_act=env_act: core.evaluate(ap.type, env_act), loc
            )
            var = core.NVar(
                core.Name(ap.name.text), pending=not core.is_type_former(pt)
            )
            env_act = core.bind(env_act, ap.name, var)
            env_exp = core.bind(env_exp, ep.name, var)
        act_ctx = (
            self.run(lambda: core.evaluate(act_impl.type, env_act), loc)
            if act_impl is not None
            else core.UNIT
        )
        exp_ctx = (
            self.run(lambda: core.evaluate(exp_impl.type, env_exp), loc)
            if exp_impl is not None
            else core.UNIT
        )
        open_meta = find_open_context_meta(exp_ctx, self.accums)
        if open_meta is not None:
            accum = self.accums[open_meta]
            known_exp = context_leaves_without_meta(exp_ctx, open_meta)
            for act_leaf in context_leaves(act_ctx):
                if isinstance(act_leaf, core.MetaValue) and act_leaf.meta is open_meta:
                    continue
                # Check if `known_exp` alone already provides `act_leaf`.
                if self.known_context_provides(known_exp, act_leaf, loc):
                    continue
                if not any(
                    core.unify(act_leaf, existing) is Verdict.EQUAL
                    for existing in accum.items
                ):
                    accum.items.append(act_leaf)
            coercion_meta = core.Meta("$coerce", expected)
            accum.coercions.append(
                PendingCoercion(coercion_meta, wraps(term), actual, expected, ctx, loc)
            )
            return core.MetaTerm(coercion_meta)
        return self.coerce_function(wraps(term), actual, expected, ctx, loc)

    def known_context_provides(
        self, known_exp: list[core.Value], needed: core.Value, loc: Loc
    ) -> bool:
        for leaf in known_exp:
            forced_leaf = core.force(leaf)
            if (
                isinstance(forced_leaf, core.MetaValue)
                and forced_leaf.meta in self.accums
            ):
                continue
            mark = self.mark()
            if self.unify(forced_leaf, needed, loc) is Verdict.EQUAL:
                self.undo(mark)
                return True
            self.undo(mark)
            if isinstance(forced_leaf, core.DataValue):
                for _, _, made in self.offered(forced_leaf, None, loc):
                    mark = self.mark()
                    if self.unify(made, needed, loc) is Verdict.EQUAL:
                        self.undo(mark)
                        return True
                    self.undo(mark)
        return False

    def unify_function_non_context(
        self, actual: core.PiValue, expected: core.PiValue, loc: Loc
    ) -> Wrap:
        """Unify parameter types and return type of two function types,
        ignoring their trailing `{...}` context slots."""
        act_regular, act_impl = core.split_params(actual.node.params)
        exp_regular, exp_impl = core.split_params(expected.node.params)
        if (
            len(act_regular) != len(exp_regular)
            or actual.node.has_round_pack != expected.node.has_round_pack
        ):
            raise UserError(
                loc,
                "type-mismatch",
                f"expected {core.describe(expected)}, found {core.describe(actual)}",
            )
        wraps: list[Wrap] = []
        env_act, env_exp = actual.env, expected.env
        for ap, ep in zip(act_regular, exp_regular, strict=True):
            if (ap.is_square, ap.name.is_static) != (ep.is_square, ep.name.is_static):
                raise UserError(
                    loc,
                    "type-mismatch",
                    f"expected {core.describe(expected)}, found {core.describe(actual)}",
                )
            at = self.run(
                lambda ap=ap, env_act=env_act: core.evaluate(ap.type, env_act), loc
            )
            et = self.run(
                lambda ep=ep, env_exp=env_exp: core.evaluate(ep.type, env_exp), loc
            )
            wraps.append(self.same(at, et, loc))
            var = core.NVar(
                core.Name(ap.name.text), pending=not core.is_type_former(at)
            )
            env_act = core.bind(env_act, ap.name, var)
            env_exp = core.bind(env_exp, ep.name, var)
        if act_impl is not None:
            env_act = core.bind(env_act, act_impl.name, core.NVar(core.Name("$act_c")))
        if exp_impl is not None:
            env_exp = core.bind(env_exp, exp_impl.name, core.NVar(core.Name("$exp_c")))
        ares = self.run(lambda: core.evaluate(actual.node.result, env_act), loc)
        eres = self.run(lambda: core.evaluate(expected.node.result, env_exp), loc)
        wraps.append(self.same(ares, eres, loc))
        return compose(wraps)

    def coerce_function(
        self,
        term: core.Term,
        actual: core.PiValue,
        expected: core.PiValue,
        ctx: Context,
        loc: Loc,
    ) -> core.Term:
        """Return `term` directly when contexts match, or synthesize a small
        eta-wrapper mapping `expected`'s context to `actual`'s."""
        act_regular, act_impl = core.split_params(actual.node.params)
        exp_regular, exp_impl = core.split_params(expected.node.params)
        env_act, env_exp = actual.env, expected.env
        lam_params: list[core.Param] = []
        call_args: list[core.Term] = []
        for index, (ap, ep) in enumerate(zip(act_regular, exp_regular, strict=True)):
            pt = self.run(
                lambda ep=ep, env_exp=env_exp: core.evaluate(ep.type, env_exp), loc
            )
            pname = core.Name(f"$c{index}", is_static=ep.name.is_static)
            lam_params.append(core.Param(pname, core.quote(pt), ep.is_square, False))
            call_args.append(core.Var(pname))
            var = core.NVar(pname, pending=not core.is_type_former(pt))
            env_act = core.bind(env_act, ap.name, var)
            env_exp = core.bind(env_exp, ep.name, var)
        act_ctx = (
            self.run(lambda: core.evaluate(act_impl.type, env_act), loc)
            if act_impl is not None
            else core.UNIT
        )
        exp_ctx = (
            self.run(lambda: core.evaluate(exp_impl.type, env_exp), loc)
            if exp_impl is not None
            else core.UNIT
        )
        mark = self.mark()
        if self.unify(act_ctx, exp_ctx, loc) is Verdict.EQUAL:
            return term
        self.undo(mark)
        wrap_ctx = Context(ctx.module, ctx.name, env=ctx.env)
        if not core.is_unit(exp_ctx):
            c_name = core.Name("$ctx")
            lam_params.append(core.Param(c_name, core.quote(exp_ctx), False, True))
            c_var = core.NVar(c_name, pending=True)
            wrap_ctx = wrap_ctx.bind(
                Local("_", c_name, exp_ctx, is_instance=True, is_context=True),
                c_var,
            )
            if exp_impl is not None:
                env_exp = core.bind(env_exp, exp_impl.name, c_var)
        if not core.is_unit(act_ctx):
            fits = self.instances_for(act_ctx, wrap_ctx, loc, 0, lambda: True)
            if len(fits) != 1:
                raise UserError(
                    loc,
                    "type-mismatch",
                    f"expected {core.describe(expected)}, found {core.describe(actual)}",
                )
            call_args.append(fits[0]())
        elif act_impl is not None:
            call_args.append(core.Lit(None, "unit"))
        res_type = self.run(lambda: core.evaluate(expected.node.result, env_exp), loc)
        sig = core.Pi(
            tuple(lam_params), core.quote(res_type), expected.node.has_round_pack
        )
        if isinstance(term, core.Var | core.Def | core.Prim):
            return core.Lam(
                sig, core.App(term, tuple(call_args), loc), f"{ctx.name}.lambda", loc
            )
        fn_name = core.Name("$fn")
        self.binders[fn_name] = LetBinder(term)
        body = core.App(core.Var(fn_name), tuple(call_args), loc)
        return core.Let(fn_name, term, core.Lam(sig, body, f"{ctx.name}.lambda", loc))

    def same(self, actual: core.Value, expected: core.Value, loc: Loc) -> Wrap:
        """Require two types to be the same. Where that is stuck on a value
        each copy knows, the answer is left to the copies."""
        match self.unify(actual, expected, loc):
            case Verdict.EQUAL:
                return lambda term: term
            case Verdict.STUCK:
                left, right = core.quote(actual), core.quote(expected)
                return lambda term: core.Same(left, right, loc, term)
            case Verdict.DIFFERENT:
                raise UserError(
                    loc,
                    "type-mismatch",
                    f"expected {core.describe(expected)}, found"
                    f" {core.describe(actual)}",
                )

    def require_static(
        self,
        term: core.Term,
        loc: Loc,
        *,
        allow_runtime: frozenset[core.Name] = frozenset(),
    ) -> None:
        step = first_step(term, runs_only_in_the_program)
        if step is not None:
            raise UserError(
                loc,
                "not-comptime",
                f"a type depends on this, so it is worked out while compiling,"
                f" where {step_text(step)} cannot run",
            )
        self.demand_term(term, allow_runtime, loc)

    def demand_term(
        self, term: core.Term, bound: frozenset[core.Name], loc: Loc
    ) -> None:
        """Demand every free name in `term` static, rejecting only the `IO`
        leaf of a mixed `{..., IO}` context rather than its pure peers."""
        match term:
            case core.Var(name=name):
                if name not in bound:
                    self.demand(name, loc)
            case core.Def() | core.Lit() | core.Prim():
                pass
            case core.Split(left_type=lt, right_type=rt, receiver=receiver, side=side):
                self.demand_term(lt, bound, loc)
                self.demand_term(rt, bound, loc)
                root = split_root_var(receiver)
                if root is not None and root in bound:
                    return
                side_type = lt if side == 0 else rt
                if term_has_io(side_type):
                    raise UserError(
                        loc,
                        "not-comptime",
                        "a type depends on this, so it is worked out while compiling,"
                        " where an effectful call cannot run",
                    )
                if root is None or not isinstance(
                    self.binders.get(root), ContextBinder
                ):
                    self.demand_term(receiver, bound, loc)
            case core.Join(left_type=lt, right_type=rt, left=left, right=right):
                for part in (lt, rt, left, right):
                    self.demand_term(part, bound, loc)
            case core.Lam(signature=signature, body=body, self_name=self_name):
                if self_name is not None:
                    bound = bound | {self_name}
                inner = self.demand_params(signature.params, bound, loc)
                self.demand_term(signature.result, inner, loc)
                self.demand_term(body, inner, loc)
            case core.Pi(params=params, result=result):
                inner = self.demand_params(params, bound, loc)
                self.demand_term(result, inner, loc)
            case (
                core.App(function=function, arguments=arguments)
                | core.Await(function=function, arguments=arguments)
            ):
                self.demand_term(function, bound, loc)
                for arg in arguments:
                    self.demand_term(arg, bound, loc)
            case core.Data(cases=cases):
                for case in cases:
                    inner = bound
                    for decl in case.fields:
                        self.demand_term(decl.type, inner, loc)
                        inner = inner | {decl.name}
            case core.Make(type=type_, fields=fields):
                self.demand_term(type_, bound, loc)
                for item in fields:
                    self.demand_term(item, bound, loc)
            case core.Project(receiver=receiver):
                self.demand_term(receiver, bound, loc)
            case core.Match(scrutinee=scrutinee, arms=arms):
                self.demand_term(scrutinee, bound, loc)
                for arm in arms:
                    self.demand_term(arm.body, bound | frozenset(arm.names), loc)
            case core.If(
                condition=condition, consequence=consequence, alternative=alternative
            ):
                for part in (condition, consequence, alternative):
                    self.demand_term(part, bound, loc)
            case core.Let(name=name, value=value, body=body):
                self.demand_term(value, bound, loc)
                self.demand_term(body, bound | {name}, loc)
            case core.Same(left=left, right=right, body=body):
                for part in (left, right, body):
                    self.demand_term(part, bound, loc)
            case core.With(bindings=bindings, body=body):
                for _, value in bindings:
                    self.demand_term(value, bound, loc)
                self.demand_term(body, bound | frozenset(n for n, _ in bindings), loc)
            case core.MetaTerm(meta=meta):
                if meta.term is not None:
                    self.demand_term(meta.term, bound, loc)

    def demand_params(
        self, params: tuple[core.Param, ...], bound: frozenset[core.Name], loc: Loc
    ) -> frozenset[core.Name]:
        for param in params:
            self.demand_term(param.type, bound, loc)
            bound = bound | {param.name}
        return bound

    def demand(self, name: core.Name, loc: Loc) -> None:
        """Make `name` static: a type mentions it."""
        if name.is_static:
            return
        match self.binders.get(name):
            case ContextBinder():
                raise UserError(
                    loc,
                    "not-comptime",
                    "a type depends on this, so it is worked out while compiling,"
                    " where an effectful call cannot run",
                )
            case ParamBinder(owner=owner):
                if owner is not None and owner.observed:
                    raise UserError(
                        loc,
                        "not-comptime",
                        f"a type mentions {name.text} here, which makes it"
                        f" static; {owner.definition.name} is used in its own"
                        " definition, so its first line must show that: by a"
                        " later parameter's type or the result type",
                    )
                name.is_static = True
            case LetBinder(value=value):
                name.is_static = True
                self.require_static(value, loc)
            case ArmBinder(scrutinee=scrutinee):
                name.is_static = True
                self.require_static(scrutinee, loc)
            case None:
                pass


#
# Pattern matching
#


@dataclass
class Row:
    """An arm, at one point of the decision tree: the patterns it still
    tests, each against a name that holds part of the subject, and the
    names its patterns have bound."""

    tests: list[tuple[core.Name, ast.PatternNode]]
    bound: list[tuple[str, core.Name]]
    arm: int


@dataclass
class Matcher:
    """Compile a `match` into nested tests of one case or literal each,
    checking that the arms cover every value and that each can be reached."""

    elaborator: Elaborator
    expr: ast.MatchExpr
    # The type the match is expected to have. Where it must have it, each
    # arm is held to that type on its own.
    expected: Expected | None
    types: dict[core.Name, core.Value] = field(default_factory=dict)
    named: dict[int, tuple[core.DataValue, int]] = field(default_factory=dict)
    result: core.Value | None = None
    reached: set[int] = field(default_factory=set)

    def compile(self, ctx: Context) -> tuple[core.Term, core.Value]:
        subject, subject_type = self.elaborator.infer(self.expr.subject, ctx)
        name = core.Name("$subject")
        self.types[name] = subject_type
        inner = self.elaborator.bind_let(
            ctx, Local(occurrence_text(name), name, subject_type), subject
        )
        rows = [
            Row([(name, arm.pattern)], [], index)
            for index, arm in enumerate(self.expr.arms)
        ]
        forced_subject = core.force(subject_type)
        if (
            not rows
            and isinstance(forced_subject, core.DataValue)
            and forced_subject.node.kind == "enum"
            and not forced_subject.node.cases
        ):
            tree: core.Term = core.Match(core.Var(name), ())
        else:
            tree = self.rows(rows, inner, "some value")
        for index, arm in enumerate(self.expr.arms):
            if index not in self.reached:
                raise UserError(
                    arm.loc,
                    "unreachable-arm",
                    "no value reaches this arm: the arms before it take them all",
                )
        if self.expected is not None and self.expected.is_required:
            # What an arm's pattern binds is gone after the match, so no
            # square argument around it may have been inferred to hold one.
            bound = set(self.types) - {name}
            if bound & set(core.free_names(core.quote(self.expected.type))):
                raise UserError(
                    self.expr.loc,
                    "type-mismatch",
                    "the type of this match depends on a value one of its"
                    " patterns binds",
                )
            return core.Let(name, subject, tree), self.expected.type
        return core.Let(name, subject, tree), self.result or core.NEVER

    def rows(self, rows: list[Row], ctx: Context, uncovered: str) -> core.Term:
        if not rows:
            raise UserError(
                self.expr.loc,
                "non-exhaustive-match",
                f"this match has no arm for {uncovered}",
            )
        rows = [self.without_bindings(row) for row in rows]
        first = rows[0]
        if not first.tests:
            return self.arm(first, ctx)
        occurrence, pattern = first.tests[0]
        subject_type = core.force(self.types[occurrence])
        match pattern:
            case ast.LiteralPattern(value=None):
                if (
                    self.elaborator.unify(subject_type, core.UNIT, pattern.loc)
                    is not Verdict.EQUAL
                ):
                    raise UserError(
                        pattern.loc,
                        "pattern-mismatch",
                        f"this pattern is of unit, and the value is a"
                        f" {core.describe(subject_type)}",
                    )
                return self.rows(
                    [self.without_test(row, occurrence) for row in rows], ctx, uncovered
                )
            case ast.LiteralPattern(value=bool()):
                if (
                    self.elaborator.unify(subject_type, core.BOOL, pattern.loc)
                    is not Verdict.EQUAL
                ):
                    raise UserError(
                        pattern.loc,
                        "pattern-mismatch",
                        f"this pattern is of bool, and the value is a"
                        f" {core.describe(subject_type)}",
                    )
                return core.If(
                    core.Var(occurrence),
                    self.rows(self.literal_rows(rows, occurrence, True), ctx, "true"),
                    self.rows(self.literal_rows(rows, occurrence, False), ctx, "false"),
                )
            case ast.LiteralPattern(value=value):
                test = self.elaborator.check(
                    ast.BinaryExpr(
                        loc=pattern.loc,
                        operator="==",
                        left=ast.NameExpr(
                            loc=pattern.loc, name=occurrence_text(occurrence)
                        ),
                        right=ast.LiteralExpr(loc=pattern.loc, value=value),
                    ),
                    core.BOOL,
                    ctx,
                )
                return core.If(
                    test,
                    self.rows(
                        self.literal_rows(rows, occurrence, value), ctx, uncovered
                    ),
                    self.rows(
                        self.literal_rows(rows, occurrence, Other(value)),
                        ctx,
                        "every other value",
                    ),
                )
            case ast.DataPattern():
                if not isinstance(subject_type, core.DataValue):
                    raise UserError(
                        pattern.loc,
                        "pattern-mismatch",
                        f"this pattern is of a struct or enum, and the value is"
                        f" a {core.describe(subject_type)}",
                    )
                return self.cases(rows, occurrence, subject_type, ctx)
            case _:
                raise InternalError("a binding pattern was left in a row", pattern.loc)

    def cases(
        self, rows: list[Row], occurrence: core.Name, data: core.DataValue, ctx: Context
    ) -> core.Term:
        """One arm for each case of `data`, binding its fields to new names."""
        arms: list[core.Arm] = []
        scrutinee = core.Var(occurrence)
        for case, shape in enumerate(data.node.cases):
            inner = ctx
            names: list[core.Name] = []
            field_env = data.env
            for decl in shape.fields:
                field_type = self.elaborator.run(
                    lambda decl=decl, field_env=field_env: core.evaluate(
                        decl.type, field_env
                    ),
                    self.expr.loc,
                )
                name = core.Name(decl.text, is_static=decl.name.is_static)
                self.types[name] = field_type
                self.elaborator.binders[name] = ArmBinder(scrutinee)
                variable = core.NVar(name, pending=not core.is_type_former(field_type))
                field_env = core.bind(field_env, decl.name, variable)
                inner = inner.bind(
                    Local(occurrence_text(name), name, field_type), variable
                )
                names.append(name)
            kept = [
                found
                for row in rows
                if (found := self.case_row(row, occurrence, data, case, names, ctx))
                is not None
            ]
            uncovered = (
                f"{core.describe(data)}.{shape.name}"
                if data.node.kind == "enum"
                else core.describe(data)
            )
            arms.append(core.Arm(tuple(names), self.rows(kept, inner, uncovered)))
        return core.Match(scrutinee, tuple(arms))

    def case_row(
        self,
        row: Row,
        occurrence: core.Name,
        data: core.DataValue,
        case: int,
        names: list[core.Name],
        ctx: Context,
    ) -> Row | None:
        """`row` as it stands once `occurrence` is known to be `case`."""
        tests: list[tuple[core.Name, ast.PatternNode]] = []
        for tested, pattern in row.tests:
            if tested is not occurrence:
                tests.append((tested, pattern))
                continue
            if not isinstance(pattern, ast.DataPattern):
                raise UserError(
                    pattern.loc,
                    "pattern-mismatch",
                    f"the value is a {core.describe(data)}, which this pattern"
                    " is not of",
                )
            if self.pattern_case(pattern, data, ctx) != case:
                return None
            shape = data.node.cases[case]
            position = {decl.text: index for index, decl in enumerate(shape.fields)}
            require_distinct(
                ((fp.name, fp.loc) for fp in pattern.fields or ()), "field"
            )
            for field_pattern in pattern.fields or ():
                if field_pattern.name not in position:
                    raise UserError(
                        field_pattern.loc,
                        "field-mismatch",
                        f"{shape.name} has no field {field_pattern.name}",
                    )
                tests.append(
                    (names[position[field_pattern.name]], field_pattern.pattern)
                )
        return Row(tests, list(row.bound), row.arm)

    def pattern_case(
        self, pattern: ast.DataPattern, data: core.DataValue, ctx: Context
    ) -> int:
        """Which case of `data` the pattern names, having checked that it
        names `data` at all."""
        elaborator = self.elaborator
        if id(pattern) not in self.named:
            _, named, case = elaborator.constructed(pattern.type, ctx)
            self.named[id(pattern)] = named, case
        named, case = self.named[id(pattern)]
        if elaborator.unify(named, data, pattern.loc) is not Verdict.EQUAL:
            raise UserError(
                pattern.loc,
                "pattern-mismatch",
                f"this pattern is of {core.describe(named)}, and the value is a"
                f" {core.describe(data)}",
            )
        return case

    def literal_rows(
        self, rows: list[Row], occurrence: core.Name, value: object
    ) -> list[Row]:
        """The rows that still stand once `occurrence` is known to be
        `value`, or to be none of the values tried when it is an `Other`."""
        kept: list[Row] = []
        for row in rows:
            tests: list[tuple[core.Name, ast.PatternNode]] = []
            stands = True
            for tested, pattern in row.tests:
                if tested is not occurrence:
                    tests.append((tested, pattern))
                elif not isinstance(pattern, ast.LiteralPattern):
                    raise UserError(
                        pattern.loc,
                        "pattern-mismatch",
                        "this pattern is not of the value's type",
                    )
                elif isinstance(value, Other):
                    matches = not same_pattern_value(pattern.value, value.value)
                    stands = stands and matches
                    if matches:
                        tests.append((tested, pattern))
                else:
                    stands = stands and same_pattern_value(pattern.value, value)
            if stands:
                kept.append(Row(tests, list(row.bound), row.arm))
        return kept

    def without_bindings(self, row: Row) -> Row:
        """A name binds what it meets, and `_` meets anything: neither tests."""
        tests: list[tuple[core.Name, ast.PatternNode]] = []
        bound = list(row.bound)
        for occurrence, pattern in row.tests:
            match pattern:
                case ast.WildcardPattern():
                    pass
                case ast.BindPattern(name=text):
                    if any(text == seen for seen, _ in bound):
                        raise UserError(
                            pattern.loc,
                            "duplicate-name",
                            f"this pattern binds {text} twice",
                        )
                    bound.append((text, occurrence))
                case _:
                    tests.append((occurrence, pattern))
        return Row(tests, bound, row.arm)

    def without_test(self, row: Row, occurrence: core.Name) -> Row:
        return Row(
            [test for test in row.tests if test[0] is not occurrence],
            row.bound,
            row.arm,
        )

    def arm(self, row: Row, ctx: Context) -> core.Term:
        self.reached.add(row.arm)
        for text, occurrence in row.bound:
            ctx = replace(
                ctx,
                scope=(Local(text, occurrence, self.types[occurrence]), ctx.scope),
            )
        body = self.expr.arms[row.arm].body
        if self.expected is not None and self.expected.is_required:
            return self.elaborator.check(body, self.expected.type, ctx)
        if self.result is None or is_never(self.result):
            term, type_ = self.elaborator.infer(body, ctx, self.expected)
            escaping = {occurrence for _, occurrence in row.bound}
            if escaping & set(core.free_names(core.quote(type_))):
                raise UserError(
                    body.loc,
                    "type-mismatch",
                    "the type of this arm depends on a value its pattern binds",
                )
            self.result = type_
            return term
        return self.elaborator.check(body, self.result, ctx)


@dataclass(frozen=True)
class Other:
    """Any value but `value`."""

    value: object


#
# Helpers
#


SEARCH_DEPTH = 32
STDLIB_NAMESPACES = frozenset(("prelude", "std"))

# What `include_bytes` gives: a `Span(u8)`.
BYTE_SPAN = core.PrimValue(core.TYPE_PRIMITIVES["Span"], (core.builtin_type("u8"),))


def is_stdlib_module(name: str) -> bool:
    return name.split(".", 1)[0] in STDLIB_NAMESPACES


def last_name(module: str) -> str:
    return module.rsplit(".", 1)[-1]


def likely(type_: core.Value | None) -> Expected | None:
    """`type_` as what an expression is likely, not bound, to have."""
    return Expected(type_) if type_ is not None else None


def as_terms(terms: list[core.Term | None]) -> tuple[core.Term, ...]:
    """The arguments of a call once none waits to be checked."""
    return tuple(cast(list[core.Term], terms))


def written_fields(made: ast.ExprNode | None) -> dict[str, ast.ExprNode] | None:
    """The fields that `made` writes, when it is a construction, alone or
    as what a block or a function with only a square pack gives."""
    match made:
        case ast.ConstructionExpr(fields=fields):
            return {init.name: init.value for init in fields}
        case ast.LambdaExpr(round=None, body=body) | ast.LetExpr(body=body):
            return written_fields(body)
        case _:
            return None


def is_open_goal(goal: core.Value) -> bool:
    """Whether a typeclass is asked for with none of its arguments known
    yet, so that every instance of it would fit."""
    goal = core.force(goal)
    if not isinstance(goal, core.DataValue) or goal.node.maker is None:
        return False
    arguments: list[core.Value] = []
    maker: core.Lam | None = goal.node.maker
    while maker is not None:
        for param in maker.signature.params:
            found = core.lookup_opt(goal.env, param.name)
            if found is not None:
                arguments.append(core.force(found))
        maker = maker.maker
    return bool(arguments) and all(
        isinstance(argument, core.MetaValue) for argument in arguments
    )


def is_builtin(term: core.Term) -> bool:
    """Whether `term` is an intrinsic or extern, or a binding of one."""
    if isinstance(term, core.Def):
        return isinstance(term.definition.term, core.Prim)
    return isinstance(term, core.Prim)


def occurrence_text(name: core.Name) -> str:
    """A name no program can write, for a part of a match's subject."""
    return f"${id(name)}"


def is_continuation(type_: core.Value) -> bool:
    type_ = core.force(type_)
    return (
        isinstance(type_, core.PrimValue)
        and type_.primitive is core.TYPE_PRIMITIVES["Cont"]
    )


def is_never(type_: core.Value) -> bool:
    type_ = core.force(type_)
    return type_ is core.NEVER or (
        isinstance(type_, core.PrimValue) and type_.primitive is core.NEVER.primitive
    )


def compose(wraps: list[Wrap]) -> Wrap:
    def wrap(term: core.Term) -> core.Term:
        for each in wraps:
            term = each(term)
        return term

    return wrap


def fitting_function_type(
    expr: ast.LambdaExpr, hint: core.Value | None
) -> core.PiValue | None:
    """`hint` when it is a function type with `expr`'s packs."""
    hint = core.force(hint) if hint is not None else None
    has_round_pack = expr.round is not None
    round_params = expr.round or ()
    if isinstance(hint, core.PiValue):
        regular, _ = core.split_params(hint.node.params)
        if (
            hint.node.has_round_pack == has_round_pack
            and len(regular) == len(expr.square) + len(round_params)
            and sum(p.is_square for p in regular) == len(expr.square)
        ):
            return hint
    return None


def require_written_types(expr: ast.LambdaExpr, hint: core.Value) -> None:
    """A function takes no parameter's type from a function type that its
    packs do not fit."""
    all_params = (*expr.square, *(expr.round or ()))
    if isinstance(core.force(hint), core.PiValue) and any(
        param.type is None for param in all_params
    ):
        raise UserError(
            expr.loc,
            "type-mismatch",
            f"expected {core.describe(hint)}, found a function with other parameters",
        )


def array_element(hint: core.Value | None) -> core.Value | None:
    hint = core.force(hint) if hint is not None else None
    if (
        isinstance(hint, core.PrimValue)
        and hint.primitive is core.TYPE_PRIMITIVES["Arr"]
        and len(hint.arguments) == 2
    ):
        return hint.arguments[0]
    return None


def deferral(argument: ast.ExprNode, param_type: core.Value) -> int | None:
    """Whether an argument waits for the others to settle its type."""
    forced = core.force(param_type)
    if isinstance(forced, core.MetaValue) and is_numeric_literal_expr(argument):
        return 0
    if isinstance(argument, ast.LambdaExpr) and any(
        p.type is None for p in (*argument.square, *(argument.round or ()))
    ):
        return 1
    return None


def number_may_fit(number: Deferred) -> bool:
    type_ = core.force(number.type)
    if isinstance(type_, core.MetaValue):
        return True
    scalar = core.scalar_name(type_)
    return scalar is not None and numeric_literal_matches(number.argument, scalar)


def is_numeric_literal_expr(node: ast.ExprNode) -> bool:
    match node:
        case ast.LiteralExpr(value=int() | float() as value):
            return not isinstance(value, bool)
        case ast.UnaryExpr(operator="-" | "~", operand=operand):
            return is_numeric_literal_expr(operand)
        case ast.BinaryExpr(operator=operator, left=left, right=right):
            return (
                operator in vocab.BINARY_CLASSES
                and is_numeric_literal_expr(left)
                and is_numeric_literal_expr(right)
            )
        case _:
            return False


def numeric_literal_matches(node: ast.ExprNode, target: str | None) -> bool:
    match node:
        case ast.LiteralExpr(value=bool()):
            return False
        case ast.LiteralExpr(value=int()):
            return target in vocab.INTEGERS
        case ast.LiteralExpr(value=float()):
            return target in vocab.FLOATS
        case ast.UnaryExpr(operator="-" | "~", operand=operand):
            return numeric_literal_matches(operand, target)
        case ast.BinaryExpr(operator=operator, left=left, right=right):
            return (
                operator in vocab.BINARY_CLASSES
                and numeric_literal_matches(left, target)
                and numeric_literal_matches(right, target)
            )
        case _:
            return False


def same_pattern_value(left: object, right: object) -> bool:
    return type(left) is type(right) and left == right


def require_distinct(names: Iterable[tuple[str, Loc]], what: str) -> None:
    seen: set[str] = set()
    for name, loc in names:
        if name in seen:
            raise UserError(loc, "duplicate-name", f"duplicate {what} {name}")
        seen.add(name)


def check_used_params(
    syntax_params: tuple[ast.Param, ...],
    core_params: tuple[core.Param, ...],
    result: core.Term,
    body: core.Term,
    ctx_param: core.Param | None = None,
) -> None:
    """Every named parameter must be referenced in a later parameter type, the
    curly context type, the result type, or the body (including `_ = p;` or
    `Phantom(p)`)."""
    used: set[core.Name] = set(core.free_names(body)) | set(core.free_names(result))
    if ctx_param is not None:
        used.update(core.free_names(ctx_param.type))
    for ast_param, core_param in reversed(
        list(zip(syntax_params, core_params, strict=True))
    ):
        if (
            ast_param.name is not None
            and not ast_param.name.startswith("$")
            and core_param.name not in used
        ):
            raise UserError(
                ast_param.loc,
                "unused-parameter",
                f"parameter `{ast_param.name}` is never used; name it `_`,"
                f" consume it with `_ = {ast_param.name};`, or carry it in"
                f" `Phantom({ast_param.name})`",
            )
        used.update(core.free_names(core_param.type))


def data_nodes(value: core.Value) -> Iterator[core.Data]:
    """The nominal types that `value` is made of."""
    value = core.force(value)
    match value:
        case core.DataValue(node=node, env=env):
            yield node
            maker = node.maker
            while maker is not None:
                for param in maker.signature.params:
                    found = core.lookup_opt(env, param.name)
                    if found is not None:
                        yield from data_nodes(found)
                maker = maker.maker
        case core.PrimValue(arguments=arguments):
            for argument in arguments:
                yield from data_nodes(argument)
        case core.PiValue(node=node, env=env):
            inner, _, param_types = core.open_params(node.params, env)
            for pt in param_types:
                yield from data_nodes(pt)
            yield from data_nodes(core.evaluate(node.result, inner))
        case core.MakeValue(type=type_, fields=fields):
            yield from data_nodes(type_)
            for item in fields:
                yield from data_nodes(item)
        case _:
            pass


def collect_context_leaf_vars(
    term: core.Term, square_names: set[core.Name], out: set[core.Name]
) -> None:
    match term:
        case core.Var(name=name) if name in square_names:
            out.add(name)
        case core.App(function=core.Prim(primitive=prim), arguments=(left, right)) if (
            prim is core.TYPE_PRIMITIVES["And"]
        ):
            collect_context_leaf_vars(left, square_names, out)
            collect_context_leaf_vars(right, square_names, out)
        case _:
            pass


def context_leaves(value: core.Value) -> list[core.Value]:
    value = core.force(value)
    if core.is_unit(value):
        return []
    if core.is_and(value):
        assert isinstance(value, core.PrimValue)
        return [
            *context_leaves(value.arguments[0]),
            *context_leaves(value.arguments[1]),
        ]
    return [value]


def context_leaves_without_meta(
    value: core.Value, target: core.Meta
) -> list[core.Value]:
    return [
        leaf
        for leaf in context_leaves(value)
        if not (isinstance(leaf, core.MetaValue) and leaf.meta is target)
    ]


def find_open_context_meta(
    value: core.Value, accums: dict[core.Meta, ContextAccum]
) -> core.Meta | None:
    for leaf in context_leaves(value):
        if isinstance(leaf, core.MetaValue) and leaf.meta in accums:
            return leaf.meta
    return None


def has_io(value: core.Value) -> bool:
    return any(core.is_io(leaf) for leaf in context_leaves(value))


def term_has_io(term: core.Term) -> bool:
    match term:
        case core.Prim(primitive=prim):
            return prim is core.IO.primitive
        case core.App(function=core.Prim(primitive=prim), arguments=(left, right)) if (
            prim is core.TYPE_PRIMITIVES["And"]
        ):
            return term_has_io(left) or term_has_io(right)
        case core.MetaTerm(meta=meta) if meta.term is not None:
            return term_has_io(meta.term)
        case _:
            return False


def split_root_var(term: core.Term) -> core.Name | None:
    while isinstance(term, core.Split):
        term = term.receiver
    return term.name if isinstance(term, core.Var) else None


def contains_function(
    type_: core.Value, active: list[tuple[core.Data, core.Env]] | None = None
) -> bool:
    """Whether `type_` is or holds a function type (so reading a data field
    of that type from a second-class context binding could leak a handler)."""
    type_ = core.force(type_)
    match type_:
        case core.PiValue():
            return True
        case core.PrimValue(arguments=arguments):
            return any(contains_function(a, active) for a in arguments)
        case core.DataValue(node=node, env=env):
            seen = active if active is not None else []
            if len(seen) >= 16 or any(n is node for n, _ in seen):
                return False
            seen.append((node, env))
            try:
                return any(
                    contains_function(field_type, seen)
                    for case in range(len(node.cases))
                    for _, field_type, _ in core.field_types(type_, case)
                )
            except core.Incomplete:
                return False
            finally:
                seen.pop()
        case _:
            return False


# A call or an `await`: what a term does when it is run.
type Step = core.App | core.Await


def first_step(term: core.Term, is_wanted: Callable[[Step], bool]) -> Step | None:
    """The first step that running `term` takes and `is_wanted` holds for.
    A function's body runs only when it is called."""
    match term:
        case core.App() | core.Await() if is_wanted(term):
            return term
        case (
            core.App(function=function, arguments=arguments)
            | core.Await(function=function, arguments=arguments)
        ):
            parts: tuple[core.Term, ...] = (function, *arguments)
        case core.Make(type=type_, fields=fields):
            parts = (type_, *fields)
        case core.Project(receiver=receiver) | core.Split(receiver=receiver):
            parts = (receiver,)
        case core.Join(left=left, right=right):
            parts = (left, right)
        case core.Match(scrutinee=scrutinee, arms=arms):
            parts = (scrutinee, *(arm.body for arm in arms))
        case core.If(
            condition=condition, consequence=consequence, alternative=alternative
        ):
            parts = (condition, consequence, alternative)
        case core.Let(value=value, body=body):
            parts = (value, body)
        case core.Same(body=body):
            parts = (body,)
        case core.With(bindings=bindings, body=body):
            parts = (*(value for _, value in bindings), body)
        case core.MetaTerm(meta=meta) if meta.term is not None:
            parts = (meta.term,)
        case _:
            parts = ()
    return next(
        (found for p in parts if (found := first_step(p, is_wanted)) is not None),
        None,
    )


def runs_only_in_the_program(step: Step) -> bool:
    """Whether `step` cannot be taken while compiling: it suspends a task or
    calls what the host supplies."""
    return isinstance(step, core.Await) or is_extern(step.function)


def is_extern(function: core.Term) -> bool:
    """Whether `function` is an extern, or is bound to one."""
    if isinstance(function, core.Def):
        function = function.definition.term or function
    match function:
        case core.Prim(primitive=core.Supplied(is_intrinsic=False)):
            return True
        case _:
            return False


def step_text(step: Step) -> str:
    """`step` as an error names it: by the function it calls, where that
    has a name."""
    match step:
        case core.Await():
            return "`await`"
        case core.App(function=core.Def(definition=definition)):
            return definition.name
        case core.App(function=core.Var(name=name)):
            return name.text
        case core.App(function=core.Prim(primitive=primitive)):
            return core.primitive_name(primitive)
        case _:
            return "this call"


def same_failed_message(error: core.SameFailed) -> str:
    left = core.describe(core.evaluate(error.node.left, error.env))
    right = core.describe(core.evaluate(error.node.right, error.env))
    return f"expected {right}, found {left}, for the values this is used with"
