use std::cell::OnceCell;
use std::rc::Rc;

use crate::core::{Definitions, Term, What};
use crate::eval::{BY_EVALUATION, Evaluation, STEPS, read_back, read_back_where, written};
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
}

impl Prover<'_, '_> {
    /// The proof that a test is `true`, where the test is under a variable for each of these arguments. If there is
    /// none, what a message says of it.
    pub fn proof(&self, test: &Term, arguments: &[Term]) -> Result<Term, String> {
        let depth = self.scope.variables.len();
        let work = self.work(false);
        let given: Vec<OnceCell<Value>> = arguments.iter().map(|_| OnceCell::new()).collect();
        let goal = work.evaluation.value(test, &|index| {
            let place = arguments.len() - 1 - index;
            let value = || work.value(&arguments[place], depth);
            given[place].get_or_init(value).clone()
        });
        if work.evaluation.is_spent() {
            return Err(format!("which is not worked out in {STEPS} steps"));
        }
        match goal {
            Value::Bool(false) => Err("which is false here".to_string()),
            Value::Bool(true) => Ok(read_back(&Value::Proof(BY_EVALUATION, vec![goal]), depth)),
            goal => {
                let mut proofs = self.known().filter_map(|it| self.proof_from(it, &goal));
                proofs.next().ok_or_else(|| self.not_proved(&goal))
            }
        }
    }

    /// The proof of the goal if the statement is the goal, or if the goal is that the statement's test is not so.
    fn proof_from(&self, known: Statement, goal: &Value) -> Option<Term> {
        let depth = self.scope.variables.len() + known.before.len();
        let is_so = |test: &Value, outcome| {
            known.outcome == outcome && known.read_back(depth) == read_back(test, depth)
        };
        let proof = match self.operands_of("bool.not", goal) {
            _ if is_so(goal, true) => known.proof.clone(),
            Some([test]) if is_so(test, false) => Value::Proof(
                "Volute.not_of",
                vec![known.test.clone(), known.proof.clone()],
            ),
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
        let goal = written(self.known, goal);
        format!("and nothing proves `{goal}`; {known}")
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
        let work = self.work(true);
        let test = work.value(test, place);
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
        let part = |test: &Value, outcome, theorem, about: Vec<Value>| {
            let mut whole = whole.clone();
            whole.bind(outside);
            let proof = Value::Proof(theorem, [about, vec![whole.proof]].concat());
            let test = test.clone();
            Statement {
                test,
                outcome,
                proof,
                ..whole
            }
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
            let right = part(&arm.body, *outcome, of_right, about);
            let mut both = left.clone();
            both.bind(outside);
            let mut bound = right.bound;
            bound.push((arm.first, both.proof));
            let right = Statement {
                before: both.before,
                bound,
                ..right
            };
            return vec![left, right];
        }
        if let Some([negated]) = self.operands_of("bool.not", test) {
            let theorem = match outcome {
                true => "Volute.of_not",
                false => "Volute.of_not_not",
            };
            return vec![part(negated, !outcome, theorem, vec![negated.clone()])];
        }
        let reversed = [
            ("i32.lt", "i32_le", "Volute.i32.le_of_not_lt"),
            ("i32.le", "i32_lt", "Volute.i32.lt_of_not_le"),
        ];
        let reversed = reversed.iter().filter(|_| !outcome);
        let reversed = reversed.filter_map(|(row, other, theorem)| {
            let operands = self.operands_of(row, test)?;
            let operands: Vec<Value> = operands.iter().rev().cloned().collect();
            let other = Value::Function(self.known.in_the_prelude(other));
            let test = Value::Call(Box::new(other), operands.clone());
            Some(part(&test, true, theorem, operands))
        });
        reversed.collect()
    }

    /// Those of an operator that waits for one of them, if the value is a call of this row of `primitives`.
    fn operands_of<'v>(&self, name: &str, value: &'v Value) -> Option<&'v [Value]> {
        let Value::Call(function, operands) = value else {
            return None;
        };
        let Value::Function(id) = **function else {
            return None;
        };
        if self.known.is_opaque(id) {
            return None;
        }
        match self.known.what(id) {
            What::Primitive { row, .. } if PRIMITIVES[*row].name == name => Some(operands),
            _ => None,
        }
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
    fn work(&self, keeps_proofs: bool) -> Work<'_, 'k, 's> {
        let variables = self.scope.variables.iter();
        Work {
            prover: self,
            evaluation: Evaluation::of_a_statement(self.known, keeps_proofs),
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

    fn variable(&self, place: usize) -> Value {
        let value = || match self.prover.scope.learned(place) {
            Some(Learned::Is(term)) => self.value(term, place),
            _ => {
                let named = self.prover.scope.variables[place].as_ref();
                let name = named.map_or("_", |(name, _)| *name);
                Value::Variable(place, name.into())
            }
        };
        self.variables[place].get_or_init(value).clone()
    }
}
