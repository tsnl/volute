"""Elaboration contexts, backtracking trail, and implicit/instance search for Core."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, cast

from . import ast, vocab
from .core import (
    App,
    Data,
    DataValue,
    Def,
    Env,
    Incomplete,
    Join,
    Lam,
    LamValue,
    Lit,
    Meta,
    MetaTerm,
    MetaValue,
    Name,
    NVar,
    PiValue,
    PrimValue,
    Project,
    Split,
    StaticTrap,
    Term,
    Thunk,
    Value,
    Var,
    Verdict,
)
from .core_demand import context_leaves, require_static, run_eval
from .core_nbe import (
    apply,
    bind,
    describe,
    evaluate,
    field_types,
    force,
    is_and,
    is_io,
    is_unit,
    lookup_opt,
    open_params,
    quote,
    scalar_name,
    unify,
)
from .excepts import UserError
from .modules import Item, Module
from .source import Loc

if TYPE_CHECKING:
    from .core_gen import Elaborator

__all__ = [
    "Context",
    "ContextAccum",
    "Deferred",
    "Expected",
    "Goal",
    "InstanceSearcher",
    "Local",
    "OpenContext",
    "Pending",
    "PendingCoercion",
    "Scope",
    "as_terms",
    "context_leaves_without_meta",
    "find_open_context_meta",
    "is_numeric_literal_expr",
    "likely",
    "numeric_literal_matches",
    "require_distinct",
]


#
# Public API
#


@dataclass(frozen=True)
class Local:
    text: str
    name: Name
    type: Value
    is_instance: bool = False
    is_context: bool = False
    term: Term | None = None
    # A function in a block that calls itself, with no result type written.
    is_untyped_self: bool = False


type Scope = tuple[Local, Scope] | None


@dataclass(frozen=True)
class PendingLookup:
    meta: Meta
    needed: Value
    ctx_param: Name
    ctx_type: Term
    ctx_env: Env
    loc: Loc


@dataclass(frozen=True)
class PendingCoercion:
    meta: Meta
    term: Term
    actual: PiValue
    expected: PiValue
    ctx: Context
    loc: Loc


@dataclass
class ContextAccum:
    """An open context meta `?E` accumulating capabilities from callbacks."""

    meta: Meta
    items: list[Value] = field(default_factory=list)
    coercions: list[PendingCoercion] = field(default_factory=list)
    lookups: list[PendingLookup] = field(default_factory=list)
    finalized: bool = False

    def include(self, item: Value) -> bool:
        """Add `item` unless it is there already; whether it was added."""
        added = not any(
            unify(item, existing) is Verdict.EQUAL for existing in self.items
        )
        if added:
            self.items.append(item)
        return added


@dataclass(frozen=True)
class OpenContext:
    accum: ContextAccum
    outer_ctx: Context
    ctx_param: Name
    ctx_type: Term
    ctx_env: Env


@dataclass(frozen=True)
class Context:
    module: Module
    # What a function or a type written here is called.
    name: str
    scope: Scope = None
    env: Env = None
    open_context: OpenContext | None = None

    def bind(self, local: Local, value: Value | Thunk) -> Context:
        return replace(
            self,
            scope=(local, self.scope),
            env=bind(self.env, local.name, value),
        )

    def bind_scope(self, local: Local) -> Context:
        return replace(self, scope=(local, self.scope))

    def locals(self) -> Iterator[Local]:
        scope = self.scope
        while scope is not None:
            yield scope[0]
            scope = scope[1]

    def without_local_implicits(self) -> Context:
        """Scope for a nested `lambda`: keep ordinary locals, drop local `impl`s
        and `{...}` context bindings so effects can never be captured."""
        kept = [
            local
            for local in self.locals()
            if not local.is_instance and not local.is_context
        ]
        rebuilt: Scope = None
        for local in reversed(kept):
            rebuilt = (local, rebuilt)
        return replace(self, scope=rebuilt, open_context=None)

    def find(self, text: str) -> Local | None:
        return next((local for local in self.locals() if local.text == text), None)

    def instances(self) -> Iterator[Local]:
        return (local for local in self.locals() if local.is_instance)


@dataclass(frozen=True)
class Goal:
    """An instance that search owes: `meta` stands for it until it is found."""

    meta: Meta
    type: Value
    is_static: bool = False


@dataclass(frozen=True)
class Deferred:
    """An argument checked after the others, which settle its type: a
    number (rank 0), then a function with a parameter of unwritten type.
    Its term goes in `terms[slot]`."""

    terms: list[Term | None]
    slot: int
    argument: ast.ExprNode
    type: Value
    rank: int


@dataclass(frozen=True)
class Expected:
    """The type an expression is expected to have: one it must have, where
    it is checked against it, or one it is only likely to have."""

    type: Value
    is_required: bool = False


@dataclass
class Pending:
    """What a call has yet to infer: the square arguments nothing has said
    yet, the instances search owes, and the arguments that wait for those."""

    ctx: Context
    loc: Loc
    holes: list[Meta] = field(default_factory=list)
    goals: list[Goal] = field(default_factory=list)
    deferred: list[Deferred] = field(default_factory=list)
    accums: list[ContextAccum] = field(default_factory=list)


@dataclass(frozen=True)
class Candidate:
    """A value offered to search, and the path of `impl` fields into it."""

    term: Term
    type: Value
    path: tuple[int, ...]


type Mark = tuple[int, int]
type Snapshot = tuple[
    list[tuple[Meta, Value | None, Term | None]],
    list[tuple[ContextAccum, PendingLookup]],
]


@dataclass
class InstanceSearcher:
    """Owns the unification/open-context backtracking trail and the indexed
    table of anonymous `impl` instances."""

    elaborator: Elaborator
    unindexed: list[Item] = field(default_factory=list)
    offers: dict[Data, list[Candidate]] = field(default_factory=dict)
    # Metas assigned during an instance probe, so an abandoned probe can undo them.
    trail: list[Meta] = field(default_factory=list)
    # Open-context lookups appended during an instance probe, undone with `trail`.
    open_trail: list[tuple[ContextAccum, bool, PendingLookup]] = field(
        default_factory=list
    )
    accums: dict[Meta, ContextAccum] = field(default_factory=dict)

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

    def unify(self, left: Value, right: Value, loc: Loc) -> Verdict:
        return run_eval(lambda: unify(left, right, self.trail), loc)

    def mark(self) -> Mark:
        return len(self.trail), len(self.open_trail)

    def snapshot(self, mark: Mark) -> Snapshot:
        trail_mark, open_mark = mark
        metas = [(m, m.solution, m.term) for m in self.trail[trail_mark:]]
        opens = [(accum, lookup) for accum, _, lookup in self.open_trail[open_mark:]]
        return metas, opens

    def replay_snapshot(self, term: Term, snapshot: Snapshot) -> Term:
        metas, opens = snapshot
        for meta, solution, meta_term in metas:
            assert solution is not None and meta_term is not None
            meta.assign(solution, meta_term)
            self.trail.append(meta)
        for accum, lookup in opens:
            added = accum.include(lookup.needed)
            accum.lookups.append(lookup)
            self.open_trail.append((accum, added, lookup))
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
                        require_static(self.elaborator.binders, found, loc)
                    self.fill(goal.meta, found, ctx, loc)
                    progress = True
                elif final:
                    raise self.diagnose_no_instance(goal.type, ctx, loc, accept)

    def find_instance(self, goal: Value, ctx: Context, loc: Loc) -> Term:
        fits = self.instances_for(goal, ctx, loc, 0, lambda: True)
        if len(fits) != 1:
            raise self.diagnose_no_instance(goal, ctx, loc, lambda: True)
        return fits[0]()

    def diagnose_no_instance(
        self,
        goal: Value,
        ctx: Context,
        loc: Loc,
        accept: Callable[[], bool],
    ) -> UserError:
        """Report the failing leaf of a compound `A | B` goal with its own count."""
        forced = force(goal)
        if is_and(forced):
            assert isinstance(forced, PrimValue)
            for side in forced.arguments:
                fits = self.instances_for(side, ctx, loc, 0, accept)
                if len(fits) != 1:
                    return self.diagnose_no_instance(side, ctx, loc, accept)
        fits = self.instances_for(forced, ctx, loc, 0, accept)
        return self.no_instance(forced, len(fits), loc)

    def record_open_lookup(
        self, open_ctx: OpenContext, needed: Value, loc: Loc
    ) -> Term:
        """Accumulate `needed` into an open `?E` and return a placeholder term
        that `finalize_accums` resolves once `?E` is finalized."""
        needed = force(needed)
        added = open_ctx.accum.include(needed)
        meta = Meta(f"$open_{len(open_ctx.accum.lookups)}", needed)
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
        return MetaTerm(meta)

    def unpack_context(self, term: Term, type_: Value) -> list[tuple[Term, Value]]:
        """Unpack a context binding into `(term, type)` leaves in rightward order."""
        type_ = force(type_)
        if is_unit(type_):
            return []
        if is_and(type_):
            assert isinstance(type_, PrimValue)
            lt, rt = quote(type_.arguments[0]), quote(type_.arguments[1])
            return [
                *self.unpack_context(Split(lt, rt, term, 1), type_.arguments[1]),
                *self.unpack_context(Split(lt, rt, term, 0), type_.arguments[0]),
            ]
        if isinstance(type_, MetaValue) and type_.meta in self.accums:
            return []
        return [(term, type_)]

    def no_instance(self, goal: Value, found: int, loc: Loc) -> UserError:
        if is_open_goal(goal):
            return UserError(
                loc,
                "cannot-infer",
                f"nothing here says which {describe(goal)} is meant",
            )
        if found:
            return UserError(
                loc,
                "overlapping-impls",
                f"more than one instance of {describe(goal)} fits here",
            )
        return UserError(
            loc, "missing-implementation", f"no instance of {describe(goal)}"
        )

    def fill(self, meta: Meta, term: Term, ctx: Context, loc: Loc) -> None:
        def value() -> Value:
            try:
                return evaluate(term, ctx.env)
            except Incomplete, StaticTrap:
                # An instance that is found inside its own definition, or
                # that only the running program can make.
                return NVar(Name(meta.text))

        meta.assign(run_eval(value, loc), term)
        self.trail.append(meta)

    def instances_for(
        self,
        goal: Value,
        ctx: Context,
        loc: Loc,
        depth: int,
        accept: Callable[[], bool],
    ) -> list[Callable[[], Term]]:
        """Every instance that fits `goal`, each as the step that takes it.
        A nearer one hides the rest: a binder or local instance, then a
        named instance in scope, then the anonymous ones. Among those, an
        instance itself hides one that another instance holds in a field."""
        if depth > SEARCH_DEPTH:
            raise UserError(
                loc,
                "bound-cycle",
                f"the search for an instance of {describe(goal)} does not end",
            )
        forced_goal = force(goal)
        if is_unit(forced_goal):
            return [lambda: Lit(None, "unit")]
        if is_and(forced_goal):
            assert isinstance(forced_goal, PrimValue)
            return self.row_instances(forced_goal, ctx, loc, depth, accept)
        if is_io(forced_goal) or isinstance(forced_goal, NVar):
            for local in ctx.instances():
                owner_term = local.term or Var(local.name)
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
            fits = [
                fit
                for candidate in tier
                if (
                    fit := self.probe_candidate(
                        candidate, forced_goal, ctx, loc, depth, accept
                    )
                )
                is not None
            ]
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
            and isinstance(forced_goal, DataValue)
            and accept()
        ):
            return [
                lambda g=forced_goal, oc=ctx.open_context: self.record_open_lookup(
                    oc, g, loc
                )
            ]
        return []

    def row_instances(
        self,
        row: PrimValue,
        ctx: Context,
        loc: Loc,
        depth: int,
        accept: Callable[[], bool],
    ) -> list[Callable[[], Term]]:
        """The instance of a row `A | B`: one of `A`, then one of `B` given
        what finding that one inferred, so that the two never infer one
        unknown apart."""
        left, right = row.arguments
        mark = self.mark()
        left_fits = self.instances_for(left, ctx, loc, depth + 1, accept)
        if len(left_fits) != 1:
            return []
        left_term = left_fits[0]()
        right_fits = self.instances_for(right, ctx, loc, depth + 1, accept)
        if len(right_fits) != 1:
            self.undo(mark)
            return []
        joined = Join(quote(left), quote(right), left_term, right_fits[0]())
        snapshot = self.snapshot(mark)
        self.undo(mark)
        return [lambda: self.replay_snapshot(joined, snapshot)]

    def offered(
        self, type_: Value, binding: ast.Binding | None, loc: Loc
    ) -> list[tuple[Data, tuple[int, ...], DataValue]]:
        """The typeclasses a value of `type_` is an instance of: its own, and
        through its `impl` fields those of the instances it holds. A field
        that `binding`, which makes the value, leaves out is not one: search
        fills it, so the instance in it is found without this one."""
        made = binding.value if binding is not None else None
        return run_eval(lambda: self._offered_by(type_, made), loc)

    def class_method(
        self,
        class_name: str,
        field_name: str,
        operands: list[tuple[Term, Value] | ast.ExprNode],
        ctx: Context,
        loc: Loc,
        hint: Expected | None = None,
    ) -> tuple[Term, Value]:
        """A call of the function that a prelude typeclass holds in
        `field_name`, for the instance that the operands' types select. An
        operand that is still syntax is a number, whose type the instance
        gives."""
        definition = self.elaborator.graph.prelude_definition(class_name)
        maker = force(self.elaborator.value_of(definition, loc))
        assert isinstance(maker, LamValue)
        maker_env = maker.env
        metas_list: list[MetaValue] = []
        for p in maker.node.signature.params:
            pt = run_eval(
                lambda p=p, maker_env=maker_env: evaluate(p.type, maker_env), loc
            )
            mv = MetaValue(Meta(p.name.text, pt))
            metas_list.append(mv)
            maker_env = bind(maker_env, p.name, mv)
        metas = tuple(metas_list)
        goal = run_eval(lambda: apply(maker, metas), loc)
        assert isinstance(goal, DataValue)
        index, method = next(
            (index, force(type_))
            for index, (decl, type_, _) in enumerate(field_types(goal, 0))
            if decl.text == field_name
        )
        assert isinstance(method, PiValue)
        env = method.env
        numbers: list[Deferred] = []
        terms: list[Term | None] = [
            operand[0] if isinstance(operand, tuple) else None for operand in operands
        ]
        for slot, (param, operand) in enumerate(
            zip(method.node.params, operands, strict=True)
        ):
            param_type = run_eval(
                lambda param=param, env=env: evaluate(param.type, env), loc
            )
            if isinstance(operand, tuple):
                if self.unify(operand[1], param_type, loc) is Verdict.DIFFERENT:
                    raise self.no_instance(goal, 0, loc)
            else:
                numbers.append(Deferred(terms, slot, operand, param_type, 0))
            env = bind(env, param.name, NVar(Name(param.name.text)))
        fits = self.instances_for(
            goal, ctx, loc, 0, lambda: all(map(number_may_fit, numbers))
        )
        if len(fits) > 1 and hint is not None:
            expected_res = run_eval(lambda: evaluate(method.node.result, env), loc)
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
            terms[number.slot] = self.elaborator.check(
                number.argument, number.type, ctx
            )
        result = run_eval(lambda: evaluate(method.node.result, env), loc)
        return App(Project(instance, index), as_terms(terms), loc), result

    def probe_candidate(
        self,
        candidate: Candidate,
        goal: Value,
        ctx: Context,
        loc: Loc,
        depth: int,
        accept: Callable[[], bool],
    ) -> tuple[Candidate, Term, Snapshot] | None:
        mark = self.mark()
        found = self._try_candidate(candidate, goal, ctx, loc, depth, accept)
        snapshot = self.snapshot(mark) if found is not None else None
        self.undo(mark)
        if found is None or snapshot is None:
            return None
        return candidate, found, snapshot

    def candidate_tiers(
        self, goal: Value, ctx: Context, loc: Loc
    ) -> list[tuple[list[Candidate], bool]]:
        goal = force(goal)
        if not isinstance(goal, DataValue):
            return []
        head = goal.node
        lexical = [
            Candidate(entry_term, entry_type, path)
            for local in ctx.instances()
            for entry_term, entry_type in self.unpack_context(
                local.term or Var(local.name), local.type
            )
            for found, path, _ in self.offered(entry_type, None, loc)
            if found is head
        ]
        named = [
            Candidate(Def(definition), type_, path)
            for definition in ctx.module.named_instances
            if (
                type_ := self._instance_type(
                    self.elaborator.graph.items[definition], loc
                )
            )
            is not None
            for found, path, _ in self.offered(
                type_, self.elaborator.graph.items[definition].syntax, loc
            )
            if found is head
        ]
        self._index_instances(loc)
        return [
            (lexical, True),
            (named, False),
            (self.offers.get(head, []), False),
        ]

    def _index_instances(self, _loc: Loc) -> None:
        """Enter each anonymous instance under its typeclass. One is taken
        off the list before its type is asked for, since that may search."""
        waiting: list[Item] = []
        while self.unindexed:
            item = self.unindexed.pop()
            item_loc = item.definition.loc
            type_ = self._instance_type(item, item_loc)
            if type_ is None:
                waiting.append(item)
                continue
            for head, path, _ in self.offered(type_, item.syntax, item_loc):
                self.offers.setdefault(head, []).append(
                    Candidate(Def(item.definition), type_, path)
                )
        self.unindexed.extend(waiting)

    def _instance_type(self, item: Item, loc: Loc) -> Value | None:
        """The type of an instance: the one its first line promises, so that
        it can be found inside its own definition; nothing yet for one that
        is being checked and promises none."""
        definition = item.definition
        syntax = item.syntax
        if definition.type is None and syntax is not None:
            ctx = Context(item.module, definition.name)
            predicted = self.settled(lambda: self.elaborator.predict(syntax.value, ctx))
            if predicted is not None:
                item.observed = True
                definition.type = predicted
        if definition.type is None:
            if item.state == "running":
                return None
            return self.elaborator.type_of(definition, loc)
        return definition.type

    def _offered_by(
        self, type_: Value, made: ast.ExprNode | None
    ) -> list[tuple[Data, tuple[int, ...], DataValue]]:
        type_ = force(type_)
        while isinstance(type_, PiValue) and not type_.node.has_round_pack:
            inner, _, _ = open_params(type_.node.params, type_.env)
            type_ = force(evaluate(type_.node.result, inner))
        found: list[tuple[Data, tuple[int, ...], DataValue]] = []
        pending: list[tuple[Value, tuple[int, ...], ast.ExprNode | None]] = [
            (type_, (), made)
        ]
        while pending:
            current, path, made = pending.pop()
            current = force(current)
            if not isinstance(current, DataValue) or len(path) > SEARCH_DEPTH:
                continue
            found.append((current.node, path, current))
            if current.node.kind != "struct":
                continue
            written = written_fields(made)
            for index, (decl, field_type, _) in enumerate(field_types(current, 0)):
                if not decl.is_impl:
                    continue
                if written is None:
                    pending.append((field_type, (*path, index), None))
                elif decl.text in written:
                    pending.append((field_type, (*path, index), written[decl.text]))
        return found

    def _try_candidate(
        self,
        candidate: Candidate,
        goal: Value,
        ctx: Context,
        loc: Loc,
        depth: int,
        accept: Callable[[], bool],
    ) -> Term | None:
        """The term for `candidate` as an instance of `goal`, if it is one.
        `accept` is asked once the candidate's type is known to be the
        goal's, before the instances it needs in turn are searched for."""
        return run_eval(
            lambda: self._candidate_term(candidate, goal, ctx, loc, depth, accept), loc
        )

    def _candidate_term(
        self,
        candidate: Candidate,
        goal: Value,
        ctx: Context,
        loc: Loc,
        depth: int,
        accept: Callable[[], bool],
    ) -> Term | None:
        term, type_ = candidate.term, force(candidate.type)
        holes: list[Meta] = []
        goals: list[Goal] = []
        while isinstance(type_, PiValue) and not type_.node.has_round_pack:
            env = type_.env
            arguments: list[Term] = []
            for param in type_.node.params:
                param_type = evaluate(param.type, env)
                meta = Meta(param.name.text, param_type)
                arguments.append(MetaTerm(meta))
                if param.is_impl:
                    goals.append(Goal(meta, param_type, is_static=param.name.is_static))
                else:
                    holes.append(meta)
                env = bind(env, param.name, MetaValue(meta))
            term = App(term, tuple(arguments), loc)
            type_ = force(evaluate(type_.node.result, env))
        for index in candidate.path:
            assert isinstance(type_, DataValue)
            _, field_type, _ = list(field_types(type_, 0))[index]
            term, type_ = Project(term, index), force(field_type)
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
                        require_static(self.elaborator.binders, found, loc)
                    self.fill(subgoal.meta, found, ctx, loc)
                    progress = True
        if any(subgoal.meta.term is None for subgoal in goals):
            return None
        if any(hole.term is None for hole in holes):
            return None
        if isinstance(candidate.term, Def):
            _ = self.elaborator.type_of(candidate.term.definition, loc)
        return term


