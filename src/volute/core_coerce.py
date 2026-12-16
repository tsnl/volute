"""Function/context coercion, eta-lifting, and type expectation for Core."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from . import ast
from .core import (
    UNIT,
    App,
    DataValue,
    Def,
    Env,
    Lam,
    Let,
    Lit,
    Meta,
    MetaTerm,
    MetaValue,
    Name,
    NVar,
    Param,
    Pi,
    PiValue,
    Prim,
    Project,
    Same,
    Split,
    Term,
    Value,
    Var,
    Verdict,
)
from .core_demand import (
    Binder,
    LetBinder,
    contains_function,
    is_never,
    run_eval,
)
from .core_nbe import (
    and_type,
    bind,
    describe,
    evaluate,
    force,
    is_and,
    is_type_former,
    is_unit,
    quote,
    split_params,
    unify,
)
from .core_search import (
    Context,
    Expected,
    InstanceSearcher,
    Local,
    PendingCoercion,
    context_leaves_without_meta,
    find_open_context_meta,
)
from .excepts import UserError
from .source import Loc

if TYPE_CHECKING:
    from .core_gen import Elaborator

__all__ = ["Coercer", "Wrap", "bind_wrapper_context", "compose"]


#
# Public API
#


type Wrap = Callable[[Term], Term]


@dataclass
class Coercer:
    """Handles type expectation, context subtyping coercions, and eta-wrapping."""

    elaborator: Elaborator
    search: InstanceSearcher
    binders: dict[Name, Binder]

    def as_value(
        self,
        expr: ast.ExprNode,
        term: Term,
        actual: Value,
        expected: Value,
        ctx: Context,
    ) -> tuple[Term, Value]:
        """A function where a value is expected. One with only a square pack
        is applied. One with both packs has its square pack inferred from the
        function type expected (unless `expected` itself has a square pack)."""
        actual, expected = force(actual), force(expected)
        while isinstance(actual, PiValue) and not actual.node.has_round_pack:
            if isinstance(expected, PiValue) and not expected.node.has_round_pack:
                return term, actual
            required = Expected(expected, True)
            term, actual = self.elaborator.calls.apply_function(
                term, actual, (), ctx, expr.loc, required
            )
            actual = force(actual)
        if not isinstance(actual, PiValue) or not any(
            p.is_square for p in actual.node.params
        ):
            return term, actual
        if not isinstance(expected, PiValue) or any(
            p.is_square for p in expected.node.params
        ):
            return term, actual
        env = actual.env
        holes: list[Meta] = []
        for param in actual.node.params:
            if not param.is_square:
                break
            param_type = run_eval(
                lambda param=param, env=env: evaluate(param.type, env), expr.loc
            )
            meta = Meta(param.name.text, param_type)
            holes.append(meta)
            env = bind(env, param.name, MetaValue(meta))
        rest_params = actual.node.params[len(holes) :]
        rest = replace(actual.node, params=rest_params)
        waiting = PiValue(rest, env)
        self.unify_function_non_context(waiting, expected, expr.loc)
        for hole in holes:
            if hole.term is None:
                raise UserError(
                    expr.loc, "cannot-infer", f"nothing here says what {hole.text} is"
                )
        square_terms = tuple(MetaTerm(h) for h in holes)
        if is_builtin(term):
            return App(term, square_terms, expr.loc), waiting
        # Evaluate `term` once outside the eta-wrapper so receiver side effects
        # (e.g. `get_dict().poly_method`) do not re-run on every call.
        lam_params, inner_env = self.open_eta_params(
            rest_params, env, expr.loc, prefix="$e", keep_square=False
        )
        res_type = run_eval(lambda: evaluate(actual.node.result, inner_env), expr.loc)
        sig = Pi(lam_params, quote(res_type))
        call_args = (*square_terms, *(Var(p.name) for p in lam_params))
        return self.eta_wrap(
            term, sig, call_args, f"{ctx.name}.lambda", expr.loc
        ), waiting

    def expect(
        self,
        term: Term,
        actual: Value,
        expected: Value,
        ctx: Context,
        loc: Loc,
    ) -> Term:
        """`term`, of type `actual`, where an `expected` is wanted. A function
        requiring fewer implicits is taken where more are available."""
        if is_never(actual):
            return term
        actual_f, expected_f = force(actual), force(expected)
        if isinstance(actual_f, PiValue) and isinstance(expected_f, PiValue):
            return self.expect_function(term, actual_f, expected_f, ctx, loc)
        return self.same(actual, expected, loc)(term)

    def expect_function(
        self,
        term: Term,
        actual: PiValue,
        expected: PiValue,
        ctx: Context,
        loc: Loc,
    ) -> Term:
        """Match two function types, wrapping `term` when `actual` needs
        fewer or differently ordered implicits than `expected` provides.
        Where `expected`'s implicits end in an open context meta `?E`, the
        wrapping waits until the call has said all it says of them."""
        wraps = self.unify_function_non_context(actual, expected, loc)
        _, exp_ctx = self.contexts(actual, expected, loc)
        open_meta = find_open_context_meta(exp_ctx, self.search.accums)
        if open_meta is None:
            return self.coerce_function(wraps(term), actual, expected, ctx, loc)
        coercion_meta = Meta("$coerce", expected)
        self.search.accums[open_meta].coercions.append(
            PendingCoercion(coercion_meta, wraps(term), actual, expected, ctx, loc)
        )
        return MetaTerm(coercion_meta)

    def unprovided(self, coercion: PendingCoercion, open_meta: Meta) -> list[Value]:
        """The implicits that `coercion`'s function needs and that the known
        implicits it is given do not provide: what `open_meta` stands for.
        A known implicit provides one as it is, or else by inferring what
        it does not yet say. Two that one known implicit would provide by
        inferring split the implicits two ways."""
        loc = coercion.loc
        act_ctx, exp_ctx = self.contexts(coercion.actual, coercion.expected, loc)
        known = context_leaves_without_meta(exp_ctx, open_meta)
        needed = context_leaves_without_meta(act_ctx, open_meta)
        givers = [self.giver(known, leaf, loc) for leaf in needed]
        inferred = [
            (giver[0], leaf)
            for leaf, giver in zip(needed, givers, strict=True)
            if giver is not None and giver[1]
        ]
        for index, leaf in inferred:
            for other_index, other in inferred:
                if other_index == index and unify(other, leaf) is not Verdict.EQUAL:
                    raise UserError(
                        loc,
                        "cannot-infer",
                        f"nothing here says whether {describe(known[index])} is"
                        f" {describe(leaf)} or {describe(other)}",
                    )
        return [
            leaf for leaf, giver in zip(needed, givers, strict=True) if giver is None
        ]

    def giver(
        self, known: list[Value], needed: Value, loc: Loc
    ) -> tuple[int, bool] | None:
        """The index of the known implicit that provides `needed`, and
        whether it does so only by inferring: one that provides it as it is
        comes first."""
        fits = [
            (index, inferred)
            for index, leaf in enumerate(known)
            if (inferred := self.inferring(leaf, needed, loc)) is not None
        ]
        return min(fits, key=lambda fit: fit[1], default=None)

    def inferring(self, given: Value, needed: Value, loc: Loc) -> bool | None:
        """Whether `given`, or an instance it holds, provides `needed` only
        by inferring an unknown; nothing where it does not provide it."""
        given = force(given)
        if isinstance(given, MetaValue) and given.meta in self.search.accums:
            return None
        offers = (
            [made for _, _, made in self.search.offered(given, None, loc)]
            if isinstance(given, DataValue)
            else [given]
        )
        for offer in offers:
            mark = self.search.mark()
            fits = self.search.unify(offer, needed, loc) is Verdict.EQUAL
            inferred = self.search.mark() != mark
            self.search.undo(mark)
            if fits:
                return inferred
        return None

    def contexts(
        self, actual: PiValue, expected: PiValue, loc: Loc
    ) -> tuple[Value, Value]:
        """The implicits of two function types whose other parameters are
        the same."""
        act_regular, act_impl = split_params(actual.node.params)
        exp_regular, exp_impl = split_params(expected.node.params)
        _, env_act, env_exp = self.open_paired_params(
            act_regular, actual.env, exp_regular, expected.env, loc, "$c"
        )
        return implicits(act_impl, env_act, loc), implicits(exp_impl, env_exp, loc)

    def unify_function_non_context(
        self, actual: PiValue, expected: PiValue, loc: Loc
    ) -> Wrap:
        """Unify parameter types and return type of two function types,
        ignoring their trailing `{...}` context slots."""
        act_regular, act_impl = split_params(actual.node.params)
        exp_regular, exp_impl = split_params(expected.node.params)
        if (
            len(act_regular) != len(exp_regular)
            or actual.node.has_round_pack != expected.node.has_round_pack
        ):
            raise UserError(
                loc,
                "type-mismatch",
                f"expected {describe(expected)}, found {describe(actual)}",
            )
        wraps: list[Wrap] = []
        env_act, env_exp = actual.env, expected.env
        for ap, ep in zip(act_regular, exp_regular, strict=True):
            if (ap.is_square, ap.name.is_static) != (ep.is_square, ep.name.is_static):
                raise UserError(
                    loc,
                    "type-mismatch",
                    f"expected {describe(expected)}, found {describe(actual)}",
                )
            at = run_eval(
                lambda ap=ap, env_act=env_act: evaluate(ap.type, env_act), loc
            )
            et = run_eval(
                lambda ep=ep, env_exp=env_exp: evaluate(ep.type, env_exp), loc
            )
            wraps.append(self.same(at, et, loc))
            var = NVar(Name(ap.name.text), pending=not is_type_former(at))
            env_act = bind(env_act, ap.name, var)
            env_exp = bind(env_exp, ep.name, var)
        if act_impl is not None:
            env_act = bind(env_act, act_impl.name, NVar(Name("$act_c")))
        if exp_impl is not None:
            env_exp = bind(env_exp, exp_impl.name, NVar(Name("$exp_c")))
        ares = run_eval(lambda: evaluate(actual.node.result, env_act), loc)
        eres = run_eval(lambda: evaluate(expected.node.result, env_exp), loc)
        wraps.append(self.same(ares, eres, loc))
        return compose(wraps)

    def coerce_function(
        self,
        term: Term,
        actual: PiValue,
        expected: PiValue,
        ctx: Context,
        loc: Loc,
    ) -> Term:
        """Return `term` directly when contexts match, or synthesize a small
        eta-wrapper mapping `expected`'s context to `actual`'s."""
        act_regular, act_impl = split_params(actual.node.params)
        exp_regular, exp_impl = split_params(expected.node.params)
        regular_params, env_act, env_exp = self.open_paired_params(
            act_regular, actual.env, exp_regular, expected.env, loc, "$c"
        )
        act_ctx = implicits(act_impl, env_act, loc)
        exp_ctx = implicits(exp_impl, env_exp, loc)
        mark = self.search.mark()
        if self.search.unify(act_ctx, exp_ctx, loc) is Verdict.EQUAL:
            return term
        self.search.undo(mark)
        wrap_ctx = Context(ctx.module, ctx.name, env=ctx.env)
        ctx_params: tuple[Param, ...] = ()
        if not is_unit(exp_ctx):
            ctx_param, c_var, wrap_ctx = bind_wrapper_context(wrap_ctx, exp_ctx)
            ctx_params = (ctx_param,)
            if exp_impl is not None:
                env_exp = bind(env_exp, exp_impl.name, c_var)
        ctx_args: tuple[Term, ...] = ()
        if not is_unit(act_ctx):
            fits = self.search.instances_for(act_ctx, wrap_ctx, loc, 0, lambda: True)
            if len(fits) != 1:
                raise UserError(
                    loc,
                    "type-mismatch",
                    f"expected {describe(expected)}, found {describe(actual)}",
                )
            ctx_args = (fits[0](),)
        elif act_impl is not None:
            ctx_args = (Lit(None, "unit"),)
        call_args = (*(Var(p.name) for p in regular_params), *ctx_args)
        res_type = run_eval(lambda: evaluate(expected.node.result, env_exp), loc)
        sig = Pi(
            (*regular_params, *ctx_params),
            quote(res_type),
            expected.node.has_round_pack,
        )
        return self.eta_wrap(term, sig, call_args, f"{ctx.name}.lambda", loc)

    def open_eta_params(
        self,
        params: tuple[Param, ...],
        env: Env,
        loc: Loc,
        *,
        prefix: str | None = None,
        keep_square: bool = True,
    ) -> tuple[tuple[Param, ...], Env]:
        built: list[Param] = []
        for index, param in enumerate(params):
            pt = run_eval(lambda param=param, env=env: evaluate(param.type, env), loc)
            label = f"{prefix}{index}" if prefix is not None else param.name.text
            pname = Name(label, is_static=param.name.is_static)
            built.append(
                Param(
                    pname,
                    quote(pt),
                    param.is_square if keep_square else False,
                    param.is_impl,
                )
            )
            env = bind(env, param.name, NVar(pname, pending=not is_type_former(pt)))
        return tuple(built), env

    def open_paired_params(
        self,
        act_params: tuple[Param, ...],
        env_act: Env,
        exp_params: tuple[Param, ...],
        env_exp: Env,
        loc: Loc,
        prefix: str,
    ) -> tuple[tuple[Param, ...], Env, Env]:
        built: list[Param] = []
        for index, (ap, ep) in enumerate(zip(act_params, exp_params, strict=True)):
            pt = run_eval(
                lambda ep=ep, env_exp=env_exp: evaluate(ep.type, env_exp), loc
            )
            pname = Name(f"{prefix}{index}", is_static=ep.name.is_static)
            built.append(Param(pname, quote(pt), ep.is_square, False))
            var = NVar(pname, pending=not is_type_former(pt))
            env_act = bind(env_act, ap.name, var)
            env_exp = bind(env_exp, ep.name, var)
        return tuple(built), env_act, env_exp

    def eta_wrap(
        self,
        term: Term,
        sig: Pi,
        call_args: tuple[Term, ...],
        name: str,
        loc: Loc,
    ) -> Term:
        if isinstance(term, Var | Def | Prim):
            return Lam(sig, App(term, call_args, loc), name, loc)
        fn_name = Name("$fn")
        self.binders[fn_name] = LetBinder(term)
        body = App(Var(fn_name), call_args, loc)
        return Let(fn_name, term, Lam(sig, body, name, loc))

    def same(self, actual: Value, expected: Value, loc: Loc) -> Wrap:
        """Require two types to be the same. Where that is stuck on a value
        each copy knows, the answer is left to the copies."""
        match self.search.unify(actual, expected, loc):
            case Verdict.EQUAL:
                return lambda term: term
            case Verdict.STUCK:
                left, right = quote(actual), quote(expected)
                return lambda term: Same(left, right, loc, term)
            case Verdict.DIFFERENT:
                raise UserError(
                    loc,
                    "type-mismatch",
                    f"expected {describe(expected)}, found {describe(actual)}",
                )

    def lift_context_field(
        self,
        owner_type: Value,
        owner_term: Term,
        field_index: int,
        field_type: Value,
        ctx: Context,
        loc: Loc,
        *,
        as_callee: bool,
    ) -> tuple[Term, Value]:
        """Use a field of a second-class context binding. A direct call uses
        `Project(owner_term, field_index)`. A function field taken as a value
        keeps `{owner_type}` in its type so the handler cannot escape."""
        if as_callee:
            return Project(owner_term, field_index), field_type
        forced = force(field_type)
        if isinstance(forced, PiValue):
            return self.eta_lift_operation(owner_type, field_index, forced, ctx, loc)
        if contains_function(forced):
            raise UserError(
                loc,
                "context-escape",
                f"cannot take a function-bearing field of `{describe(owner_type)}`"
                " as a first-class value",
            )
        return Project(owner_term, field_index), field_type

    def eta_lift_operation(
        self,
        owner_type: Value,
        field_index: int,
        field_pi: PiValue,
        ctx: Context,
        loc: Loc,
    ) -> tuple[Term, Value]:
        """Turn `log.write : Fn (s: Text) unit` (from `log: Log`) into
        `lambda (s: Text) {$c: Log} => $c.write(s)` of type `Fn (s: Text) {Log} unit`."""
        regular, inner_impl = split_params(field_pi.node.params)
        regular_params, env = self.open_eta_params(regular, field_pi.env, loc)
        regular_args = tuple(Var(p.name) for p in regular_params)
        if inner_impl is not None:
            inner_ctx_type = run_eval(lambda: evaluate(inner_impl.type, env), loc)
            lifted_ctx = and_type(inner_ctx_type, owner_type)
            ctx_name = Name("$ctx")
            ctx_param = Param(ctx_name, quote(lifted_ctx), False, True)
            if is_and(lifted_ctx):
                lt, rt = quote(inner_ctx_type), quote(owner_type)
                owner_proj: Term = Split(lt, rt, Var(ctx_name), 1)
                inner_proj: Term = Split(lt, rt, Var(ctx_name), 0)
            else:
                owner_proj = Var(ctx_name)
                inner_proj = Lit(None, "unit")
            call_args = (*regular_args, inner_proj)
            env = bind(env, inner_impl.name, NVar(Name("$inner")))
        else:
            ctx_name = Name("$ctx")
            ctx_param = Param(ctx_name, quote(owner_type), False, True)
            owner_proj = Var(ctx_name)
            call_args = regular_args
        res_type = run_eval(lambda: evaluate(field_pi.node.result, env), loc)
        sig = Pi(
            (*regular_params, ctx_param),
            quote(res_type),
            field_pi.node.has_round_pack,
        )
        body = App(Project(owner_proj, field_index), call_args, loc)
        return Lam(sig, body, f"{ctx.name}.op", loc), PiValue(sig, ctx.env)


#
# Helpers
#


def compose(wraps: list[Wrap]) -> Wrap:
    def wrap(term: Term) -> Term:
        for each in wraps:
            term = each(term)
        return term

    return wrap


def implicits(impl: Param | None, env: Env, loc: Loc) -> Value:
    """The type of what a function's curly pack takes: `Pure` where it has none."""
    if impl is None:
        return UNIT
    return run_eval(lambda: evaluate(impl.type, env), loc)


def bind_wrapper_context(ctx: Context, ctx_type: Value) -> tuple[Param, NVar, Context]:
    c_name = Name("$ctx")
    c_var = NVar(c_name, pending=True)
    bound = ctx.bind(
        Local("_", c_name, ctx_type, is_instance=True, is_context=True),
        c_var,
    )
    return Param(c_name, quote(ctx_type), False, True), c_var, bound


def is_builtin(term: Term) -> bool:
    """Whether `term` is an intrinsic or extern, or a binding of one."""
    if isinstance(term, Def):
        return isinstance(term.definition.term, Prim)
    return isinstance(term, Prim)
