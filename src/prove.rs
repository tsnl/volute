//! Finds proofs, and is not trusted: the kernel checks each.

use std::cell::Cell;
use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::mem;
use std::rc::Rc;

use crate::core::{Builtin, Definitions, Line, Proof, Reason, Recursion, Term, Theorem, What};
use crate::eval::{
    BY_EVALUATION, Evaluation, Extent, STEPS, bound, primitive, read_back, read_back_each,
    work_out, written,
};
use crate::known::Known;
use crate::same::Same;
use crate::scope::Scope;
use crate::unify::Unknowns;
use crate::value::{Arm, Value};

//
// Public API
//

/// What a proof may use where it is asked for.
pub struct Here<'p, 's> {
    pub known: &'p Known<'s>,
    pub scope: &'p Scope<'s>,
    pub unknowns: &'p Unknowns<'s>,
}

impl<'s> Here<'_, 's> {
    /// What a fact says as it is written, if that is not too long.
    pub fn said(&self, fact: &Term) -> Option<Value> {
        let said = |by: &_| self.value(by, fact, self.depth());
        work_out(self.known, Extent::AsWritten, &Cell::new(0), said)
    }

    /// The proof of a fact. If there is none, what a message says of it. What is asked for and what is known are nodes as what
    /// they come to. If that is not enough, they are nodes in their own words too.
    pub fn proof(&self, fact: &Term) -> Result<Term, String> {
        let mut search = Search {
            here: self,
            steps: Cell::new(0),
            has_given_up: Cell::new(false),
            facts: BTreeMap::new(),
            same: Same {
                names: (0..self.depth())
                    .filter(|it| self.scope.bound_to(*it).is_some())
                    .collect(),
                ..Same::default()
            },
            written: HashMap::new(),
            looked_at: HashSet::new(),
            alike: HashMap::new(),
        };
        let found = search.proof(Extent::Locked, fact);
        found.or_else(|why| search.proof(Extent::SameWords, fact).map_err(|_| why))
    }

    /// The value of a term that stands under this many of the variables in scope. A name is a word there, but what is bound
    /// and has none gives way to what it is.
    fn value(&self, by: &Evaluation<Known<'s>>, term: &Term, depth: usize) -> Value {
        let mut term = term.clone();
        self.unknowns.fill(&mut term);
        by.value(&term, &|index| {
            let place = depth - 1 - index;
            match self.scope.bound_to(place) {
                Some(term) if self.scope.variables[place].0 == "_" => self.value(by, term, place),
                _ => self.scope.unknown(place),
            }
        })
    }

    fn depth(&self) -> usize {
        self.scope.variables.len()
    }
}

//
// The search: what is asked for and what is known are nodes, which are joined until the two of the goal are one
//

struct Search<'p, 's> {
    here: &'p Here<'p, 's>,
    /// How many were taken so far, in all that was evaluated and written.
    steps: Cell<usize>,
    /// Whether something was more than can be worked out.
    has_given_up: Cell<bool>,
    /// What is known, by the place of the proof: a type, and two values of it that are one.
    facts: BTreeMap<usize, [Value; 3]>,
    same: Same,
    /// The line of each value.
    written: HashMap<Term, usize>,
    /// The nodes that were looked at, each with the classes that its parts had.
    looked_at: HashSet<(usize, Vec<usize>)>,
    /// The first `if` whose test is of this class, and whose arms are these, with its test.
    alike: HashMap<(usize, Two), (usize, usize)>,
}

/// In all, for one search. A list of 200, one of them unknown, takes half as many.
const MOST_STEPS: usize = 300 * STEPS;

type Two = [usize; 2];

