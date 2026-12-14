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
from pathlib import Path
from typing import Literal, cast

from . import ast, core, vocab
from .core import Verdict
from .excepts import InternalError, UserError
from .source import File, Loc

__all__ = ["elaborate"]


#
# Public API
#


def elaborate(
    program: ast.Program, entry: str, config: vocab.BuildConfig
) -> core.Program:
    """Check every binding of every module, and name the one that `entry` is."""
    elaborator = Elaborator(select_program(program, config))
    elaborator.declare_modules()
    elaborator.synthesize_instances()
    for item in list(elaborator.items.values()):
        elaborator.type_of(item.definition, item.definition.loc)
    for item in elaborator.anonymous:
        elaborator.check_orphan(item)
    return core.Program(elaborator.entry(entry), config)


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


type Scope = tuple[Local, Scope] | None


@dataclass(frozen=True)
class Context:
    module: Module
    # What a function or a type written here is called.
    name: str
    scope: Scope = None
    env: core.Env = None

    def bind(self, local: Local, value: core.Value | core.Thunk) -> Context:
        return replace(
            self,
            scope=(local, self.scope),
            env=core.bind(self.env, local.name, value),
        )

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
class LetBinder:
    value: core.Term


@dataclass(frozen=True)
class ArmBinder:
    scrutinee: core.Term


type Binder = ParamBinder | LetBinder | ArmBinder

type Wrap = Callable[[core.Term], core.Term]


@dataclass(frozen=True)
class Goal:
    """An instance that search owes: `meta` stands for it until it is found."""

    meta: core.Meta
    type: core.Value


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


@dataclass(frozen=True)
class Candidate:
    """A value offered to search, and the path of `impl` fields into it."""

    term: core.Term
    type: core.Value
    path: tuple[int, ...]


