//! Finds proofs, and is not trusted: the kernel checks each.

use std::cell::{Cell, RefCell};
use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::mem;
use std::rc::Rc;

use crate::core::{Arm, Definitions, Line, Proof, Reason, Recursion, Term, Theorem, What};
use crate::eval::{BY_EVALUATION, Evaluation, Extent, STEPS, bound, primitive, work_out, written};
use crate::known::Known;
use crate::same::Same;
use crate::scope::Scope;
use crate::unify::Unknowns;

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
    pub fn said(&self, fact: &Term) -> Option<Term> {
        let steps = Cell::new(self.end());
        work_out(self.known, Extent::AsWritten, &steps, |by| {
            self.value(by, fact)
        })
    }

    /// The proof of a fact. If there is none, what a message says of it. What is asked for and what is known are nodes as what
    /// they come to. If that is not enough, they are nodes in their own words too.
    pub fn proof(&self, fact: &Term) -> Result<Term, String> {
        let mut search = Search {
            here: self,
            steps: Cell::new(self.end()),
            has_given_up: Cell::new(false),
            facts: BTreeMap::new(),
            same: Same {
                names: self.scope.names().collect(),
                ..Same::default()
            },
            written: HashMap::new(),
            looked_at: HashSet::new(),
            alike: HashMap::new(),
        };
        let found = search.proof(Extent::Locked, fact);
        found.or_else(|why| search.proof(Extent::SameWords, fact).map_err(|_| why))
    }

    fn value(&self, by: &Evaluation<Known<'s>>, term: &Term) -> Term {
        by.value(&self.unknowns.solved(term), &|_| None)
    }

    /// The first number that is free: a theorem has one for each variable in scope, and for each type that is not known.
    fn end(&self) -> usize {
        self.scope.count + self.unknowns.count()
    }
}

//
// The search: what is asked for and what is known are nodes, which are joined until the two of the goal are one
//