impl Search<'_, '_> {
    fn proof(&mut self, extent: Extent, fact: &Term) -> Result<Term, String> {
        let (depth, scope) = (self.here.depth(), self.here.scope);
        let goal = self.stated(extent, fact, depth);
        let goal = goal.ok_or_else(|| format!("which is not worked out in {STEPS} steps"))?;
        let stated = |(place, fact)| Some((place, self.stated(extent, fact, place)?));
        self.facts = scope.facts().filter_map(stated).collect();
        let [_, goal @ ..] = goal.map(|it| self.line(it));
        // The nearest first, and often it is all that is needed.
        for (place, fact) in self.facts.clone().into_iter().rev() {
            if self.is_shown(goal) {
                break;
            }
            let [ty, one, other] = fact.map(|it| self.line(it));
            let proof = self.line(scope.unknown(place));
            (self.same).join(one, other, "as_evaluated", &[ty, one, other, proof]);
        }
        if extent == Extent::SameWords {
            // The last first, since what it is bound to speaks only of those before it.
            (0..depth).rev().for_each(|place| self.spell_out(place));
        }
        match self.follows(goal) {
            true => Ok(read_back(&self.theorem(goal), depth)),
            false => Err(self.not_proved(fact, goal)),
        }
    }

    /// A name that is spoken of is what it is bound to, in the words of that.
    fn spell_out(&mut self, place: usize) {
        let (scope, depth) = (self.here.scope, self.here.depth());
        let name = read_back(&scope.unknown(place), depth);
        if let Some(term) = scope.bound_to(place)
            && let Some(&name) = self.written.get(&name)
            && let Some(ty) = self.same.nodes.get(&name).map(|it| it.ty)
            && let Some(words) =
                self.gives(Extent::SameWords, &|by| self.here.value(by, term, place))
        {
            let words = self.line(words);
            self.same.join(name, words, BY_EVALUATION, &[ty, words]);
        }
    }

    /// Looks at each node until that writes nothing. A value is written before its parts, so what is known of the whole goes
    /// down to them in one round, through what is written on the way, and that they are the same as others goes up after it.
    /// But some of it may unfold without end, so a round stops at four times the lines that were there.
    fn follows(&mut self, goal: Two) -> bool {
        let mut before = 0;
        while before < self.same.lines.len() {
            before = self.same.lines.len();
            let (mut next, end) = (0, 4 * before);
            while let Some((&node, _)) = self.same.nodes.range(next..end).next() {
                self.look(node, goal);
                next = node + 1;
            }
            let nodes: Vec<usize> = self.same.nodes.keys().copied().collect();
            nodes.iter().rev().for_each(|node| self.look(*node, goal));
        }
        self.is_shown(goal)
    }

    /// Where `true` is `false`, anything is so.
    fn is_shown(&mut self, [one, other]: Two) -> bool {
        let ([no, yes], ty) = (self.bools(), self.same.nodes[&one].ty);
        self.since([yes, no], [one, other], "of_never", &[ty, one, other]);
        self.same.are_one(one, other)
    }

    /// Where the first two are the same, so are the others, by a theorem of the base about these.
    fn since(&mut self, [a, b]: Two, [one, other]: Two, theorem: &'static str, about: &[usize]) {
        if self.same.are_one(a, b) && !self.same.are_one(one, other) {
            let step = self.same.step(a, b);
            (self.same).join(one, other, theorem, &[about, &[step]].concat());
        }
    }

    fn look(&mut self, node: usize, goal: Two) {
        if self.steps.get() < MOST_STEPS && !self.is_shown(goal) {
            self.work_out(node);
            self.use_what_is_known(node);
        }
    }
}

//
// What a node comes to
//

impl Search<'_, '_> {
    /// A node is what it comes to where each part is what speaks for its class. If that is the node itself, it may be a call
    /// that waits behind a lock.
    fn work_out(&mut self, node: usize) {
        let it = self.same.nodes[&node].clone();
        let (ty, form, parts) = (it.ty, it.form, it.parts);
        let classes = parts.iter().map(|it| self.same.nodes[it].class).collect();
        if !self.looked_at.insert((node, classes)) {
            return;
        }
        let other = self.evaluated(&form).map_or(node, |it| self.line(it));
        if other == node {
            return self.look_into(node);
        }
        let (mut theorem, mut about) = (BY_EVALUATION, vec![ty, other]);
        for &part in parts.iter().rev() {
            let (taken, class) = (self.same.nodes[&part].ty, self.same.nodes[&part].class);
            if class != part {
                let function = self.as_function_of(&form, part);
                let line = self.same.by(theorem, &about);
                let is_class = self.same.step(part, class);
                theorem = "with_same";
                about = vec![taken, ty, function, part, class, other, is_class, line];
            }
        }
        self.same.join(node, other, theorem, &about);
    }