#
# The elaborator
#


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
            for group in module.file.imports:
                imported = self.modules[group.module]
                if group.names is None:
                    self.declare_import(
                        module, group, last_name(group.module), imported
                    )
                for name in group.names or ():
                    found = self.exported(imported, name, group.loc, 0)
                    self.declare_import(module, group, name, found)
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
    ) -> None:
        if name in module.own:
            raise UserError(
                group.loc, "duplicate-name", f"{name} is bound here and imported"
            )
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
        if not isinstance(type_, core.PiValue) or type_.node.params:
            raise UserError(
                definition.loc,
                "invalid-entry",
                f"`{name}` is a function of no arguments",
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
        try:
            return check()
        finally:
            self.trail = trail

    def check_item(self, item: Item) -> None:
        assert item.syntax is not None
        item.state = "running"
        definition = item.definition
        ctx = Context(item.module, definition.name)
        value = item.syntax.value

        def checked() -> tuple[core.Term, core.Value]:
            if isinstance(value, ast.LambdaExpr):
                return self.function(value, ctx, None, item)
            return self.infer(value, ctx)

        term, type_ = self.run(checked, value.loc)
        self.require_static(term, value.loc)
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
                params, inner, _, _ = self.header(expr.params, ctx, None, None)
                if expr.result is not None:
                    result = self.check(expr.result, core.TYPE, inner)
                    predicted = self.evaluate(result, inner, expr.result.loc)
                else:
                    predicted = self.predict(expr.body, inner)
                    if predicted is None:
                        return None
                    result = core.quote(predicted)
                signature = self.signature(expr, params, result, predicted)
                return core.PiValue(signature, ctx.env)
            case _:
                return None

    def check_orphan(self, item: Item) -> None:
        """An anonymous instance is written with its typeclass or with a
        type it is for, so that no two modules can offer the same one."""
        if item.syntax is None or is_stdlib_module(item.module.name):
            return
        type_ = self.type_of(item.definition, item.definition.loc)
        local = item.module.name
        for head, path, made in self.offered(type_, None, item.definition.loc):
            if path:
                continue
            arguments = (
                [core.lookup(made.env, p.name) for p in head.maker.signature.params]
                if head.maker is not None
                else []
            )
            if head.module == local or any(
                node.module == local for a in arguments for node in data_nodes(a)
            ):
                return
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
            term, actual = self.callee(expr, ctx)
            term, actual = self.as_value(expr, term, actual, expected, ctx)
        else:
            term, actual = self.infer(expr, ctx, Expected(expected, True))
        return self.expect(term, actual, expected, expr.loc)

    def as_value(
        self,
        expr: ast.ExprNode,
        term: core.Term,
        actual: core.Value,
        expected: core.Value,
        ctx: Context,
    ) -> tuple[core.Term, core.Value]:
        """A named function where a value is expected. One with only a
        square pack is applied. One with both packs has its square pack
        inferred from the function type expected: an intrinsic then waits for
        its round pack, and any other is wrapped in a function that calls it."""
        actual, expected = core.force(actual), core.force(expected)
        if not isinstance(actual, core.PiValue) or not any(
            p.is_square for p in actual.node.params
        ):
            return term, actual
        if not actual.node.has_round_pack:
            required = Expected(expected, True)
            return self.apply_function(term, actual, (), ctx, expr.loc, required)
        if not isinstance(expected, core.PiValue):
            return term, actual
        if not is_builtin(term):
            names = [f"$e{index}" for index in range(len(expected.node.params))]
            wrapped = ast.LambdaExpr(
                loc=expr.loc,
                params=tuple(ast.Param(loc=expr.loc, name=name) for name in names),
                is_effectful=actual.node.is_effectful,
                body=ast.CallExpr(
                    loc=expr.loc,
                    function=expr,
                    arguments=tuple(
                        ast.NameExpr(loc=expr.loc, name=name) for name in names
                    ),
                ),
            )
            return self.infer(wrapped, ctx, Expected(expected, True))
        env = actual.env
        holes: list[core.Meta] = []
        goals: list[Goal] = []
        for param in actual.node.params:
            if not param.is_square:
                break
            meta = core.Meta(param.name.text)
            holes.append(meta)
            if param.is_impl:
                goals.append(Goal(meta, core.evaluate(param.type, env)))
            env = core.bind(env, param.name, core.MetaValue(meta))
        rest = replace(actual.node, params=actual.node.params[len(holes) :])
        waiting = core.PiValue(rest, env)
        self.unify(with_effect_of(waiting, expected), expected, expr.loc)
        self.solve_goals(goals, ctx, expr.loc, [], final=True)
        for hole in holes:
            if hole.term is None:
                raise UserError(
                    expr.loc, "cannot-infer", f"nothing here says what {hole.text} is"
                )
        return core.App(term, tuple(core.MetaTerm(h) for h in holes)), waiting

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
                return self.field(expr, ctx)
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
                included = load_included(expr.loc.source, expr.path, expr.loc)
                return self.literal(as_text(included, expr), None, expr.loc)
            case ast.IncludeBytesExpr():
                included = load_included(expr.loc.source, expr.path, expr.loc)
                return core.Lit(included, core.BYTES), BYTE_SPAN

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
                return core.Lit(value, float_type), core.builtin_type(float_type)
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
    ) -> tuple[core.Term, core.Value]:
        local = ctx.find(expr.name)
        term: core.Term
        if local is not None:
            term, type_ = core.Var(local.name), local.type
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
        if isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
            return self.apply_function(term, type_, (), ctx, loc, expected)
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
    ) -> tuple[core.Term, core.Value]:
        expected = fitting_function_type(expr, hint)
        if expected is None and hint is not None:
            require_written_types(expr, hint)
        params, inner, expected_env, wrap = self.header(
            expr.params, ctx, expected, owner
        )
        if not isinstance(expr.body, ast.LambdaExpr | ast.StructExpr | ast.EnumExpr):
            # A function written inside this one's body is named after it.
            inner = replace(inner, name=f"{ctx.name}.λ")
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
            signature = self.signature(expr, params, result_term, result)
            if owner is not None:
                owner.definition.type = core.PiValue(signature, ctx.env)
            body = self.check(expr.body, result, inner)
        else:
            body, result = self.infer(expr.body, inner)
            signature = self.signature(expr, params, core.quote(result), result)
        if not expr.has_round_pack:
            # With only a square pack it is applied where it is named, while
            # compiling: it is a value for each choice of its arguments.
            self.require_static(body, expr.body.loc)
        if not expr.is_effectful:
            self.require_no_effect(body, expr.body.loc)
        function = core.Lam(signature, wrap(body), ctx.name, expr.loc)
        if isinstance(body, core.Lam | core.Data) and body.maker is None:
            body.maker = function
        return function, core.PiValue(signature, ctx.env)

    def function_type(
        self, expr: ast.PiExpr, ctx: Context
    ) -> tuple[core.Term, core.Value]:
        params, inner, _, _ = self.header(expr.params, ctx, None, None)
        result = self.check(expr.result, core.TYPE, inner)
        result_type = self.evaluate(result, inner, expr.result.loc)
        return self.signature(expr, params, result, result_type), core.TYPE

    def signature(
        self,
        expr: ast.LambdaExpr | ast.PiExpr,
        params: tuple[core.Param, ...],
        result: core.Term,
        result_type: core.Value,
    ) -> core.Pi:
        """The function type that `expr` writes. A function whose result
        exists only while compiling, as a type does, runs then, as one with
        only a square pack does: it needs every argument then, and has no
        effect."""
        runs_while_compiling = not expr.has_round_pack
        if self.run(lambda: core.is_static_only(result_type), expr.loc):
            runs_while_compiling = True
            for param in params:
                param.name.is_static = True
        if expr.is_effectful and runs_while_compiling:
            raise UserError(
                expr.loc,
                "signature-mismatch",
                "a function that gives a type, or has only a square pack, runs"
                " while compiling, where nothing has an effect: it takes no `!`",
            )
        return core.Pi(params, result, expr.has_round_pack, expr.is_effectful)

    def header(
        self,
        params: tuple[ast.Param, ...],
        ctx: Context,
        expected: core.PiValue | None,
        owner: Item | None,
    ) -> tuple[tuple[core.Param, ...], Context, core.Env, Wrap]:
        """The parameters of a function or function type, and the context
        of what follows them. A parameter's type is written, or is the one
        `expected` has for it."""
        require_distinct(
            ((p.name, p.loc) for p in params if p.name is not None), "parameter"
        )
        built: list[core.Param] = []
        wraps: list[Wrap] = []
        expected_env = expected.env if expected is not None else None
        for index, param in enumerate(params):
            hinted = expected.node.params[index] if expected is not None else None
            if param.is_impl and not param.is_square:
                raise UserError(
                    param.loc,
                    "signature-mismatch",
                    "an `impl` parameter is found by search, so it goes in the"
                    " square pack",
                )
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
                is_static=param.is_square
                or is_static_only
                or (hinted is not None and hinted.name.is_static),
            )
            self.binders[name] = ParamBinder(owner)
            variable = core.NVar(name, pending=not is_static_only)
            ctx = ctx.bind(Local(text, name, type_, param.is_impl), variable)
            if hinted is not None:
                expected_env = core.bind(expected_env, hinted.name, variable)
            built.append(core.Param(name, type_term, param.is_square, param.is_impl))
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
        function, as `λ (k: i32) => λ [T: Type, impl s: Scale(T, k)] => λ (it: T) …`
        does once `k` is given, the call's arguments are what the square
        pack is inferred from."""
        callee = expr.function
        function, type_ = self.callee(callee, ctx)
        type_ = core.force(type_)
        pending = Pending(ctx, expr.loc)
        if isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
            terms, type_, _ = self.open_pack(type_, (), pending, False)
            function = core.App(function, as_terms(terms), callee.loc)
            type_ = core.force(type_)
        if isinstance(type_, core.PiValue):
            terms, result, _ = self.open_pack(type_, expr.arguments, pending, False)
            self.settle(pending, result, expected)
            called = core.App(
                function, as_terms(terms), expr.loc, type_.node.is_effectful
            )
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
            return self.name(expr, ctx, None, apply_square=False)
        if isinstance(expr, ast.CallExpr):
            return self.call(expr, ctx, None, apply_result=False)
        if isinstance(expr, ast.FieldExpr):
            module = self.module_named(expr.receiver, ctx)
            if module is not None:
                found = self.exported(module, expr.member, expr.loc, 0)
                if isinstance(found, core.Definition):
                    return core.Def(found), self.type_of(found, expr.loc)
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
        called = core.App(function, as_terms(terms), loc, type_.node.is_effectful)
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
        type, and the type of the last parameter when `awaiting` leaves that
        one to the task's continuation."""
        node, ctx, loc = type_.node, pending.ctx, pending.loc
        written = sum(not p.is_square for p in node.params) - awaiting
        if len(arguments) != written:
            raise UserError(
                loc,
                "argument-count",
                f"this takes {written} arguments, and {len(arguments)} are written",
            )
        env = type_.env
        terms: list[core.Term | None] = []
        continuation: core.Value | None = None
        remaining = iter(arguments)
        for position, param in enumerate(node.params):
            param_type = self.run(
                lambda param=param, env=env: core.evaluate(param.type, env), loc
            )
            if param.is_square:
                meta = core.Meta(param.name.text)
                terms.append(core.MetaTerm(meta))
                if param.is_impl:
                    pending.goals.append(Goal(meta, param_type))
                else:
                    pending.holes.append(meta)
                env = core.bind(env, param.name, core.MetaValue(meta))
                continue
            if awaiting and position == len(node.params) - 1:
                continuation = param_type
                break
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
            self.unify(result, expected.type, loc)
        self.solve_goals(pending.goals, ctx, loc, [], final=True)
        for hole in pending.holes:
            if hole.term is None:
                raise UserError(
                    loc, "cannot-infer", f"nothing here says what {hole.text} is"
                )

    def await_(self, expr: ast.AwaitExpr, ctx: Context) -> tuple[core.Term, core.Value]:
        call = expr.call
        callee = call.function
        function, type_ = self.callee(callee, ctx)
        type_ = core.force(type_)
        if not isinstance(type_, core.PiValue) or not any(
            not p.is_square for p in type_.node.params
        ):
            raise UserError(
                callee.loc,
                "type-mismatch",
                "`await` calls a function whose last parameter is a `Cont(T)`",
            )
        pending = Pending(ctx, expr.loc)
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
                fits = self.instances_for(
                    goal.type, ctx, loc, 0, lambda: all(map(number_may_fit, numbers))
                )
                if len(fits) == 1:
                    self.fill(goal.meta, self.found(fits[0](), loc), ctx, loc)
                    progress = True
                elif final:
                    raise self.no_instance(goal.type, len(fits), loc)

    def find_instance(self, goal: core.Value, ctx: Context, loc: Loc) -> core.Term:
        fits = self.instances_for(goal, ctx, loc, 0, lambda: True)
        if len(fits) != 1:
            raise self.no_instance(goal, len(fits), loc)
        return self.found(fits[0](), loc)

    def found(self, instance: core.Term, loc: Loc) -> core.Term:
        """An instance that search found is used while compiling, so what it
        mentions is static."""
        self.require_static(instance, loc)
        return instance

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

        meta.term = term
        meta.solution = self.run(value, loc)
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
        if is_open_goal(goal):
            return []
        for tier, first_wins in self.candidate_tiers(goal, ctx, loc):
            fits: list[Candidate] = []
            for candidate in tier:
                mark = len(self.trail)
                found = self.try_candidate(candidate, goal, ctx, loc, depth, accept)
                if found is not None:
                    fits.append(candidate)
                self.undo(mark)
            if fits:
                nearest = min(len(candidate.path) for candidate in fits)
                fits = [c for c in fits if len(c.path) == nearest]
                return [
                    lambda candidate=candidate: cast(
                        core.Term,
                        self.try_candidate(candidate, goal, ctx, loc, depth, accept),
                    )
                    for candidate in (fits[:1] if first_wins else fits)
                ]
        return []

    def candidate_tiers(
        self, goal: core.Value, ctx: Context, loc: Loc
    ) -> list[tuple[list[Candidate], bool]]:
        goal = core.force(goal)
        if not isinstance(goal, core.DataValue):
            return []
        head = goal.node
        lexical = [
            Candidate(core.Var(local.name), local.type, path)
            for local in ctx.instances()
            for found, path, _ in self.offered(local.type, None, loc)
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

    def index_instances(self, loc: Loc) -> None:
        """Enter each anonymous instance under its typeclass. One is taken
        off the list before its type is asked for, since that may search."""
        waiting: list[Item] = []
        while self.unindexed:
            item = self.unindexed.pop()
            type_ = self.instance_type(item, loc)
            if type_ is None:
                waiting.append(item)
                continue
            for head, path, _ in self.offered(type_, item.syntax, loc):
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
            definition.type = self.settled(lambda: self.predict(syntax.value, ctx))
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
        if isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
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
        if isinstance(type_, core.PiValue) and not type_.node.has_round_pack:
            env = type_.env
            arguments: list[core.Term] = []
            for param in type_.node.params:
                param_type = core.evaluate(param.type, env)
                meta = core.Meta(param.name.text)
                arguments.append(core.MetaTerm(meta))
                if param.is_impl:
                    goals.append(Goal(meta, param_type))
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
        if isinstance(candidate.term, core.Def):
            self.type_of(candidate.term.definition, loc)
        for subgoal in goals:
            fits = self.instances_for(subgoal.type, ctx, loc, depth + 1, lambda: True)
            if len(fits) != 1:
                return None
            self.fill(subgoal.meta, fits[0](), ctx, loc)
        if any(hole.term is None for hole in holes):
            return None
        return term

    def undo(self, mark: int) -> None:
        while len(self.trail) > mark:
            meta = self.trail.pop()
            meta.solution = None
            meta.term = None

    def class_method(
        self,
        class_name: str,
        field_name: str,
        operands: list[tuple[core.Term, core.Value] | ast.ExprNode],
        ctx: Context,
        loc: Loc,
    ) -> tuple[core.Term, core.Value]:
        """A call of the function that a prelude typeclass holds in
        `field_name`, for the instance that the operands' types select. An
        operand that is still syntax is a number, whose type the instance
        gives."""
        definition = self.prelude_definition(class_name)
        maker = core.force(self.value_of(definition, loc))
        assert isinstance(maker, core.LamValue)
        metas = tuple(
            core.MetaValue(core.Meta(p.name.text)) for p in maker.node.signature.params
        )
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
            param_type = core.evaluate(param.type, env)
            if isinstance(operand, tuple):
                if self.unify(operand[1], param_type, loc) is Verdict.DIFFERENT:
                    raise self.no_instance(goal, 0, loc)
            else:
                numbers.append(Deferred(terms, slot, operand, param_type, 0))
            env = core.bind(env, param.name, core.NVar(core.Name(param.name.text)))
        fits = self.instances_for(
            goal, ctx, loc, 0, lambda: all(map(number_may_fit, numbers))
        )
        if len(fits) != 1:
            raise self.no_instance(goal, len(fits), loc)
        instance = self.found(fits[0](), loc)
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
            name = core.Name(decl.name)
            self.binders[name] = ParamBinder(None)
            try:
                type_ = core.evaluate(type_term, ctx.env)
            except core.Incomplete:
                # The type is part of the one being defined.
                type_ = core.NVar(core.Name(decl.name))
            variable = core.NVar(name, pending=not core.is_static_only(type_))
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

    def make_in_written_order(
        self,
        type_term: core.Term,
        case: int,
        shape: core.Case,
        inits: tuple[ast.FieldInit, ...],
        fields: list[core.Term],
    ) -> core.Term:
        position = {decl.text: index for index, decl in enumerate(shape.fields)}
        names = {init.name: core.Name(init.name) for init in inits}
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

    def field(self, expr: ast.FieldExpr, ctx: Context) -> tuple[core.Term, core.Value]:
        module = self.module_named(expr.receiver, ctx)
        if module is not None:
            found = self.exported(module, expr.member, expr.loc, 0)
            if isinstance(found, Module):
                raise UserError(
                    expr.loc, "missing-symbol", f"{expr.member} is a module"
                )
            return self.apply_square(
                core.Def(found), self.type_of(found, expr.loc), ctx, expr.loc, None
            )
        receiver, type_ = self.infer(expr.receiver, ctx)
        type_ = core.force(type_)
        if core.unify(type_, core.TYPE) is Verdict.EQUAL:
            return self.case_value(receiver, expr, ctx)
        if isinstance(type_, core.DataValue) and type_.node.kind == "struct":
            env = type_.env
            for index, decl in enumerate(type_.node.cases[0].fields):
                if decl.text == expr.member:
                    field_type = self.run(
                        lambda decl=decl, env=env: core.evaluate(decl.type, env),
                        expr.loc,
                    )
                    return core.Project(receiver, index), field_type
                earlier = core.Project(receiver, index)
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
        inner, _, params = core.open_params(type_.node.params, type_.env)
        result = core.evaluate(type_.node.result, inner)
        if not expr.is_intrinsic and any(map(is_continuation, (*params, result))):
            raise UserError(
                expr.type.loc,
                "extern-signature",
                "an extern cannot take or return a `Cont(T)`: only Volute code"
                " resumes a task",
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
        value, value_type = self.infer(expr.value, ctx)
        text = expr.name or "_"
        name = core.Name(text)
        inner = self.bind_let(ctx, Local(text, name, value_type, expr.is_impl), value)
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
            # A number takes its type from an element that has one.
            typed = next(
                (
                    i
                    for i, e in enumerate(expr.elements)
                    if not is_numeric_literal_expr(e)
                ),
                0,
            )
            if not expr.elements:
                raise UserError(
                    expr.loc,
                    "cannot-infer",
                    "nothing here says what an empty array holds",
                )
            terms[typed], element_type = self.infer(expr.elements[typed], ctx)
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
        operator = cast(vocab.UnaryOperator, expr.operator)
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
        if expr.operator in ("and", "or"):
            left = self.check(expr.left, core.BOOL, ctx)
            right = self.check(expr.right, core.BOOL, ctx)
            if expr.operator == "and":
                return core.If(left, right, core.Lit(False, "bool")), core.BOOL
            return core.If(left, core.Lit(True, "bool"), right), core.BOOL
        operator = cast(vocab.BinaryOperator, expr.operator)
        operand_hint = hint if operator in vocab.BINARY_CLASSES else None
        left, right = self.operands(expr, ctx, operand_hint)
        if isinstance(left, tuple) and is_never(left[1]):
            return left
        if isinstance(right, tuple) and is_never(right[1]):
            if not isinstance(left, tuple):
                return right
            return core.Let(core.Name("_"), left[0], right[0]), core.NEVER
        if isinstance(left, tuple) and isinstance(right, tuple):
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
                class_name, field_name, [left, right], ctx, expr.loc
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
                test = core.If(less(first, second), true, equal())
            case ">=":
                test = core.If(less(second, first), true, equal())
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
        self, term: core.Term, actual: core.Value, expected: core.Value, loc: Loc
    ) -> core.Term:
        """`term`, of type `actual`, where an `expected` is wanted. A function
        with no effect is taken where one that may have one is wanted."""
        if is_never(actual):
            return term
        return self.same(with_effect_of(actual, expected), expected, loc)(term)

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

    def require_static(self, term: core.Term, loc: Loc) -> None:
        step = first_step(term, runs_only_in_the_program)
        if step is not None:
            raise UserError(
                loc,
                "not-comptime",
                f"a type depends on this, so it is worked out while compiling,"
                f" where {step_text(step)} cannot run",
            )
        for name in core.free_names(term):
            self.demand(name, loc)

    def require_no_effect(self, body: core.Term, loc: Loc) -> None:
        """A function written without `!` calls nothing that has an effect."""
        step = first_step(body, has_effect)
        if step is not None:
            raise UserError(
                step.loc or loc,
                "effect-in-pure",
                f"{step_text(step)} has an effect, and this function has none:"
                " write it `λ!`",
            )

    def demand(self, name: core.Name, loc: Loc) -> None:
        """Make `name` static: a type mentions it."""
        if name.is_static:
            return
        match self.binders.get(name):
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
                return self.rows(
                    [self.without_test(row, occurrence) for row in rows], ctx, uncovered
                )
            case ast.LiteralPattern(value=bool()):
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
            for decl, field_type, _ in core.field_types(data, case):
                name = core.Name(decl.text)
                self.types[name] = field_type
                self.elaborator.binders[name] = ArmBinder(scrutinee)
                variable = core.NVar(name, pending=not core.is_static_only(field_type))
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
                    stands = not same_pattern_value(pattern.value, value.value)
                    if stands:
                        tests.append((tested, pattern))
                else:
                    stands = same_pattern_value(pattern.value, value)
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
        case ast.LambdaExpr(has_round_pack=False, body=body) | ast.LetExpr(body=body):
            return written_fields(body)
        case _:
            return None


def is_open_goal(goal: core.Value) -> bool:
    """Whether a typeclass is asked for with none of its arguments known
    yet, so that every instance of it would fit."""
    goal = core.force(goal)
    if not isinstance(goal, core.DataValue) or goal.node.maker is None:
        return False
    arguments = [
        core.force(core.lookup(goal.env, param.name))
        for param in goal.node.maker.signature.params
    ]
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
    if (
        isinstance(hint, core.PiValue)
        and hint.node.has_round_pack == expr.has_round_pack
        and len(hint.node.params) == len(expr.params)
        and all(
            p.is_square == q.is_square
            for p, q in zip(hint.node.params, expr.params, strict=True)
        )
    ):
        return hint
    return None


def require_written_types(expr: ast.LambdaExpr, hint: core.Value) -> None:
    """A function takes no parameter's type from a function type that its
    packs do not fit."""
    if isinstance(core.force(hint), core.PiValue) and any(
        param.type is None for param in expr.params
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
    if isinstance(core.force(param_type), core.MetaValue) and is_numeric_literal_expr(
        argument
    ):
        return 0
    if isinstance(argument, ast.LambdaExpr) and any(
        p.type is None for p in argument.params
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


def data_nodes(value: core.Value) -> Iterator[core.Data]:
    """The nominal types that `value` is made of."""
    value = core.force(value)
    match value:
        case core.DataValue(node=node, env=env):
            yield node
            if node.maker is not None:
                for param in node.maker.signature.params:
                    yield from data_nodes(core.lookup(env, param.name))
        case core.PrimValue(arguments=arguments):
            for argument in arguments:
                yield from data_nodes(argument)
        case _:
            pass


def with_effect_of(actual: core.Value, expected: core.Value) -> core.Value:
    """The type `actual` of a function with no effect, as the type of one
    that may have one, where `expected` is such a type: the two are one kind
    of value in the program, and calling the first where the second is
    allowed breaks nothing."""
    actual, expected = core.force(actual), core.force(expected)
    if (
        isinstance(actual, core.PiValue)
        and isinstance(expected, core.PiValue)
        and expected.node.is_effectful
    ):
        return core.PiValue(replace(actual.node, is_effectful=True), actual.env)
    return actual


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
        case core.Project(receiver=receiver):
            parts = (receiver,)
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
        case _:
            parts = ()
    return next(
        (found for p in parts if (found := first_step(p, is_wanted)) is not None),
        None,
    )


def has_effect(step: Step) -> bool:
    return isinstance(step, core.Await) or step.is_effectful


def runs_only_in_the_program(step: Step) -> bool:
    """Whether `step` cannot be taken while compiling: it has an effect, or
    it calls what the host supplies."""
    return has_effect(step) or is_extern(step.function)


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


def select_program(program: ast.Program, config: vocab.BuildConfig) -> ast.Program:
    """Validate all `cfg(...)` predicates, filter bindings and imports, and
    drop the modules that no kept import reaches."""
    filtered = {
        name: replace(
            file,
            imports=tuple(imp for imp in file.imports if cfg_matches(imp.cfgs, config)),
            bindings=tuple(b for b in file.bindings if cfg_matches(b.cfgs, config)),
        )
        for name, file in program.modules.items()
    }
    reachable: set[str] = {
        program.entry,
        *(name for name in filtered if is_stdlib_module(name)),
    }
    queue = list(reachable)
    while queue:
        cur = queue.pop()
        for imp in filtered[cur].imports:
            if imp.module in filtered and imp.module not in reachable:
                reachable.add(imp.module)
                queue.append(imp.module)
    return ast.Program(
        program.entry,
        {name: file for name, file in filtered.items() if name in reachable},
    )


def as_text(included: bytes, expr: ast.IncludeStrExpr) -> str:
    try:
        return included.decode("utf-8")
    except UnicodeDecodeError as error:
        raise UserError(
            expr.loc,
            "include-failed",
            f"{expr.path} is not valid UTF-8: {error.reason}",
        ) from None


def load_included(file: File, path_str: str, loc: Loc) -> bytes:
    """The bytes of the file that `include_str` or `include_bytes` names."""
    rel = Path(path_str)
    if not path_str or rel.is_absolute():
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