def likely(type_: Value | None) -> Expected | None:
    """`type_` as what an expression is likely, not bound, to have."""
    return Expected(type_) if type_ is not None else None


def as_terms(terms: list[Term | None]) -> tuple[Term, ...]:
    """The arguments of a call once none waits to be checked."""
    return tuple(cast(list[Term], terms))


def require_distinct(names: Iterable[tuple[str, Loc]], what: str) -> None:
    seen: set[str] = set()
    for name, loc in names:
        if name in seen:
            raise UserError(loc, "duplicate-name", f"duplicate {what} {name}")
        seen.add(name)


def context_leaves_without_meta(value: Value, target: Meta) -> list[Value]:
    return [
        leaf
        for leaf in context_leaves(value)
        if not (isinstance(leaf, MetaValue) and leaf.meta is target)
    ]


def find_open_context_meta(
    value: Value, accums: Mapping[Meta, ContextAccum]
) -> Meta | None:
    for leaf in context_leaves(value):
        if isinstance(leaf, MetaValue) and leaf.meta in accums:
            return leaf.meta
    return None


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


#
# Search helpers
#


SEARCH_DEPTH = 32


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


def makers_of(maker: Lam | None) -> Iterator[Lam]:
    while maker is not None:
        yield maker
        maker = maker.maker


def is_open_goal(goal: Value) -> bool:
    """Whether a typeclass is asked for with none of its arguments known
    yet, so that every instance of it would fit."""
    goal = force(goal)
    if not isinstance(goal, DataValue) or goal.node.maker is None:
        return False
    arguments = [
        force(found)
        for maker in makers_of(goal.node.maker)
        for param in maker.signature.params
        if (found := lookup_opt(goal.env, param.name)) is not None
    ]
    return bool(arguments) and all(
        isinstance(argument, MetaValue) for argument in arguments
    )


def number_may_fit(number: Deferred) -> bool:
    type_ = force(number.type)
    if isinstance(type_, MetaValue):
        return True
    scalar = scalar_name(type_)
    return scalar is not None and numeric_literal_matches(number.argument, scalar)