    /// The form as a function of one of its parts, where those before it are what speaks for their classes already.
    fn as_function_of(&mut self, form: &Value, part: usize) -> usize {
        let body = form.clone().but(&mut |it| match it {
            Value::Variable(place, _) => {
                let line = place.checked_sub(self.here.depth())?;
                Some(match line.cmp(&part) {
                    Ordering::Less => self.same.plain(line),
                    Ordering::Equal => Value::Bound(0),
                    Ordering::Greater => self.same.value(line),
                })
            }
            _ => None,
        });
        let (first, count) = (0, 1);
        let taken = self.same.value(self.same.nodes[&part].ty);
        self.function(taken, Arm { first, count, body })
    }

    /// A function that calls itself is behind a lock, but that it gives what its body does for a case is a theorem.
    fn look_into(&mut self, node: usize) {
        let value = self.same.value(node);
        if let Value::Call(function, given) = &value
            && let Value::Function(id) = **function
            && !self.here.known.is_opaque(id)
            && let What::Value {
                value: Term::Lambda(_, body),
                recursion: Some(Recursion::OnAPart(place)),
                ..
            } = self.here.known.what(id)
            && let Value::Make(_, case, fields) = &given[*place]
            && (value.names_a_variable() || self.opened(&value).is_some_and(|it| self.waits(&it)))
            && let Some(body) = self.gives(Extent::Locked, &|by| by.value(body, &bound(given)))
        {
            let given = [&given[..*place], fields, &given[place + 1..]].concat();
            let given: Vec<usize> = given.into_iter().map(|it| self.line(it)).collect();
            let body = self.line(body);
            self.same.join(node, body, Reason::Case(id, *case), &given);
        }
    }

    /// The value of a form where each part is what speaks for its class, and a name gives way to what it is bound to.
    fn evaluated(&self, form: &Value) -> Option<Value> {
        let depth = self.here.depth();
        let all = depth + self.same.lines.len();
        let form = read_back(form, all);
        self.gives(Extent::Locked, &|by| {
            by.value(&form, &|index| {
                let place = all - 1 - index;
                match (place.checked_sub(depth), self.here.scope.bound_to(place)) {
                    (Some(line), _) => self.same.plain(line),
                    (None, Some(term)) => self.here.value(by, term, place),
                    (None, None) => self.here.scope.unknown(place),
                }
            })
        })
    }

    /// The type and the two values that a fact is about.
    fn stated(&self, extent: Extent, fact: &Term, depth: usize) -> Option<[Value; 3]> {
        match self.gives(extent, &|by| self.here.value(by, fact, depth))? {
            Value::Same(sides) => Some(*sides),
            _ => unreachable!("only a fact is known, or asked for"),
        }
    }

    /// What this gives as far as that is to be worked out. If it is too long, it is what it gives in words, but that a call goes
    /// on where what it is given stays as it is. Where the locks are open it is nothing, or the kernel would work out the rest.
    fn gives(&self, extent: Extent, work: &dyn Fn(&Evaluation<Known>) -> Value) -> Option<Value> {
        let made = work_out(self.here.known, extent, &self.steps, work);
        self.has_given_up.update(|it| it || made.is_none());
        if made.is_some() || extent == Extent::Open {
            return made;
        }
        let words = work_out(self.here.known, Extent::SameWords, &self.steps, work)?;
        let called = work_out(self.here.known, extent, &self.steps, |by| by.called(&words));
        called.or(Some(words))
    }
}

//
// What follows at once from what is known of a node and of its parts
//

