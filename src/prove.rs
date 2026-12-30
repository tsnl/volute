use std::cell::OnceCell;
use std::rc::Rc;

use crate::core::{Builtin, Definitions, Term, What};
use crate::eval::{BY_EVALUATION, Evaluation, Extent, STEPS, read_back, read_back_where, written};
use crate::known::Known;
use crate::primitives::PRIMITIVES;
use crate::scope::{Learned, Scope};
use crate::unify::Unknowns;
use crate::value::Value;

//
// Public API
//

/// Finds proofs, and is not trusted: the kernel checks each. But the kernel must not be asked about a statement that it
/// cannot settle, so a proof is only given where evaluation shows that it is one.
pub struct Prover<'k, 's> {
    pub known: &'k Known<'s>,
    pub scope: &'k Scope<'s>,
    pub unknowns: &'k Unknowns<'s>,
    /// How far the goal and what is known are worked out.
    pub extent: Extent,
}

impl Prover<'_, '_> {
    /// The proof of a fact that is under a variable for each of these arguments. If there is none, what a message says
    /// of it.
    pub fn proof(&self, fact: &Term, arguments: &[Term]) -> Result<Term, String> {
        let depth = self.scope.variables.len();
        let too_long = || format!("which is not worked out in {STEPS} steps");
        let goal = self.test(self.work(false, self.extent), fact, arguments);
        let goal = goal.ok_or_else(too_long)?;
        match goal {
            Value::Bool(true) => Ok(read_back(&Value::Proof(BY_EVALUATION, vec![goal]), depth)),
            goal => {
                let stated = || self.stated(fact, arguments);
                let known = self.known();
                let mut proofs = known.filter_map(|it| self.proof_from(it, &goal, &stated));
                proofs.next().ok_or_else(|| match goal {
                    Value::Bool(_) => "which is false here".to_string(),
                    goal => self.not_proved(&goal),
                })
            }
        }
    }

    /// The test that such a fact is about, as it is written, with these arguments and with its proofs.
    pub fn stated(&self, fact: &Term, arguments: &[Term]) -> Option<Value> {
        self.test(self.work(true, Extent::AsWritten), fact, arguments)
    }

    /// The test, if it can be evaluated in so many steps.
    fn test(&self, work: Work, fact: &Term, arguments: &[Term]) -> Option<Value> {
        let Term::Fact(test, _) = fact else {
            unreachable!("only a fact is proved")
        };
        let depth = self.scope.variables.len();
        let given: Vec<OnceCell<Value>> = arguments.iter().map(|_| OnceCell::new()).collect();
        let goal = work.evaluation.value(test, &|index| {
            let place = arguments.len() - 1 - index;
            let value = || work.value(&arguments[place], depth);
            given[place].get_or_init(value).clone()
        });
        work.evaluation.pay_for(&goal);
        (!work.evaluation.is_spent()).then_some(goal)
    }

    /// The proof of the goal if the statement is the goal, or if the goal is that a test is not so: the statement's own,
    /// or the reverse of a comparison that is true. In an arm that is never taken every goal has one.
    fn proof_from(
        &self,
        known: Statement,
        goal: &Value,
        stated: &dyn Fn() -> Option<Value>,
    ) -> Option<Term> {
        let depth = self.scope.variables.len() + known.before.len();
        let is_so = |test: &Value, outcome| {
            known.outcome == outcome && known.read_back(depth) == read_back(test, depth)
        };
        let not = |test, is_false| Value::Proof("Volute.not_of", vec![test, is_false]);
        let proof = match self.operands_of("bool.not", goal) {
            _ if is_so(goal, true) => known.proof.clone(),
            _ if known.test == Value::Bool(!known.outcome) => {
                // The kernel compares this goal with what is asked for, so the proofs in it are kept. It is as
                // written, since what is asked for in an arm that is never taken need not be worked out.
                let about = vec![stated()?, known.test.clone(), known.proof.clone()];
                Value::Proof("Volute.of_never", about)
            }
            Some([test]) if is_so(test, false) => not(known.test.clone(), known.proof.clone()),
            Some([test]) if known.outcome => {
                let (theorem, reversed, about) = self.reversed(&known)?;
                if read_back_where(&reversed, depth, &known.bound) != read_back(test, depth) {
                    return None;
                }
                let is_false = Value::Proof(theorem, [about, vec![known.proof.clone()]].concat());
                not(reversed, is_false)
            }
            _ => return None,
        };
        let proof = read_back_where(&proof, depth, &known.bound);
        let before = known.before.iter().rev();
        Some(before.fold(proof, |body, bound| {
            let (ty, value) = (**bound).clone();
            let [ty, value, body] = [ty, value, body].map(Box::new);
            Term::Let { ty, value, body }
        }))
    }