struct Search<'p, 's> {
    here: &'p Here<'p, 's>,
    /// How many were taken so far, in all that was evaluated and written. Each has a number that no variable has.
    steps: Cell<usize>,
    /// Whether something was more than can be worked out.
    has_given_up: Cell<bool>,
    /// What is known, by the number of the proof: a type, and two values of it that are one.
    facts: BTreeMap<usize, [Term; 3]>,
    same: Same,
    /// The line of each value, as `numbered` has it.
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
        let scope = self.here.scope;
        let goal = self.stated(extent, fact);
        let goal = goal.ok_or_else(|| format!("which is not worked out in {STEPS} steps"))?;
        let stated = |(number, fact)| Some((number, self.stated(extent, fact)?));
        self.facts = scope.facts().filter_map(stated).collect();
        let [_, goal @ ..] = goal.map(|it| self.line(it));
        // The nearest first, and often it is all that is needed.
        for (number, fact) in self.facts.clone().into_iter().rev() {
            if self.is_shown(goal) {
                break;
            }
            let [ty, one, other] = fact.map(|it| self.line(it));
            let proof = self.line(scope.variable(number).term.clone());
            (self.same).join(one, other, "as_evaluated", &[ty, one, other, proof]);
        }
        if extent == Extent::SameWords {
            // The last first, since what it is bound to speaks only of those before it.
            let names = self.same.names.clone().into_iter().rev();
            names.for_each(|number| self.spell_out(number));
        }
        match self.follows(goal) {
            true => Ok(self.theorem(goal)),
            false => Err(self.not_proved(goal)),
        }
    }

    /// A name that is spoken of is what it is bound to, in the words of that.
    fn spell_out(&mut self, number: usize) {
        let scope = self.here.scope;
        if let Some(term) = scope.bound_to(number)
            && let Some(&name) = self.written.get(&scope.variable(number).term)
            && let Some(ty) = self.same.nodes.get(&name).map(|it| it.ty)
            && let Some(words) = self.gives(Extent::SameWords, &|by| self.here.value(by, term))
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
    fn as_function_of(&mut self, form: &Term, part: usize) -> usize {
        let body = form.clone().but(&mut |it| {
            let Term::Variable(number, _) = it else {
                return None;
            };
            let line = number.checked_sub(HOLES)?;
            match line.cmp(&part) {
                Ordering::Less => Some(self.same.plain(line)),
                Ordering::Equal => None,
                Ordering::Greater => Some(self.same.value(line)),
            }
        });
        let taken = self.same.value(self.same.nodes[&part].ty);
        self.function(HOLES + part, taken, body)
    }

    /// A function that calls itself is behind a lock, but that it gives what its body does for a case is a theorem.
    fn look_into(&mut self, node: usize) {
        let value = self.same.value(node);
        if let Term::Call(function, given) = &value
            && let Term::Global(id) = **function
            && !self.here.known.is_opaque(id)
            && let What::Value {
                value: Term::Lambda(.., body),
                recursion: Some(Recursion::OnAPart(place)),
                ..
            } = self.here.known.what(id)
            && let Term::Make(_, case, fields) = &given[*place]
            && (self.names_a_variable(&value)
                || self.opened(&value).is_some_and(|it| self.waits(&it)))
            && let Some(body) = self.gives(Extent::Locked, &|by| by.value(body, &bound(given)))
        {
            let given = [&given[..*place], fields, &given[place + 1..]].concat();
            let given: Vec<usize> = given.into_iter().map(|it| self.line(it)).collect();
            let body = self.line(body);
            self.same.join(node, body, Reason::Case(id, *case), &given);
        }
    }

    /// The value of a form where each part is what speaks for its class, and a name gives way to what it is bound to.
    fn evaluated(&self, form: &Term) -> Option<Term> {
        self.gives(Extent::Locked, &|by| {
            by.value(form, &|number| match number.checked_sub(HOLES) {
                Some(line) => Some(self.same.plain(line)),
                None => Some(self.here.value(by, self.here.scope.bound_to(number)?)),
            })
        })
    }

    /// The type and the two values that a fact is about.
    fn stated(&self, extent: Extent, fact: &Term) -> Option<[Term; 3]> {
        match self.gives(extent, &|by| self.here.value(by, fact))? {
            Term::Same(sides) => Some((*sides).clone()),
            _ => unreachable!("only a fact is known, or asked for"),
        }
    }

    /// What this gives as far as that is to be worked out. If it is too long, it is what it gives in words, but that a call goes
    /// on where what it is given stays as it is. Where the locks are open it is nothing, or the kernel would work out the rest.
    fn gives(&self, extent: Extent, work: &dyn Fn(&Evaluation<Known>) -> Term) -> Option<Term> {
        let made = work_out(self.here.known, extent, &self.steps, work);
        self.has_given_up.update(|it| it || made.is_none());
        if made.is_some() || extent == Extent::Open {
            return made;
        }
        let words = work_out(self.here.known, Extent::SameWords, &self.steps, work)?;
        let called = work_out(self.here.known, extent, &self.steps, |by| {
            by.called(words.clone())
        });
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
            Term::Number(..) if class != node => {
                self.since([node, class], [no, yes], "i32.eq_of_same", &[node, class]);
            }
            Term::Make(..) if class != node => self.take_apart(node, class),
            Term::Call(function, given)
                if let Some(operator) = primitive(self.here.known, function) =>
            {
                let given: Vec<usize> = given.iter().map(|it| self.line(it.clone())).collect();
                match (operator.name, &given[..]) {
                    ("bool.not", &[a]) => {
                        let not = self.line(self.call("bool_not", [self.same.value(class)].into()));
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
                            let turned = [b, a].map(|it| self.same.value(it)).into();
                            let turned = self.line(Term::Call(function.clone(), turned));
                            self.same.join(turned, node, eq_turned, &[b, a]);
                        }
                    }
                    ("i32.lt", &[a, b]) => {
                        self.since([a, b], [node, no], "i32.lt_of_same", &[a, b]);
                    }
                    ("i32.le", &[a, b]) => {
                        // `b < a` is what it says is not so.
                        let turned = [b, a].map(|it| self.same.value(it)).into();
                        let less = self.line(self.call("i32_lt", turned));
                        let not = self.line(self.call("bool_not", [value].into()));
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
            Term::Make(of, case, fields),
            Term::Make(_, other_case, others),
        ] = [one, other].map(|it| self.same.value(it))
        else {
            unreachable!("a made value speaks for the class of one")
        };
        let [no, yes] = self.bools();
        let (subject, first) = (self.steps.get(), self.steps.get() + 1);
        self.steps.set(first + fields.len());
        let variable = |number| Term::Variable(number, "".into());
        let given: Vec<(Term, Two)> = match case == other_case {
            true => {
                let field = |at: usize| {
                    let sides = [&fields, &others].map(|it| self.line(it[at].clone()));
                    (variable(first + at), sides)
                };
                (0..fields.len()).map(field).collect()
            }
            false => vec![(Term::Bool(true), [yes, no])],
        };
        for (body, [gives, gave]) in given {
            if self.same.are_one(gives, gave) {
                continue;
            }
            let ty = self.same.nodes[&gave].ty;
            let mut arms = vec![None; self.here.known.cases(of.data().0).len()];
            let count = fields.len();
            arms[case] = Some(Arm { first, count, body });
            let body = Term::Match {
                subject: variable(subject).into(),
                of: of.clone(),
                arms,
                rest: Some(self.same.value(gave).into()),
                result: self.same.value(ty).into(),
            };
            let function = self.function(subject, (*of).clone(), body);
            let (of, is_other) = (self.same.nodes[&one].ty, self.same.step(one, other));
            let is_gave = self.same.by(BY_EVALUATION, &[ty, gave]);
            let about = [of, ty, function, one, other, gave, is_other, is_gave];
            self.same.join(gives, gave, "with_same", &about);
        }
    }

    /// `a and b` is `if (a) b else false`, and `a or b` is `if (a) true else b`.
    fn choose(&mut self, node: usize, test: &Term, arms: [&Arm; 2]) {
        let (ty, bools) = (self.same.nodes[&node].ty, self.bools());
        let [no, yes] = [false, true].map(|outcome| {
            let (fact, arm) = (Term::came(test.clone(), outcome), arms[outcome as usize]);
            self.function(arm.first, fact, arm.body.clone())
        });
        let test = self.line(test.clone());
        let same_arms = arms.map(|arm| self.function(arm.first, Term::Unit, arm.body.clone()));
        let key = (self.same.nodes[&test].class, same_arms);
        let (other, its_test) = *self.alike.entry(key).or_insert((node, test));
        let about = [ty, test, its_test, yes, no];
        self.since([test, its_test], [node, other], "ite_same", &about);
        // What an arm gives that does not use the fact that the test came out so.
        let given = arms.map(|arm| {
            let is_free = !arm.body.names(arm.first);
            is_free.then(|| self.line(arm.body.clone()))
        });
        for (came, gave) in bools.into_iter().enumerate() {
            if given[1 - came] == Some(bools[1 - came]) {
                let (theorem, arm) = [("or_left", no), ("and_left", yes)][came];
                self.since([node, gave], [test, gave], theorem, &[test, arm]);
            }
            if self.same.are_one(test, gave) && self.looked_at.insert((node, vec![test, gave])) {
                let arm = given[came].unwrap_or_else(|| {
                    let fact = self.theorem([test, gave]);
                    self.line(arms[came].given(&[fact]))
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
    fn theorem(&mut self, [one, other]: Two) -> Term {
        let (last, mut taken) = (self.same.step(one, other), Vec::new());
        let lines = self.same.proof(last).into_iter();
        let lines = lines.map(|(number, line)| match line {
            Line::Of(value) => (number, Line::Of(self.closed(&value, &mut taken))),
            step => (number, step),
        });
        let lines = lines.collect();
        let (arguments, taken): (Vec<Term>, Vec<Term>) = taken.into_iter().unzip();
        let theorem = Rc::new(Theorem { taken, lines });
        let arguments = arguments.into();
        Term::Proof(Proof { theorem, arguments })
    }

    /// The value with a variable of the theorem's own for each variable in scope, and for each type that is not known yet.
    /// What is taken for it has a type, and comes after what that names.
    fn closed(&self, value: &Term, taken: &mut Vec<(Term, Term)>) -> Term {
        value.clone().but(&mut |it| {
            if !self.is_a_variable(it) {
                return None;
            }
            let number = taken.iter().position(|(other, _)| other == it);
            let number = number.unwrap_or_else(|| {
                let ty = self.closed(&self.type_of(it).unwrap(), taken);
                taken.push((it.clone(), ty));
                taken.len() - 1
            });
            Some(Term::Variable(number, "".into()))
        })
    }
}

//
// Values as lines. Those of the running program are nodes
//

impl Search<'_, '_> {
    /// The lines of `false` and `true`.
    fn bools(&mut self) -> Two {
        [false, true].map(|it| self.line(Term::Bool(it)))
    }

    fn function(&mut self, variable: usize, taken: Term, body: Term) -> usize {
        self.line(Term::Lambda(variable, [taken].into(), body.into()))
    }

    /// The line of a value, after that of its type. Any two proofs are equal, whatever they are of, so each has a line of its
    /// own.
    fn line(&mut self, value: Term) -> usize {
        let term = numbered(value.clone(), 0);
        if !matches!(value, Term::Proof(_))
            && let Some(line) = self.written.get(&term)
        {
            return *line;
        }
        self.steps.update(|it| it + value.size());
        let ty = self.runs(&value).map(|ty| self.line(ty));
        let line = self.same.write(Line::Of(value.clone()));
        self.written.insert(term, line);
        if let Some(ty) = ty {
            self.make_a_node(line, ty, value);
        }
        line
    }

    /// What names no variable is what it comes to with every lock open, and its parts are of no use then. But where something
    /// still waits there, the kernel would lay it beside what has not come so far, and go on from what the two are given.
    fn make_a_node(&mut self, line: usize, ty: usize, value: Term) {
        if let Some(made) = self.opened(&value).filter(|it| !self.waits(it)) {
            let calls = made.any(&|it| matches!(it, Term::Call(..)));
            let made = self.line(made);
            if made != line || !calls {
                self.same.add(line, ty, value, BTreeSet::new());
                return (self.same).join(line, made, Reason::Opening, &[ty, line, made]);
            }
        }
        let is_a_fact =
            |it: &Term| matches!(it, Term::Variable(it, _) if self.facts.contains_key(it));
        let (is_free, mut parts) = (!value.any(&is_a_fact), BTreeSet::new());
        let form = self.form(value, false, is_free, &mut parts);
        self.same.add(line, ty, form, parts);
    }

    /// Whether anything in it waits but for what an opaque function gives, which is as far as the kernel comes too. A proof
    /// beside a call would fit only where the locks are open.
    fn waits(&self, value: &Term) -> bool {
        let known = self.here.known;
        value.any(&|it| match it {
            Term::Call(function, given) => {
                let is_opaque = matches!(**function, Term::Global(id) if known.is_opaque(id));
                let is_at_its_end = is_opaque || primitive(known, function).is_some();
                !is_at_its_end || given.iter().any(|it| matches!(it, Term::Proof(_)))
            }
            it => matches!(it, Term::Match { .. }),
        })
    }

    fn opened(&self, value: &Term) -> Option<Term> {
        if self.names_a_variable(value) {
            return None;
        }
        self.gives(Extent::Open, &|by| by.value(value, &|_| None))
    }

    /// Whether it is about a variable in scope, or a type that is not known yet.
    fn names_a_variable(&self, value: &Term) -> bool {
        value.any(&|it| self.is_a_variable(it))
    }

    fn is_a_variable(&self, term: &Term) -> bool {
        match term {
            Term::Variable(number, _) => *number < self.here.scope.count,
            term => matches!(term, Term::Unknown(_)),
        }
    }

    /// The value with a hole for each of its parts, the largest values in it that name nothing bound in it and for which others
    /// can stand. Of what `stays` the parts are the variables, if no proof there rests on a fact about them that is known
    /// outside: they go everywhere at once. But a proof about a name may rest on what the name is bound to.
    fn form(
        &mut self,
        mut value: Term,
        stays: bool,
        is_free: bool,
        parts: &mut BTreeSet<usize>,
    ) -> Term {
        let all = value.parts_mut().len();
        let stay: Vec<bool> = (0..all).map(|it| stays || self.stays(&value, it)).collect();
        for (place, stays) in value.parts_mut().into_iter().zip(stay) {
            let part = mem::replace(place, Term::Unit);
            let goes_everywhere = match part {
                Term::Variable(number, _) => is_free && self.here.scope.bound_to(number).is_none(),
                _ => false,
            };
            *place = match self.runs(&part) {
                Some(_) if !stays || goes_everywhere => {
                    let line = self.line(part);
                    parts.insert(line);
                    Term::Variable(HOLES + line, "".into())
                }
                _ => self.form(part, stays, is_free, parts),
            };
        }
        value
    }

    /// What a proof is about stays, in a call and in a test that an arm uses: with another there, the proof would not fit. And
    /// until a function is complete it calls itself only on a part, so what the part is of stays too.
    fn stays(&self, value: &Term, number: usize) -> bool {
        let is_open = |it: &Term| matches!(it, Term::Global(id) if self.here.known.is_open(*id));
        match value {
            Term::Proof(_) => true,
            Term::Match { .. } => number == 0 && (uses_its_test(value) || value.any(&is_open)),
            Term::Call(function, _) if let Term::Global(id) = **function => {
                self.here.known.is_in_a_fact(id, number)
            }
            _ => false,
        }
    }

    /// The type of a value of the running program, if the value names nothing that is bound around it.
    fn runs(&self, value: &Term) -> Option<Term> {
        let ty = self
            .is_closed(value)
            .then(|| self.type_of(value))
            .flatten()?;
        let is_other = matches!(ty, Term::Type | Term::Same(_));
        (!is_other && !self.here.known.holds_a_function(&ty)).then_some(ty)
    }

    fn type_of(&self, value: &Term) -> Option<Term> {
        let Here { known, scope, .. } = self.here;
        known.type_of(value, &|number| match self.facts.get(&number) {
            Some(fact) => Term::Same(fact.clone().into()),
            None => (self.here.unknowns).solved(&scope.variable(number).ty),
        })
    }

    /// Whether nothing in it is bound by an arm around it. What an arm in it binds has numbers that nothing else has.
    fn is_closed(&self, value: &Term) -> bool {
        let inside = RefCell::new(HashSet::new());
        !value.any(&|it| match it {
            Term::Match { arms, .. } => {
                let own = arms.iter().flatten();
                let own = own.flat_map(|arm| arm.first..arm.first + arm.count);
                inside.borrow_mut().extend(own);
                false
            }
            Term::Variable(number, _) => {
                !self.is_a_variable(it) && !inside.borrow().contains(number)
            }
            _ => false,
        })
    }

    /// A call of a function of the prelude's.
    fn call(&self, name: &str, given: Rc<[Term]>) -> Term {
        let function = Term::Global(self.here.known.in_the_prelude(name));
        Term::Call(function.into(), given)
    }
}

/// A variable of such a number is a hole, for the line of the number that is left.
const HOLES: usize = 1 << 40;

/// The same for all terms that differ only in the numbers of what they bind: each has that of how many are bound around
/// it, counted down from the last that there is.
fn numbered(mut term: Term, around: usize) -> Term {
    let number = |first: &mut usize, count: usize, body: &mut Term| {
        let own = (0..count).map(|it| Term::Variable(usize::MAX - around - it, "".into()));
        let own: Vec<Term> = own.collect();
        *body = mem::replace(body, Term::Unit).with(mem::take(first), &own);
        count
    };
    let count: usize = match &mut term {
        Term::Lambda(first, taken, body) => number(first, taken.len(), Rc::make_mut(body)),
        Term::Match { arms, .. } => {
            let arms = arms.iter_mut().flatten();
            arms.map(|arm| number(&mut arm.first, arm.count, &mut arm.body))
                .sum()
        }
        _ => 0,
    };
    for part in term.parts_mut() {
        *part = numbered(mem::replace(part, Term::Unit), around + count);
    }
    term
}

/// Whether it is an `if` with an arm that uses the fact that the test came out so.
fn uses_its_test(value: &Term) -> bool {
    let arms = value.choice().map(|(_, arms)| arms);
    arms.is_some_and(|arms| arms.iter().any(|arm| arm.body.names(arm.first)))
}

//
// Where there is no proof, what a message says
//

impl Search<'_, '_> {
    fn not_proved(&self, goal: Two) -> String {
        let [ty, goal @ ..] = [self.same.nodes[&goal[0]].ty, goal[0], goal[1]];
        let goal = goal.map(|side| {
            // Its names give way to what they are bound to.
            let side = self.same.plain(side);
            self.evaluated(&side).unwrap_or(side)
        });
        let is_known = |it: &Term| matches!(it, Term::Bool(_) | Term::Number(..));
        if goal.iter().all(is_known) {
            return "which is false here".to_string();
        }
        let note = match self.has_given_up.get() || self.steps.get() >= MOST_STEPS {
            true => format!("; some of it is not worked out in {STEPS} steps"),
            false => self.here.known.note_on(&goal),
        };
        let quoted =
            |fact: [Term; 3]| format!("`{}`", written(self.here.known, &Term::Same(fact.into())));
        let facts = self.facts.values().rev().cloned().map(quoted);
        let known = match facts.collect::<Vec<_>>() {
            facts if facts.is_empty() => "nothing is known here".to_string(),
            facts => format!("known here: {}", facts.join(", ")),
        };
        let [one, other] = goal;
        let goal = quoted([self.same.value(ty), one, other]);
        format!("and nothing proves {goal}; {known}{note}")
    }
}