impl Search<'_, '_> {
    fn use_what_is_known(&mut self, node: usize) {
        let (value, class) = (self.same.value(node), self.same.nodes[&node].class);
        let [no, yes] = self.bools();
        match &value {
            // `==` says of two numbers that they are not the same.
            Value::Number(..) if class != node => {
                self.since([node, class], [no, yes], "i32.eq_of_same", &[node, class]);
            }
            Value::Make(..) if class != node => self.take_apart(node, class),
            Value::Call(function, given)
                if let Some(operator) = primitive(self.here.known, function) =>
            {
                let given: Vec<usize> = given.iter().map(|it| self.line(it.clone())).collect();
                match (operator.name, &given[..]) {
                    ("bool.not", &[a]) => {
                        let not = self.line(self.call("bool_not", vec![self.same.value(class)]));
                        self.since([node, class], [a, not], "of_not", &[a, class]);
                    }
                    (equal @ ("bool.eq" | "i32.eq"), &[a, b]) => {
                        let [of_same, same_of, eq_turned] = match equal {
                            "bool.eq" => ["bool.eq_of_same", "bool.same_of_eq", "bool.eq_turned"],
                            _ => ["i32.eq_of_same", "i32.same_of_eq", "i32.eq_turned"],
                        };
                        self.since([a, b], [node, yes], of_same, &[a, b]);
                        self.since([node, yes], [a, b], same_of, &[a, b]);
                        if !self.same.are_one(node, yes) {
                            let turned = [b, a].map(|it| self.same.value(it)).to_vec();
                            let turned = self.line(Value::Call(function.clone(), turned));
                            self.same.join(turned, node, eq_turned, &[b, a]);
                        }
                    }
                    ("i32.lt", &[a, b]) => {
                        self.since([a, b], [node, no], "i32.lt_of_same", &[a, b]);
                    }
                    ("i32.le", &[a, b]) => {
                        // `b < a` is what it says is not so.
                        let turned = [b, a].map(|it| self.same.value(it)).to_vec();
                        let less = self.line(self.call("i32_lt", turned));
                        let not = self.line(self.call("bool_not", vec![value]));
                        self.same.join(less, not, "i32.lt_is_not", &[b, a]);
                    }
                    _ => {}
                }
            }
            value if let Some((test, arms)) = value.choice() => self.choose(node, test, arms),
            _ => {}
        }
    }

    /// Two made values that are the same have the same fields: a function that gives a field of the one, and of any other case
    /// what the other has there, gives the same for both. Were they of two cases, one that tells them apart would give `true`
    /// and `false`.
    fn take_apart(&mut self, one: usize, other: usize) {
        let [
            Value::Make(of, case, fields),
            Value::Make(_, other_case, others),
        ] = [one, other].map(|it| self.same.value(it))
        else {
            unreachable!("a made value speaks for the class of one")
        };
        let [no, yes] = self.bools();
        let given: Vec<(Value, Two)> = match case == other_case {
            true => {
                let field = |at: usize| {
                    let sides = [&fields, &others].map(|it| self.line(it[at].clone()));
                    (Value::Bound(1 + at), sides)
                };
                (0..fields.len()).map(field).collect()
            }
            false => vec![(Value::Bool(true), [yes, no])],
        };
        for (body, [gives, gave]) in given {
            if self.same.are_one(gives, gave) {
                continue;
            }
            let ty = self.same.nodes[&gave].ty;
            let mut arms = vec![None; self.here.known.cases(of.data().0).len()];
            let (first, count) = (1, fields.len());
            arms[case] = Some(Arm { first, count, body });
            let body = Value::Match {
                subject: Box::new(Value::Bound(0)),
                of: Box::new((*of).clone()),
                arms,
                rest: Some(Box::new(self.same.value(gave))),
                result: Box::new(self.same.value(ty)),
            };
            let (first, count) = (0, 1);
            let function = self.function((*of).clone(), Arm { first, count, body });
            let (of, is_other) = (self.same.nodes[&one].ty, self.same.step(one, other));
            let is_gave = self.same.by(BY_EVALUATION, &[ty, gave]);
            let about = [of, ty, function, one, other, gave, is_other, is_gave];
            self.same.join(gives, gave, "with_same", &about);
        }
    }

