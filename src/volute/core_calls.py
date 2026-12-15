"""Function headers, lambdas, calls, pack opening, and `await` elaboration for Core."""

from dataclasses import dataclass, replace
from typing import Protocol

from . import ast
from .core import (
    IO,
    TYPE,
    TYPE_PRIMITIVES,
    UNIT,
    App,
    Await,
    Data,
    Def,
    Definition,
    Env,
    Lam,
    Meta,
    MetaTerm,
    MetaValue,
    Name,
    NVar,
    Param,
    Pi,
    PiValue,
    Prim,
    PrimValue,
    Split,
    Term,
    Thunk,
    Value,
    Var,
    Verdict,
)
from .core_coerce import Coercer, Wrap, compose
from .core_data import DataElaborator
from .core_demand import (
    Binder,
    ContextBinder,
    ParamBinder,
    has_io,
    is_continuation,
    require_static,
    run_eval,
)
from .core_nbe import (
    and_type,
    bind,
    convert_primitive,
    describe,
    evaluate,
    force,
    free_names,
    is_static_only,
    is_type_former,
    is_unit,
    quote,
    scalar_name,
    split_params,
)
from .core_search import (
    Context,
    ContextAccum,
    Deferred,
    Expected,
    Goal,
    InstanceSearcher,
    Local,
    OpenContext,
    Pending,
    as_terms,
    find_open_context_meta,
    is_numeric_literal_expr,
    require_distinct,
)
from .excepts import UserError
from .modules import Item, Module
from .source import Loc

__all__ = ["CallElaborator"]


#
# Public API
#


class CallHost(Protocol):
    def exported(self, module: Module, name: str, loc: Loc) -> Definition | Module: ...

    def type_of(self, definition: Definition, loc: Loc) -> Value: ...

    def predict(self, expr: ast.ExprNode, ctx: Context) -> Value | None: ...

    def check(self, expr: ast.ExprNode, expected: Value, ctx: Context) -> Term: ...

    def infer(
        self,
        expr: ast.ExprNode,
        ctx: Context,
        expected: Expected | None = None,
    ) -> tuple[Term, Value]: ...

    def name(
        self,
        expr: ast.NameExpr,
        ctx: Context,
        expected: Expected | None,
        *,
        apply_square: bool,
        as_callee: bool = False,
    ) -> tuple[Term, Value]: ...

    def apply_square(
        self,
        term: Term,
        type_: Value,
        ctx: Context,
        loc: Loc,
        expected: Expected | None,
    ) -> tuple[Term, Value]: ...

    def evaluate(self, term: Term, ctx: Context, loc: Loc) -> Value: ...