    fn not_proved(&self, goal: &Value) -> String {
        let last = self.known().filter(|it| self.parts(it).is_empty());
        let last = last.map(|it| self.written(it));
        let is_too_long = |it| self.statement(it).is_none();
        let too_long = self.scope.tests().any(is_too_long);
        let too_long = too_long.then(|| format!("a test not worked out in {STEPS} steps"));
        let known: Vec<String> = last.chain(too_long).collect();
        let known = match known.is_empty() {
            true => "nothing is known here".to_string(),
            false => format!("known here: {}", known.join(", ")),
        };
        let note = self.note_on(goal);
        let goal = written(self.known, goal);
        format!("and nothing proves `{goal}`; {known}{note}")
    }

    /// Why a goal that looks plain is not worked out.
    fn note_on(&self, goal: &Value) -> String {
        let is_opaque = |it: &Value| matches!(it, Value::Function(id) if self.known.is_opaque(*id));
        let Some(Value::Function(id)) = goal.find(&is_opaque) else {
            return String::new();
        };
        let name = self.known.name_of(*id);
        match self.known.is_open(*id) {
            true => format!("; `{name}` is not worked out before its definition is complete"),
            false => format!(
                "; `{name}` reaches itself, and is worked out only if it is a function that returns a `match` on a parameter and calls itself only by its name, at the same types, with a field from that `match` in the parameter's place"
            ),
        }
    }
}

//
// What is known: each test in scope that came out some way, and what follows from it
//

/// That a test came out so, evaluated.
#[derive(Clone)]
struct Statement {
    test: Value,
    outcome: bool,
    proof: Value,
    /// The types and the proofs of statements that this follows from, each bound in front of the proof of this one and
    /// of those after it, so that none is written twice.
    before: Vec<Rc<(Term, Term)>>,
    /// Which of those variables stands for what an arm binds, in what was its body: the right side of an `and` may use
    /// the proof of the left.
    bound: Vec<(usize, Value)>,
}

impl Statement {
    fn read_back(&self, depth: usize) -> Term {
        read_back_where(&self.test, depth, &self.bound)
    }

    /// Binds the proof of this statement, where this many variables are in scope without those before it.
    fn bind(&mut self, outside: usize) {
        let depth = outside + self.before.len();
        let ty = Term::Fact(Box::new(self.read_back(depth)), self.outcome);
        let proof = read_back_where(&self.proof, depth, &self.bound);
        self.before.push(Rc::new((ty, proof)));
        self.proof = Value::Variable(depth, "_".into());
    }
}

impl Prover<'_, '_> {
    /// The nearest first, and each before its parts.
    fn known(&self) -> impl Iterator<Item = Statement> {
        let known = self.scope.tests().filter_map(|it| self.statement(it));
        known.flat_map(|it| self.with_parts(it))
    }

    /// That of a variable in scope, if it can be evaluated in so many steps.
    fn statement(&self, (place, test, outcome): (usize, &Term, bool)) -> Option<Statement> {
        let work = self.work(true, self.extent);
        let test = work.value(test, place);
        work.evaluation.pay_for(&test);
        let variable = Value::Variable(place, "_".into());
        let stated = vec![test.clone(), Value::Bool(outcome), variable];
        (!work.evaluation.is_spent()).then(|| Statement {
            test,
            outcome,
            proof: Value::Proof("Volute.as_evaluated", stated),
            before: Vec::new(),
            bound: Vec::new(),
        })
    }

    fn with_parts(&self, statement: Statement) -> Vec<Statement> {
        let parts = self.parts(&statement).into_iter();
        let parts: Vec<Statement> = parts.flat_map(|it| self.with_parts(it)).collect();
        [statement].into_iter().chain(parts).collect()
    }

    /// What follows at once: both sides of an `and` that is true, or of an `or` that is false, what a `!` negates, and
    /// for a comparison that is false the one that is true.
    fn parts(&self, whole: &Statement) -> Vec<Statement> {
        let outside = self.scope.variables.len();
        let mut bound = whole.clone();
        bound.bind(outside);
        let part = |test: &Value, outcome, theorem, about: Vec<Value>| Statement {
            test: test.clone(),
            outcome,
            proof: Value::Proof(theorem, [about, vec![bound.proof.clone()]].concat()),
            ..bound.clone()
        };
        let Statement { test, outcome, .. } = whole;
        if let Some((left, arm)) = test.sides(*outcome) {
            let given = Value::Given(Box::new(left.clone()), *outcome, Box::new(arm.clone()));
            let about = vec![left.clone(), given];
            let [of_left, of_right] = match outcome {
                true => ["Volute.and_left", "Volute.and_right"],
                false => ["Volute.or_left", "Volute.or_right"],
            };
            let left = part(left, *outcome, of_left, about.clone());
            let mut right = part(&arm.body, *outcome, of_right, about);
            let mut bound = left.clone();
            bound.bind(outside);
            right.before = bound.before;
            right.bound.push((arm.first, bound.proof));
            return vec![left, right];
        }
        if let Some([negated]) = self.operands_of("bool.not", test) {
            let theorem = match outcome {
                true => "Volute.of_not",
                false => "Volute.of_not_not",
            };
            return vec![part(negated, !outcome, theorem, vec![negated.clone()])];
        }
        let reversed = self.reversed(whole).filter(|_| !outcome).into_iter();
        let reversed = reversed.map(|(theorem, test, about)| part(&test, true, theorem, about));
        reversed.collect()
    }