    /// `a and b` is `if (a) b else false`, and `a or b` is `if (a) true else b`.
    fn choose(&mut self, node: usize, test: &Value, arms: [&Arm; 2]) {
        let (ty, bools) = (self.same.nodes[&node].ty, self.bools());
        let bool = Value::Builtin(Builtin::Bool);
        let [no, yes] = [false, true].map(|outcome| {
            let sides = [bool.clone(), test.clone(), Value::Bool(outcome)];
            let fact = Value::Same(Box::new(sides));
            self.function(fact, arms[outcome as usize].clone())
        });
        let test = self.line(test.clone());
        let same_arms = arms.map(|arm| self.function(Value::Unit, arm.clone()));
        let key = (self.same.nodes[&test].class, same_arms);
        let (other, its_test) = *self.alike.entry(key).or_insert((node, test));
        let about = [ty, test, its_test, yes, no];
        self.since([test, its_test], [node, other], "ite_same", &about);
        // What an arm gives that does not use the fact that the test came out so.
        let given = arms.map(|arm| arm.body.is_closed().then(|| self.line(arm.body.clone())));
        for (came, gave) in bools.into_iter().enumerate() {
            if given[1 - came] == Some(bools[1 - came]) {
                let (theorem, arm) = [("or_left", no), ("and_left", yes)][came];
                self.since([node, gave], [test, gave], theorem, &[test, arm]);
            }
            if self.same.are_one(test, gave) && self.looked_at.insert((node, vec![test, gave])) {
                let arm = given[came].unwrap_or_else(|| {
                    let fact = self.theorem([test, gave]);
                    self.line(arms[came].given(&fact))
                });
                let theorem = ["ite_false", "ite_true"][came];
                self.since([test, gave], [node, arm], theorem, &[ty, test, yes, no]);
            }
        }
        if let [Some(no), Some(yes)] = given {
            self.since([no, yes], [node, yes], "either", &[ty, test, yes, no]);
        }
    }
}

//
// The proof that two nodes are the same is a theorem of its own, about any values such as those that its lines name
//

impl Search<'_, '_> {
    fn theorem(&mut self, [one, other]: Two) -> Value {
        let (last, mut taken) = (self.same.step(one, other), Vec::new());
        let mut lines = Vec::new();
        for (number, line) in self.same.proof(last) {
            lines.push((number, line.map(|it| self.closed(&it, &mut taken))));
        }
        let (arguments, types): (Vec<Value>, Vec<Value>) = taken.into_iter().unzip();
        let term = |value| read_back(&value, arguments.len());
        let lines = lines.into_iter().map(|(at, it)| (at, it.map(term)));
        let (taken, lines) = (read_back_each(&types, 0), lines.collect());
        let theorem = Rc::new(Theorem { taken, lines });
        Value::Proof(Proof { theorem, arguments })
    }

    /// The value with a variable of the theorem's own for each variable, and for each type that is not known yet. What is
    /// taken for it has a type, and comes after what that names.
    fn closed(&self, value: &Value, taken: &mut Vec<(Value, Value)>) -> Value {
        value.clone().but(&mut |it| {
            if !matches!(it, Value::Variable(..) | Value::Unknown(_)) {
                return None;
            }
            let place = taken.iter().position(|(other, _)| other == it);
            let place = place.unwrap_or_else(|| {
                let ty = self.closed(&self.type_of(it).unwrap(), taken);
                taken.push((it.clone(), ty));
                taken.len() - 1
            });
            Some(Value::Variable(place, "".into()))
        })
    }
}

//
// Values as lines. Those of the running program are nodes
//

impl Search<'_, '_> {
    /// The lines of `false` and `true`.
    fn bools(&mut self) -> Two {
        [false, true].map(|it| self.line(Value::Bool(it)))
    }

