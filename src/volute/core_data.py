"""Data type (`struct`/`enum`/`extern`), construction, and field selection for Core."""

from dataclasses import dataclass, replace
from typing import Literal, Protocol

from . import ast
from .core import (
    TYPE,
    Case,
    Data,
    DataValue,
    Def,
    Definition,
    Env,
    FieldDecl,
    Incomplete,
    Let,
    Make,
    Name,
    NVar,
    Param,
    Pi,
    PiValue,
    Prim,
    Project,
    Supplied,
    Term,
    Thunk,
    Value,
    Var,
    Verdict,
)
from .core_coerce import Coercer, bind_wrapper_context
from .core_demand import (
    Binder,
    LetBinder,
    ParamBinder,
    is_continuation,
    require_static,
    run_eval,
)
from .core_nbe import (
    bind,
    describe,
    evaluate,
    force,
    free_names,
    is_io,
    is_static_only,
    is_type_former,
    is_unit,
    open_params,
    quote,
    split_params,
    unify,
)
from .core_search import (
    Context,
    Expected,
    InstanceSearcher,
    Local,
    require_distinct,
)
from .excepts import UserError
from .modules import Item, Module, is_stdlib_module
from .source import Loc

__all__ = ["DataElaborator"]


#
# Public API
#


class DataHost(Protocol):
    def exported(self, module: Module, name: str, loc: Loc) -> Definition | Module: ...

    def type_of(self, definition: Definition, loc: Loc) -> Value: ...

    def check(self, expr: ast.ExprNode, expected: Value, ctx: Context) -> Term: ...

    def infer(
        self,
        expr: ast.ExprNode,
        ctx: Context,
        expected: Expected | None = None,
    ) -> tuple[Term, Value]: ...

    def value_ref(
        self, expr: ast.NameExpr | ast.FieldExpr, ctx: Context
    ) -> tuple[Term, Value]: ...

    def apply_square(
        self,
        term: Term,
        type_: Value,
        ctx: Context,
        loc: Loc,
        expected: Expected | None,
    ) -> tuple[Term, Value]: ...

    def function(
        self,
        expr: ast.LambdaExpr,
        ctx: Context,
        hint: Value | None,
        owner: Item | None,
        *,
        inherit_context: bool = False,
        is_impl_provider: bool = False,
    ) -> tuple[Term, Value]: ...

    def evaluate(self, term: Term, ctx: Context, loc: Loc) -> Value: ...

    def context_field_matches(
        self,
        term: Term,
        type_: Value,
        member: str,
        loc: Loc,
        *,
        skip_impl_fields: bool = False,
    ) -> list[tuple[Value, Term, int, Value]]: ...