    /// `b <= a` came out the other way than `a < b`, and `b < a` than `a <= b`: the theorem, that test and what the
    /// theorem is about.
    fn reversed(&self, known: &Statement) -> Option<(&'static str, Value, Vec<Value>)> {
        #[rustfmt::skip]
        let rows = [
            ("i32.lt", "i32_le", ["Volute.i32.le_of_not_lt", "Volute.i32.not_le_of_lt"]),
            ("i32.le", "i32_lt", ["Volute.i32.lt_of_not_le", "Volute.i32.not_lt_of_le"]),
        ];
        rows.iter().find_map(|(row, other, theorems)| {
            let operands = self.operands_of(row, &known.test)?;
            let operands: Vec<Value> = operands.iter().rev().cloned().collect();
            let other = Box::new(Value::Function(self.known.in_the_prelude(other)));
            let test = Value::Call(other, operands.clone());
            Some((theorems[known.outcome as usize], test, operands))
        })
    }

    /// Those of an operator that waits for one of them, if the value is a call of this row of `primitives`.
    fn operands_of<'v>(&self, name: &str, value: &'v Value) -> Option<&'v [Value]> {
        if let Value::Call(function, operands) = value
            && let Value::Function(id) = **function
            && !self.known.is_opaque(id)
            && let What::Primitive { row, .. } = self.known.what(id)
        {
            return (PRIMITIVES[*row].name == name).then_some(operands);
        }
        None
    }

    fn written(&self, statement: Statement) -> String {
        let not = || Box::new(Value::Function(self.known.in_the_prelude("bool_not")));
        let stated = match statement.outcome {
            true => statement.test,
            false => Value::Call(not(), vec![statement.test]),
        };
        format!("`{}`", written(self.known, &stated))
    }
}

//
// One evaluation, which works out what a `Let` binds when it first meets the variable
//

struct Work<'p, 'k, 's> {
    prover: &'p Prover<'k, 's>,
    evaluation: Evaluation<'k, Known<'s>>,
    /// What each variable in scope is.
    variables: Vec<OnceCell<Value>>,
}

impl<'k, 's> Prover<'k, 's> {
    fn work(&self, keeps_proofs: bool, extent: Extent) -> Work<'_, 'k, 's> {
        let variables = self.scope.variables.iter();
        Work {
            prover: self,
            evaluation: Evaluation::of_a_statement(self.known, keeps_proofs, extent),
            variables: variables.map(|_| OnceCell::new()).collect(),
        }
    }
}

impl Work<'_, '_, '_> {
    /// The value of a term that stands under this many of the variables in scope.
    fn value(&self, term: &Term, depth: usize) -> Value {
        let mut term = term.clone();
        self.prover.unknowns.fill(&mut term);
        let variable = |index| self.variable(depth - 1 - index);
        self.evaluation.value(&term, &variable)
    }

    /// A local without a name always gives way: an operand is bound in front of its call alone, and what the call of a
    /// lemma says of one is known after it.
    fn variable(&self, place: usize) -> Value {
        let bool = Value::Builtin(Builtin::Bool);
        let named = self.prover.scope.variables[place].as_ref();
        let by_name = self.evaluation.extent <= Extent::ByName;
        let is_word = by_name && named.is_some_and(|(_, ty)| *ty != bool);
        let value = || match self.prover.scope.learned.get(&place) {
            Some(Learned::Is(term)) if !is_word => self.value(term, place),
            _ => {
                let (before, after) = self.prover.scope.variables.split_at(place + 1);
                let name = before[place].as_ref().map_or("_", |(name, _)| *name);
                let hiding = after.iter().flatten().filter(|(other, _)| *other == name);
                let written = match name {
                    "_" => "an unnamed value".to_string(),
                    name => "outer ".repeat(hiding.count()) + name,
                };
                Value::Variable(place, written.into())
            }
        };
        self.variables[place].get_or_init(value).clone()
    }
}