@dataclass
class CallElaborator:
    """Elaborates function definitions, `Pi` types, calls, pack inference, and `await`."""

    host: CallHost
    search: InstanceSearcher
    coerce: Coercer
    data_elab: DataElaborator
    binders: dict[Name, Binder]

    def _require_static(
        self,
        term: Term,
        loc: Loc,
        *,
        allow_runtime: frozenset[Name] = frozenset(),
    ) -> None:
        require_static(self.binders, term, loc, allow_runtime=allow_runtime)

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
        result: Value | None = None
        result_term: Term | None = None
        if expr.result is not None:
            result_term = self.host.check(expr.result, TYPE, inner)
            result = self.host.evaluate(result_term, inner, expr.result.loc)
        elif expected is not None:
            promised = expected.node.result
            result = run_eval(lambda: evaluate(promised, expected_env), expr.loc)
            result_term = quote(result)
        if result is not None and result_term is not None:
            signature = self.signature(expr, params, result_term, result, inner)
            if owner is not None:
                owner.definition.type = PiValue(signature, ctx.env)
            if isinstance(expr.body, ast.LambdaExpr):
                body_term, body_type = self.function(
                    expr.body,
                    inner,
                    result,
                    owner,
                    inherit_context=not has_round_pack,
                    is_impl_provider=is_impl_provider,
                )
                body = self.coerce.expect(
                    body_term, body_type, result, inner, expr.body.loc
                )
            elif is_impl_provider and isinstance(expr.body, ast.ConstructionExpr):
                type_term, data, case = self.data_elab.constructed(
                    expr.body.type, inner
                )
                body_term, body_type = self.data_elab.make(
                    type_term,
                    data,
                    case,
                    expr.body.fields,
                    inner,
                    expr.body.loc,
                    is_impl_provider=True,
                )
                body = self.coerce.expect(
                    body_term, body_type, result, inner, expr.body.loc
                )
            else:
                body = self.host.check(expr.body, result, inner)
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
                type_term, data, case = self.data_elab.constructed(
                    expr.body.type, inner
                )
                body, result = self.data_elab.make(
                    type_term,
                    data,
                    case,
                    expr.body.fields,
                    inner,
                    expr.body.loc,
                    is_impl_provider=True,
                )
            else:
                body, result = self.host.infer(expr.body, inner)
            signature = self.signature(expr, params, quote(result), result, inner)
        regular_core, ctx_core = split_params(params)
        if run_eval(lambda: is_static_only(result), expr.body.loc):
            self._require_static(body, expr.body.loc)
        elif not has_round_pack:
            # Square-only functions with a curly pack may receive a run-time
            # instance, so only outer names and static-only results are forced
            # static here; types inside `body` still demand what they mention.
            allow: frozenset[Name] = (
                frozenset({ctx_core.name}) if ctx_core is not None else frozenset()
            )
            self._require_static(body, expr.body.loc, allow_runtime=allow)
        check_used_params(
            (*expr.square, *(expr.round or ())),
            regular_core,
            signature.result,
            body,
            ctx_core,
        )
        function = Lam(signature, wrap(body), ctx.name, expr.loc, self_name=self_name)
        if isinstance(body, Lam | Data) and body.maker is None:
            body.maker = function
        return function, PiValue(signature, ctx.env)

    def with_self(
        self, expr: ast.LambdaExpr, text: str, ctx: Context
    ) -> tuple[Context, Name]:
        """`ctx` with the name a function defined in a block calls itself by,
        of the type its first line shows."""
        name = Name(text)
        predicted = self.host.predict(expr, ctx)
        local = (
            Local(text, name, predicted)
            if predicted is not None
            else Local(text, name, UNIT, is_untyped_self=True)
        )
        return ctx.bind(local, NVar(name)), name

    def function_type(self, expr: ast.PiExpr, ctx: Context) -> tuple[Term, Value]:
        params, inner, _, _ = self.header(
            expr.square, expr.round, expr.curly or None, ctx, None, None, expr.loc
        )
        result = self.host.check(expr.result, TYPE, inner)
        result_type = self.host.evaluate(result, inner, expr.result.loc)
        return self.signature(expr, params, result, result_type, inner), TYPE

    def signature(
        self,
        expr: ast.LambdaExpr | ast.PiExpr,
        params: tuple[Param, ...],
        result: Term,
        result_type: Value,
        inner: Context,
    ) -> Pi:
        """The function type that `expr` writes. A function whose result
        exists only while compiling, as a type does, runs then, as one with
        only a square pack does: it needs every argument then, and cannot
        require `IO`."""
        runs_while_compiling = expr.round is None
        if run_eval(lambda: is_static_only(result_type), expr.loc):
            runs_while_compiling = True
            for param in params:
                param.name.is_static = True
        _, ctx_param = split_params(params)
        if ctx_param is not None:
            ctx_type = run_eval(lambda: evaluate(ctx_param.type, inner.env), expr.loc)
            if runs_while_compiling and has_io(ctx_type):
                raise UserError(
                    expr.loc,
                    "signature-mismatch",
                    "a function that gives a type, or has only a square pack,"
                    " runs while compiling and cannot require `IO`",
                )
        return Pi(params, result, expr.round is not None)

    def header(
        self,
        square: tuple[ast.Param, ...],
        round_: tuple[ast.Param, ...] | None,
        curly: tuple[ast.Param, ...] | None,
        ctx: Context,
        expected: PiValue | None,
        owner: Item | None,
        loc: Loc,
        *,
        outer_ctx: Context | None = None,
    ) -> tuple[tuple[Param, ...], Context, Env, Wrap]:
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
        built: list[Param] = []
        wraps: list[Wrap] = []
        expected_env = expected.env if expected is not None else None
        expected_regular, expected_impl = (
            split_params(expected.node.params) if expected is not None else ((), None)
        )
        for index, (param, is_square) in enumerate(all_params):
            hinted = expected_regular[index] if expected is not None else None
            hinted_type: Value | None = None
            if hinted is not None:
                promised = hinted.type
                env = expected_env
                hinted_type = run_eval(
                    lambda promised=promised, env=env: evaluate(promised, env),
                    param.loc,
                )
            if param.type is not None:
                type_term = self.host.check(param.type, TYPE, ctx)
                type_ = self.host.evaluate(type_term, ctx, param.type.loc)
                if hinted_type is not None:
                    wraps.append(self.coerce.same(type_, hinted_type, param.loc))
            elif hinted_type is not None:
                type_, type_term = hinted_type, quote(hinted_type)
            else:
                raise UserError(
                    param.loc,
                    "missing-annotation",
                    f"the type of {param.name or 'this parameter'} is not known"
                    " here; write it",
                )
            text = param.name or "_"
            static_only_type = is_static_only(type_)
            name = Name(
                text,
                is_static=is_square
                or static_only_type
                or (hinted is not None and hinted.name.is_static),
            )
            self.binders[name] = ParamBinder(owner)
            variable = NVar(name, pending=not is_type_former(type_))
            ctx = ctx.bind(Local(text, name, type_), variable)
            if hinted is not None:
                expected_env = bind(expected_env, hinted.name, variable)
            built.append(Param(name, type_term, is_square, False))
        # Curly context pack (explicit `{...}` or inherited from expected `Pi`).
        if curly is not None:
            entries: list[tuple[ast.Param, Value]] = []
            for cparam in curly:
                assert cparam.type is not None
                ct_term = self.host.check(cparam.type, TYPE, ctx)
                ct_val = self.host.evaluate(ct_term, ctx, cparam.type.loc)
                if not is_unit(ct_val):
                    entries.append((cparam, ct_val))
            if entries:
                combined = entries[0][1]
                prefixes: list[Value] = [combined]
                for _, ev in entries[1:]:
                    combined = and_type(combined, ev)
                    prefixes.append(combined)
                ctx_name = Name("$ctx")
                self.binders[ctx_name] = (
                    ContextBinder() if has_io(combined) else ParamBinder(owner)
                )
                ctx_var = NVar(ctx_name, pending=True)
                ctx = replace(ctx, env=bind(ctx.env, ctx_name, ctx_var))
                if expected_impl is not None:
                    expected_env = bind(expected_env, expected_impl.name, ctx_var)
                # Build projection terms left-to-right for left-nested And(..., e_k).
                proj_terms: list[Term] = []
                cur_term: Term = Var(ctx_name)
                for idx in range(len(entries) - 1, 0, -1):
                    lt = quote(prefixes[idx - 1])
                    rt = quote(entries[idx][1])
                    proj_terms.append(Split(lt, rt, cur_term, 1))
                    cur_term = Split(lt, rt, cur_term, 0)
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
                built.append(Param(ctx_name, quote(combined), False, True))
        elif expected_impl is not None:
            promised_ctx = expected_impl.type
            env = expected_env
            inherited_type = run_eval(
                lambda promised_ctx=promised_ctx, env=env: evaluate(promised_ctx, env),
                loc,
            )
            if not is_unit(inherited_type):
                ctx_name = Name("$ctx")
                self.binders[ctx_name] = (
                    ContextBinder() if has_io(inherited_type) else ParamBinder(owner)
                )
                ctx_var = NVar(ctx_name, pending=True)
                ctx_type_term = quote(inherited_type)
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
                expected_env = bind(expected_env, expected_impl.name, ctx_var)
                open_meta = find_open_context_meta(inherited_type, self.search.accums)
                if open_meta is not None and outer_ctx is not None:
                    accum = self.search.accums[open_meta]
                    ctx = replace(
                        ctx,
                        open_context=OpenContext(
                            accum, outer_ctx, ctx_name, ctx_type_term, ctx.env
                        ),
                    )
                built.append(Param(ctx_name, ctx_type_term, False, True))
        return tuple(built), ctx, expected_env, compose(wraps)

    def call(
        self,
        expr: ast.CallExpr,
        ctx: Context,
        expected: Expected | None,
        *,
        apply_result: bool = True,
    ) -> tuple[Term, Value]:
        """A call. Where the function has only a square pack and gives a
        function, as `lambda (k: i32) => lambda [T: Type] {s: Scale(T, k)} => lambda (it: T) …`
        does once `k` is given, the call's arguments are what the square
        pack is inferred from."""
        callee = expr.function
        function, type_ = self.callee(callee, ctx)
        type_ = force(type_)
        pending = Pending(ctx, expr.loc)
        while isinstance(type_, PiValue) and not type_.node.has_round_pack:
            terms, type_, _ = self.open_pack(type_, (), pending, False)
            function = App(function, as_terms(terms), callee.loc)
            type_ = force(type_)
        if isinstance(type_, PiValue):
            terms, result, _ = self.open_pack(type_, expr.arguments, pending, False)
            self.settle(pending, result, expected)
            called = App(function, as_terms(terms), expr.loc)
            if apply_result:
                return self.host.apply_square(called, result, ctx, expr.loc, expected)
            return called, result
        if self.search.unify(type_, TYPE, callee.loc) is Verdict.EQUAL:
            return self.conversion(function, expr, ctx)
        raise UserError(
            callee.loc, "type-mismatch", f"{describe(type_)} is not a function"
        )

    def callee(self, expr: ast.ExprNode, ctx: Context) -> tuple[Term, Value]:
        """The function of a call, whose square pack the call fills in."""
        if isinstance(expr, ast.NameExpr):
            return self.host.name(expr, ctx, None, apply_square=False, as_callee=True)
        if isinstance(expr, ast.CallExpr):
            return self.call(expr, ctx, None, apply_result=False)
        if isinstance(expr, ast.FieldExpr):
            module = self.data_elab.module_named(expr.receiver, ctx)
            if module is not None:
                found = self.host.exported(module, expr.member, expr.loc)
                if isinstance(found, Definition):
                    return Def(found), self.host.type_of(found, expr.loc)
            return self.data_elab.field(expr, ctx, None, as_callee=True)
        return self.host.infer(expr, ctx)

    def conversion(
        self, type_term: Term, expr: ast.CallExpr, ctx: Context
    ) -> tuple[Term, Value]:
        """`i64(n)`: a number type applied to a number converts it."""
        target_type = self.host.evaluate(type_term, ctx, expr.function.loc)
        target = scalar_name(target_type)
        if target is None or target == "bool" or len(expr.arguments) != 1:
            raise UserError(
                expr.loc,
                "invalid-conversion",
                f"{describe(target_type)} is a type, not a function; only a"
                " number type converts the one number it is applied to",
            )
        (argument,) = expr.arguments
        operand, operand_type = self.host.infer(argument, ctx)
        source = scalar_name(operand_type)
        if source is None or source == "bool":
            raise UserError(
                argument.loc,
                "invalid-conversion",
                f"cannot convert {describe(operand_type)} to {target}",
            )
        if source == target:
            return operand, target_type
        convert = Prim(convert_primitive(source, target))
        return App(convert, (operand,), expr.loc), target_type

    def apply_function(
        self,
        function: Term,
        type_: PiValue,
        arguments: tuple[ast.ExprNode, ...],
        ctx: Context,
        loc: Loc,
        expected: Expected | None,
    ) -> tuple[Term, Value]:
        pending = Pending(ctx, loc)
        terms, result, _ = self.open_pack(type_, arguments, pending, False)
        self.settle(pending, result, expected)
        called = App(function, as_terms(terms), loc)
        return called, result

    def open_pack(
        self,
        type_: PiValue,
        arguments: tuple[ast.ExprNode, ...],
        pending: Pending,
        awaiting: bool,
    ) -> tuple[list[Term | None], Value, Value | None]:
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
        terms: list[Term | None] = []
        continuation: Value | None = None
        remaining = iter(arguments)
        # Register any square meta of type `Type` that appears in a context slot
        # as a context accumulator so callbacks can infer effect sets order-independently.
        ctx_metas = self.context_meta_names(node)
        for position, param in enumerate(node.params):
            param_type = run_eval(
                lambda param=param, env=env: evaluate(param.type, env), loc
            )
            if param.is_square:
                meta = Meta(param.name.text, param_type)
                terms.append(MetaTerm(meta))
                pending.holes.append(meta)
                if param.name in ctx_metas:
                    accum = ContextAccum(meta)
                    self.search.accums[meta] = accum
                    pending.accums.append(accum)
                env = bind(env, param.name, MetaValue(meta))
                continue
            if param.is_impl:
                meta = Meta(param.name.text, param_type)
                terms.append(MetaTerm(meta))
                pending.goals.append(
                    Goal(meta, param_type, is_static=param.name.is_static)
                )
                env = bind(env, param.name, MetaValue(meta))
                continue
            if awaiting and position == cont_index:
                continuation = param_type
                env = bind(
                    env,
                    param.name,
                    NVar(Name(param.name.text), pending=True),
                )
                continue
            argument = next(remaining)
            is_static = param.name.is_static or is_static_only(param_type)
            value: Value | Thunk = NVar(Name(param.name.text), pending=True)
            rank = None if is_static else deferral(argument, param_type)
            if rank is not None:
                pending.deferred.append(
                    Deferred(terms, len(terms), argument, param_type, rank)
                )
                terms.append(None)
            else:
                term = self.host.check(argument, param_type, ctx)
                terms.append(term)
                if is_static:
                    self._require_static(term, argument.loc)
                    value = Thunk(lambda term=term: evaluate(term, ctx.env))
            env = bind(env, param.name, value)
        result = run_eval(lambda: evaluate(node.result, env), loc)
        return terms, result, continuation

    def context_meta_names(self, node: Pi) -> set[Name]:
        """Square parameters that appear directly as a context leaf (`{E}` or
        `{E | Log}`) in a parameter's `{...}` slot or the function's own `{...}`
        slot (not inside a type application like `Eq(T)`)."""
        square_names = {p.name for p in node.params if p.is_square}
        in_context: set[Name] = set()
        for param in node.params:
            if param.is_impl:
                collect_context_leaf_vars(param.type, square_names, in_context)
            elif not param.is_square:
                self.collect_context_names(param.type, square_names, in_context)
        return in_context

    def collect_context_names(
        self, term: Term, square_names: set[Name], out: set[Name]
    ) -> None:
        if isinstance(term, Pi):
            for p in term.params:
                if p.is_impl:
                    collect_context_leaf_vars(p.type, square_names, out)
                elif not p.is_square:
                    self.collect_context_names(p.type, square_names, out)
            self.collect_context_names(term.result, square_names, out)

    def settle(
        self, pending: Pending, result: Value, expected: Expected | None
    ) -> None:
        """Infer what a call left open. A type the call must have settles
        its square arguments before a number is given its default type; a
        type it is only likely to have does so after."""
        ctx, loc = pending.ctx, pending.loc
        if expected is not None and expected.is_required:
            self.search.unify(result, expected.type, loc)
        numbers = [d for d in pending.deferred if d.rank == 0]
        self.search.solve_goals(pending.goals, ctx, loc, numbers, final=False)
        for late in sorted(pending.deferred, key=lambda d: d.rank):
            late.terms[late.slot] = self.host.check(late.argument, late.type, ctx)
        if expected is not None and not expected.is_required:
            mark = self.search.mark()
            if self.search.unify(result, expected.type, loc) is Verdict.DIFFERENT:
                self.search.undo(mark)
        self.finalize_accums(pending)
        self.search.solve_goals(pending.goals, ctx, loc, [], final=True)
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
            self.search.accums.pop(accum.meta, None)
            if accum.meta.solution is None:
                solved: Value = UNIT
                for item in accum.items:
                    solved = and_type(solved, item)
                accum.meta.assign(solved, quote(solved))
                self.search.trail.append(accum.meta)
            for lookup in accum.lookups:
                ctx_val = run_eval(
                    lambda lookup=lookup: evaluate(lookup.ctx_type, lookup.ctx_env),
                    lookup.loc,
                )
                lctx = Context(
                    pending.ctx.module, pending.ctx.name, env=lookup.ctx_env
                ).bind(
                    Local("_", lookup.ctx_param, ctx_val, is_instance=True),
                    NVar(lookup.ctx_param, pending=True),
                )
                found_term = self.search.find_instance(lookup.needed, lctx, lookup.loc)
                lookup.meta.assign(
                    NVar(Name(lookup.meta.text), pending=True), found_term
                )
                self.search.trail.append(lookup.meta)
            for coercion in accum.coercions:
                coerced = self.coerce.coerce_function(
                    coercion.term,
                    coercion.actual,
                    coercion.expected,
                    coercion.ctx,
                    coercion.loc,
                )
                coercion.meta.assign(
                    NVar(Name(coercion.meta.text), pending=True), coerced
                )
                self.search.trail.append(coercion.meta)

    def await_(self, expr: ast.AwaitExpr, ctx: Context) -> tuple[Term, Value]:
        self.search.find_instance(IO, ctx, expr.loc)
        call = expr.call
        callee = call.function
        function, type_ = self.callee(callee, ctx)
        type_ = force(type_)
        pending = Pending(ctx, expr.loc)
        while isinstance(type_, PiValue) and not type_.node.has_round_pack:
            terms, type_, _ = self.open_pack(type_, (), pending, False)
            function = App(function, as_terms(terms), callee.loc)
            type_ = force(type_)
        if not isinstance(type_, PiValue) or not any(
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
        resumed = force(continuation)
        if (
            not isinstance(resumed, PrimValue)
            or not is_continuation(resumed)
            or self.search.unify(result, UNIT, expr.loc) is not Verdict.EQUAL
        ):
            raise UserError(
                callee.loc,
                "type-mismatch",
                "`await` calls a function whose last parameter is a `Cont(T)`"
                " and whose result is unit",
            )
        return Await(function, terms, expr.loc), resumed.arguments[0]


#
# Helpers
#


def fitting_function_type(expr: ast.LambdaExpr, hint: Value | None) -> PiValue | None:
    """`hint` when it is a function type with `expr`'s packs."""
    hint = force(hint) if hint is not None else None
    has_round_pack = expr.round is not None
    round_params = expr.round or ()
    if isinstance(hint, PiValue):
        regular, _ = split_params(hint.node.params)
        if (
            hint.node.has_round_pack == has_round_pack
            and len(regular) == len(expr.square) + len(round_params)
            and sum(p.is_square for p in regular) == len(expr.square)
        ):
            return hint
    return None


def require_written_types(expr: ast.LambdaExpr, hint: Value) -> None:
    """A function takes no parameter's type from a function type that its
    packs do not fit."""
    all_params = (*expr.square, *(expr.round or ()))
    if isinstance(force(hint), PiValue) and any(
        param.type is None for param in all_params
    ):
        raise UserError(
            expr.loc,
            "type-mismatch",
            f"expected {describe(hint)}, found a function with other parameters",
        )


def deferral(argument: ast.ExprNode, param_type: Value) -> int | None:
    """Whether an argument waits for the others to settle its type."""
    forced = force(param_type)
    if isinstance(forced, MetaValue) and is_numeric_literal_expr(argument):
        return 0
    if isinstance(argument, ast.LambdaExpr) and any(
        p.type is None for p in (*argument.square, *(argument.round or ()))
    ):
        return 1
    return None


def check_used_params(
    syntax_params: tuple[ast.Param, ...],
    core_params: tuple[Param, ...],
    result: Term,
    body: Term,
    ctx_param: Param | None = None,
) -> None:
    """Every named parameter must be referenced in a later parameter type, the
    curly context type, the result type, or the body (including `_ = p;` or
    `Phantom(p)`)."""
    used: set[Name] = set(free_names(body)) | set(free_names(result))
    if ctx_param is not None:
        used.update(free_names(ctx_param.type))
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
        used.update(free_names(core_param.type))


def collect_context_leaf_vars(
    term: Term, square_names: set[Name], out: set[Name]
) -> None:
    match term:
        case Var(name=name) if name in square_names:
            out.add(name)
        case App(function=Prim(primitive=prim), arguments=(left, right)) if (
            prim is TYPE_PRIMITIVES["And"]
        ):
            collect_context_leaf_vars(left, square_names, out)
            collect_context_leaf_vars(right, square_names, out)
        case _:
            pass