@dataclass
class DataElaborator:
    """Elaborates `struct`/`enum`/`extern` types, constructions, and `.field` access."""

    host: DataHost
    search: InstanceSearcher
    coerce: Coercer
    binders: dict[Name, Binder]

    def _require_static(
        self,
        term: Term,
        loc: Loc,
        *,
        allow_runtime: frozenset[Name] = frozenset(),
    ) -> None:
        require_static(self.binders, term, loc, allow_runtime=allow_runtime)

    def data(
        self,
        kind: Literal["struct", "enum", "extern"],
        cases: tuple[Case, ...],
        expr: ast.StructExpr | ast.EnumExpr | ast.ExternStructExpr,
        ctx: Context,
    ) -> tuple[Term, Value]:
        return Data(kind, cases, ctx.name, ctx.module.name, expr.loc), TYPE

    def field_decls(
        self, fields: tuple[ast.FieldDecl, ...], ctx: Context
    ) -> tuple[FieldDecl, ...]:
        """A field's type may mention the fields before it."""
        require_distinct(((f.name, f.loc) for f in fields), "field")
        built: list[FieldDecl] = []
        for decl in fields:
            type_term = self.host.check(decl.type, TYPE, ctx)
            self._require_static(type_term, decl.type.loc)

            def eval_field_type(
                t: Term = type_term, env: Env = ctx.env, n: str = decl.name
            ) -> Value:
                try:
                    return evaluate(t, env)
                except Incomplete:
                    # The type is part of the one being defined.
                    return NVar(Name(n))

            type_ = run_eval(eval_field_type, decl.type.loc)
            name = Name(decl.name, is_static=is_static_only(type_))
            self.binders[name] = ParamBinder(None)
            variable = NVar(name, pending=not is_type_former(type_))
            ctx = ctx.bind(Local(decl.name, name, type_), variable)
            built.append(FieldDecl(decl.name, name, type_term, decl.is_impl))
        return tuple(built)

    def constructed(
        self, type_expr: ast.ExprNode, ctx: Context
    ) -> tuple[Term, DataValue, int]:
        """The struct that `type_expr` names, or the enum and case that
        `Enum.Case` names."""
        if isinstance(type_expr, ast.FieldExpr):
            found = self.case_of(type_expr, ctx)
            if found is not None:
                return found
        term = self.host.check(type_expr, TYPE, ctx)
        value = force(self.host.evaluate(term, ctx, type_expr.loc))
        if not isinstance(value, DataValue) or value.node.kind == "enum":
            raise UserError(
                type_expr.loc,
                "not-a-struct",
                f"{describe(value)} is not a struct; a case of an enum is"
                " written `Enum.Case`",
            )
        if value.node.kind == "extern":
            raise UserError(
                type_expr.loc,
                "extern-struct-construction",
                f"{describe(value)} is a handle that only the host makes",
            )
        return term, value, 0

    def case_of(
        self, expr: ast.FieldExpr, ctx: Context
    ) -> tuple[Term, DataValue, int] | None:
        if self.module_named(expr.receiver, ctx) is not None:
            return None
        term, type_ = self.host.infer(expr.receiver, ctx)
        if unify(type_, TYPE) is not Verdict.EQUAL:
            return None
        value = force(self.host.evaluate(term, ctx, expr.receiver.loc))
        if not isinstance(value, DataValue) or value.node.kind != "enum":
            return None
        return term, value, self.case_index(value, expr.member, expr.loc)

    def case_index(self, enum: DataValue, case: str, loc: Loc) -> int:
        for index, shape in enumerate(enum.node.cases):
            if shape.name == case:
                return index
        raise UserError(loc, "missing-case", f"{describe(enum)} has no case {case}")

    def make(
        self,
        type_term: Term,
        data: DataValue,
        case: int,
        inits: tuple[ast.FieldInit, ...],
        ctx: Context,
        loc: Loc,
        *,
        is_impl_provider: bool = False,
    ) -> tuple[Term, Value]:
        """A value of a struct or case. Its fields are checked in the order
        the type has them, since a field's type may mention an earlier
        field's value, and run in the order they are written."""
        require_distinct(((i.name, i.loc) for i in inits), "field")
        written = {init.name: init for init in inits}
        shape = data.node.cases[case]
        env = data.env
        fields: list[Term] = []
        for decl in shape.fields:
            field_type = run_eval(
                lambda decl=decl, env=env: evaluate(decl.type, env), loc
            )
            init = written.pop(decl.text, None)
            if init is not None:
                named = replace(ctx, name=f"{describe(data)}.{decl.text}")
                if is_impl_provider and isinstance(force(field_type), PiValue):
                    term = self.check_provider_field(
                        init.value, force(field_type), named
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
                    term = self.coerce.expect(
                        made_term, made_type, field_type, named, init.value.loc
                    )
                else:
                    term = self.host.check(init.value, field_type, named)
            elif decl.is_impl:
                term = self.search.find_instance(field_type, ctx, loc)
            else:
                raise UserError(
                    loc,
                    "missing-field",
                    f"{describe(data)} needs its field {decl.text}",
                )
            if decl.name.is_static:
                self._require_static(term, loc)
            fields.append(term)
            env = bind(
                env,
                decl.name,
                Thunk(lambda term=term: evaluate(term, ctx.env)),
            )
        for extra in written.values():
            raise UserError(
                extra.loc,
                "field-mismatch",
                f"{describe(data)} has no field {extra.name}",
            )
        order = [
            decl.text for decl in shape.fields if decl.text in {i.name for i in inits}
        ]
        if order == [init.name for init in inits]:
            return Make(type_term, case, tuple(fields)), data
        return self.make_in_written_order(type_term, case, shape, inits, fields), data

    def check_provider_field(
        self, expr: ast.ExprNode, expected: Value, ctx: Context
    ) -> Term:
        """Check a function field inside `impl _ = T { field = expr }`:
        its implementation may use implicits from the enclosing scope `ctx`,
        closing over them while keeping the resulting handler second-class."""
        assert isinstance(expected, PiValue)
        if isinstance(expr, ast.LambdaExpr):
            if expr.curly is None:
                term, actual = self.host.function(
                    expr, ctx, expected, None, inherit_context=True
                )
            else:
                term, actual = self.host.function(expr, ctx, expected, None)
            return self.coerce.expect(term, actual, expected, ctx, expr.loc)
        if isinstance(expr, ast.NameExpr | ast.FieldExpr):
            term, actual = self.host.value_ref(expr, ctx)
            term, actual = self.coerce.as_value(expr, term, actual, expected, ctx)
        else:
            term, actual = self.host.infer(expr, ctx, Expected(expected, True))
            term, actual = self.coerce.as_value(expr, term, actual, expected, ctx)
        actual = force(actual)
        if isinstance(actual, PiValue):
            return self.satisfy_provider_field(term, actual, expected, ctx, expr.loc)
        return self.coerce.expect(term, actual, expected, ctx, expr.loc)

    def satisfy_provider_field(
        self,
        term: Term,
        actual: PiValue,
        expected: PiValue,
        ctx: Context,
        loc: Loc,
    ) -> Term:
        """Close over outer implicits from `ctx` to satisfy `actual`'s context
        requirements when filling an `impl` handler field of type `expected`."""
        wrap = self.coerce.unify_function_non_context(actual, expected, loc)
        term = wrap(term)
        act_regular, act_impl = split_params(actual.node.params)
        exp_regular, exp_impl = split_params(expected.node.params)
        if act_impl is None:
            return self.coerce.expect(term, actual, expected, ctx, loc)
        env_act, env_exp = actual.env, expected.env
        regular_params, env_act, env_exp = self.coerce.open_paired_params(
            act_regular, env_act, exp_regular, env_exp, loc, "$p"
        )
        act_ctx_type = run_eval(lambda: evaluate(act_impl.type, env_act), loc)
        wrap_ctx = ctx
        exp_ctx_type: Value | None = None
        ctx_params: tuple[Param, ...] = ()
        if exp_impl is not None:
            exp_ctx_type = run_eval(lambda: evaluate(exp_impl.type, env_exp), loc)
            ctx_param, c_var, wrap_ctx = bind_wrapper_context(wrap_ctx, exp_ctx_type)
            ctx_params = (ctx_param,)
            env_exp = bind(env_exp, exp_impl.name, c_var)
        # If `act_ctx_type` is already identical to `exp_ctx_type`, return directly.
        if (
            exp_ctx_type is not None
            and self.search.unify(act_ctx_type, exp_ctx_type, loc) is Verdict.EQUAL
        ):
            return term
        act_ctx_term = self.search.find_instance(act_ctx_type, wrap_ctx, loc)
        call_args = (*(Var(p.name) for p in regular_params), act_ctx_term)
        res_type = run_eval(lambda: evaluate(expected.node.result, env_exp), loc)
        sig = Pi(
            (*regular_params, *ctx_params),
            quote(res_type),
            expected.node.has_round_pack,
        )
        return self.coerce.eta_wrap(term, sig, call_args, f"{ctx.name}.lambda", loc)

    def make_in_written_order(
        self,
        type_term: Term,
        case: int,
        shape: Case,
        inits: tuple[ast.FieldInit, ...],
        fields: list[Term],
    ) -> Term:
        position = {decl.text: index for index, decl in enumerate(shape.fields)}
        decls = {decl.text: decl for decl in shape.fields}
        names = {
            init.name: Name(init.name, is_static=decls[init.name].name.is_static)
            for init in inits
        }
        made: Term = Make(
            type_term,
            case,
            tuple(
                Var(names[decl.text]) if decl.text in names else fields[index]
                for index, decl in enumerate(shape.fields)
            ),
        )
        for init in reversed(inits):
            value = fields[position[init.name]]
            self.binders[names[init.name]] = LetBinder(value)
            made = Let(names[init.name], value, made)
        return made

    def field(
        self,
        expr: ast.FieldExpr,
        ctx: Context,
        expected: Expected | None = None,
        *,
        as_callee: bool = False,
    ) -> tuple[Term, Value]:
        module = self.module_named(expr.receiver, ctx)
        if module is not None:
            found = self.host.exported(module, expr.member, expr.loc)
            if isinstance(found, Module):
                raise UserError(
                    expr.loc, "missing-symbol", f"{expr.member} is a module"
                )
            return self.host.apply_square(
                Def(found), self.host.type_of(found, expr.loc), ctx, expr.loc, expected
            )
        ctx_recv = self.context_receiver(expr.receiver, ctx)
        if ctx_recv is not None:
            parent_type, parent_term = ctx_recv
            owner_type, recv, idx, ftype = self.select_context_field(
                parent_term, parent_type, expr.member, expr.loc
            )
            return self.coerce.lift_context_field(
                owner_type, recv, idx, ftype, ctx, expr.loc, as_callee=as_callee
            )
        receiver, type_ = self.host.infer(expr.receiver, ctx)
        type_ = force(type_)
        if unify(type_, TYPE) is Verdict.EQUAL:
            return self.case_value(receiver, expr, ctx)
        if isinstance(type_, DataValue) and type_.node.kind == "struct":
            env = type_.env
            earlier_terms: dict[Name, Term] = {}
            for index, decl in enumerate(type_.node.cases[0].fields):
                if decl.text == expr.member:
                    for needed in free_names(decl.type):
                        if needed in earlier_terms:
                            self._require_static(earlier_terms[needed], expr.loc)
                    field_type = run_eval(
                        lambda decl=decl, env=env: evaluate(decl.type, env),
                        expr.loc,
                    )
                    return Project(receiver, index), field_type
                earlier = Project(receiver, index)
                earlier_terms[decl.name] = earlier
                env = bind(
                    env,
                    decl.name,
                    Thunk(lambda earlier=earlier: evaluate(earlier, ctx.env)),
                )
        if isinstance(type_, PiValue):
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
            f"{describe(type_)} has no field {expr.member}",
        )

    def context_receiver(
        self, expr: ast.ExprNode, ctx: Context
    ) -> tuple[Value, Term] | None:
        """A second-class context binding or chained field projection from one,
        kept second-class until a leaf field becomes a call or value."""
        if (
            isinstance(expr, ast.NameExpr)
            and (local := ctx.find(expr.name)) is not None
            and local.is_context
        ):
            return local.type, local.term or Var(local.name)
        if isinstance(expr, ast.FieldExpr):
            parent = self.context_receiver(expr.receiver, ctx)
            if parent is not None:
                parent_type, parent_term = parent
                _, recv, idx, ftype = self.select_context_field(
                    parent_term, parent_type, expr.member, expr.loc
                )
                return ftype, Project(recv, idx)
        return None

    def select_context_field(
        self,
        term: Term,
        type_: Value,
        member: str,
        loc: Loc,
    ) -> tuple[Value, Term, int, Value]:
        matches = self.host.context_field_matches(term, type_, member, loc)
        if not matches:
            raise UserError(
                loc,
                "missing-field",
                f"{describe(type_)} has no field {member}",
            )
        if len(matches) > 1:
            types = ", ".join(describe(m[0]) for m in matches)
            raise UserError(
                loc,
                "ambiguous-field",
                f"`{member}` is ambiguous across `{describe(type_)}` ({types})",
            )
        return matches[0]

    def struct_field(
        self,
        receiver: Term,
        type_: Value,
        member: str,
        loc: Loc,
        *,
        skip_impl_fields: bool = False,
    ) -> tuple[int, Value] | None:
        type_ = force(type_)
        if not isinstance(type_, DataValue) or type_.node.kind != "struct":
            return None
        env = type_.env
        for index, decl in enumerate(type_.node.cases[0].fields):
            if decl.text == member and not (skip_impl_fields and decl.is_impl):
                field_type = run_eval(
                    lambda decl=decl, env=env: evaluate(decl.type, env), loc
                )
                return index, field_type
            env = bind(
                env,
                decl.name,
                NVar(decl.name, pending=True),
            )
        return None

    def module_named(self, expr: ast.ExprNode, ctx: Context) -> Module | None:
        """The module that `expr` names, if it is the name of one."""
        if isinstance(expr, ast.NameExpr) and ctx.find(expr.name) is None:
            found = ctx.module.visible.get(expr.name)
            if isinstance(found, Module):
                return found
        return None

    def case_value(
        self, receiver: Term, expr: ast.FieldExpr, ctx: Context
    ) -> tuple[Term, Value]:
        """`Enum.Case` for a case with no fields."""
        value = force(self.host.evaluate(receiver, ctx, expr.receiver.loc))
        if not isinstance(value, DataValue) or value.node.kind != "enum":
            raise UserError(
                expr.loc,
                "not-an-enum",
                f"{describe(value)} is not an enum, so it has no case {expr.member}",
            )
        case = self.case_index(value, expr.member, expr.loc)
        if value.node.cases[case].fields:
            raise UserError(
                expr.loc,
                "missing-field",
                f"the case {expr.member} has fields: write"
                f" `{describe(value)}.{expr.member} {{ … }}`",
            )
        return Make(receiver, case, ()), value

    def extern(self, expr: ast.ExternExpr, ctx: Context) -> tuple[Term, Value]:
        what = "an intrinsic" if expr.is_intrinsic else "an extern"
        if expr.is_intrinsic and not is_stdlib_module(ctx.module.name):
            raise UserError(
                expr.loc,
                "intrinsic-outside-stdlib",
                "only the standard library binds a compiler intrinsic",
            )
        type_term = self.host.check(expr.type, TYPE, ctx)
        type_ = force(self.host.evaluate(type_term, ctx, expr.type.loc))
        if not isinstance(type_, PiValue) or free_names(type_term):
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
        inner, _, params = run_eval(
            lambda: open_params(type_.node.params, type_.env), expr.type.loc
        )
        result = run_eval(lambda: evaluate(type_.node.result, inner), expr.type.loc)
        if not expr.is_intrinsic:
            _, ctx_param = split_params(type_.node.params)
            if ctx_param is not None:
                ctx_val = run_eval(
                    lambda: evaluate(ctx_param.type, inner), expr.type.loc
                )
                if not is_io(ctx_val) and not is_unit(ctx_val):
                    raise UserError(
                        expr.type.loc,
                        "extern-signature",
                        f"an extern may only require `IO`, not `{describe(ctx_val)}`",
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
                run_eval(lambda t=t: is_static_only(t), expr.type.loc)
                for t in (*check_types, result)
            ):
                raise UserError(
                    expr.type.loc,
                    "extern-signature",
                    "an extern cannot take or return a compile-time-only type",
                )
        supplied = Supplied(expr.link_name, expr.is_intrinsic, type_, expr.loc)
        return Prim(supplied), type_