    fn function(&mut self, taken: Value, arm: Arm) -> usize {
        self.line(Value::Lambda(Box::new(taken), Box::new(arm)))
    }

    /// The line of a value, after that of its type. Any two proofs are equal, whatever they are of, so each has a line of its
    /// own.
    fn line(&mut self, value: Value) -> usize {
        let term = read_back(&value, self.here.depth());
        if !matches!(value, Value::Proof(_))
            && let Some(line) = self.written.get(&term)
        {
            return *line;
        }
        self.steps.update(|it| it + value.size());
        let ty = self.runs(&value).map(|ty| self.line(ty));
        let line = self.same.write(Line::Of(Rc::new(value.clone())));
        self.written.insert(term, line);
        if let Some(ty) = ty {
            self.make_a_node(line, ty, value);
        }
        line
    }

    /// What names no variable is what it comes to with every lock open, and its parts are of no use then. But where something
    /// still waits there, the kernel would lay it beside what has not come so far, and go on from what the two are given.
    fn make_a_node(&mut self, line: usize, ty: usize, value: Value) {
        if let Some(made) = self.opened(&value).filter(|it| !self.waits(it)) {
            let calls = made.any(&|it| matches!(it, Value::Call(..)));
            let made = self.line(made);
            if made != line || !calls {
                self.same.add(line, ty, value, BTreeSet::new());
                return (self.same).join(line, made, Reason::Opening, &[ty, line, made]);
            }
        }
        let is_a_fact =
            |it: &Value| matches!(it, Value::Variable(it, _) if self.facts.contains_key(it));
        let (is_free, mut parts) = (!value.any(&is_a_fact), BTreeSet::new());
        let form = self.form(value, false, is_free, &mut parts);
        self.same.add(line, ty, form, parts);
    }

    /// Whether anything in it waits but for what an opaque function gives, which is as far as the kernel comes too. A proof
    /// beside a call would fit only where the locks are open.
    fn waits(&self, value: &Value) -> bool {
        let known = self.here.known;
        value.any(&|it| match it {
            Value::Call(function, given) => {
                let is_opaque = matches!(**function, Value::Function(id) if known.is_opaque(id));
                let is_at_its_end = is_opaque || primitive(known, function).is_some();
                !is_at_its_end || given.iter().any(|it| matches!(it, Value::Proof(_)))
            }
            it => matches!(it, Value::Match { .. }),
        })
    }

    fn opened(&self, value: &Value) -> Option<Value> {
        if value.names_a_variable() {
            return None;
        }
        let (term, outside) = (read_back(value, 0), |_| unreachable!("it names none"));
        self.gives(Extent::Open, &|by| by.value(&term, &outside))
    }

    /// The value with a hole for each of its parts, the largest values in it that name nothing bound in it and for which others
    /// can stand. A hole is a variable after those in scope, by the line of the part. Of what `stays` the parts are the
    /// variables, if no proof there rests on a fact about them that is known outside: they go everywhere at once. But a proof
    /// about a name may rest on what the name is bound to.
    fn form(
        &mut self,
        mut value: Value,
        stays: bool,
        is_free: bool,
        parts: &mut BTreeSet<usize>,
    ) -> Value {
        let all = value.parts_mut().len();
        let stay: Vec<bool> = (0..all).map(|it| stays || self.stays(&value, it)).collect();
        for (place, stays) in value.parts_mut().into_iter().zip(stay) {
            let part = mem::replace(place, Value::Unit);
            let goes_everywhere = match part {
                Value::Variable(place, _) => is_free && self.here.scope.bound_to(place).is_none(),
                _ => false,
            };
            *place = match self.runs(&part) {
                Some(_) if !stays || goes_everywhere => {
                    let line = self.line(part);
                    parts.insert(line);
                    Value::Variable(self.here.depth() + line, "".into())
                }
                _ => self.form(part, stays, is_free, parts),
            };
        }
        value
    }

    /// What a proof is about stays, in a call and in a test that an arm uses: with another there, the proof would not fit. And
    /// until a function is complete it calls itself only on a part, so what the part is of stays too.
    fn stays(&self, value: &Value, number: usize) -> bool {
        let is_open =
            |it: &Value| matches!(it, Value::Function(id) if self.here.known.is_open(*id));
        match value {
            Value::Proof(_) => true,
            Value::Match { .. } => number == 0 && (value.uses_its_test() || value.any(&is_open)),
            Value::Call(function, _) if let Value::Function(id) = **function => {
                self.here.known.is_in_a_fact(id, number)
            }
            _ => false,
        }
    }

    /// The type of a value of the running program, if the value names nothing that is bound around it.
    fn runs(&self, value: &Value) -> Option<Value> {
        let ty = value.is_closed().then(|| self.type_of(value)).flatten()?;
        let is_other = matches!(ty, Value::Type | Value::Fact | Value::Same(_));
        (!is_other && !self.here.known.holds_a_function(&ty)).then_some(ty)
    }

    fn type_of(&self, value: &Value) -> Option<Value> {
        let Here { known, scope, .. } = self.here;
        known.type_of(value, &|place| match self.facts.get(&place) {
            Some(fact) => Value::Same(Box::new(fact.clone())),
            None => (self.here.unknowns).solved(&scope.variables[place].1),
        })
    }

    /// A call of a function of the prelude's.
    fn call(&self, name: &str, given: Vec<Value>) -> Value {
        let function = Value::Function(self.here.known.in_the_prelude(name));
        Value::Call(Box::new(function), given)
    }
}

//
// Where there is no proof, what a message says
//

impl Search<'_, '_> {
    fn not_proved(&self, fact: &Term, goal: Two) -> String {
        let said = |stated: Option<[Value; 3]>| match stated {
            Some([_, one, other]) => self.quoted(&one, &other),
            None => "a fact".to_string(),
        };
        let in_words = |fact, depth| said(self.stated(Extent::SameWords, fact, depth));
        let with_what_it_is = |asked: String, here: String| match asked == here {
            true => here,
            false => format!("{asked}, which is {here} here"),
        };
        let goal = goal.map(|side| {
            let side = self.same.plain(side);
            // Its names give way to what they are bound to.
            self.evaluated(&side).unwrap_or(side)
        });
        let has_given_up = self.has_given_up.get() || self.steps.get() >= MOST_STEPS;
        let note = match has_given_up {
            true => format!("; some of it is not worked out in {STEPS} steps"),
            false => self.here.known.note_on(&goal),
        };
        let is_known = |it: &Value| matches!(it, Value::Bool(_) | Value::Number(..));
        let is_false = goal.iter().all(is_known);
        let asked = in_words(fact, self.here.depth());
        let goal = self.quoted(&goal[0], &goal[1]);
        let goal = match is_false {
            true if asked == goal => return "which is false here".to_string(),
            true => format!("{asked} is false here"),
            false => format!("nothing proves {}", with_what_it_is(asked, goal)),
        };
        let facts = self.here.scope.facts();
        let known = |(place, fact)| match self.facts.get(&place) {
            Some(stated) if !has_given_up => {
                with_what_it_is(in_words(fact, place), said(Some(stated.clone())))
            }
            _ => in_words(fact, place),
        };
        let facts: Vec<String> = facts.map(known).collect();
        let known = match facts.is_empty() {
            true => "nothing is known here".to_string(),
            false => format!("known here: {}", facts.join(", ")),
        };
        format!("and {goal}; {known}{note}")
    }

    /// As a program states it, where a test stands for the statement that it is `true`.
    fn quoted(&self, one: &Value, other: &Value) -> String {
        let written = |value: &Value| written(self.here.known, value);
        let side = |value: &Value| match value {
            Value::Match { .. } => format!("({})", written(value)),
            value => written(value),
        };
        let said = match other {
            Value::Bool(true) => written(one),
            Value::Bool(false) => written(&self.call("bool_not", vec![one.clone()])),
            other => format!("{} = {}", side(one), side(other)),
        };
        format!("`{said}`")
    }
}
