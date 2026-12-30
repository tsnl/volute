use tree_sitter::Node;

use crate::core::Term;
use crate::eval::read_back;
use crate::signature::{Parameter, Signature};
use crate::value::Value;

//
// Public API
//

/// The types that the program leaves out. Each is found by comparing a type that it is part of with another.
#[derive(Default)]
pub struct Unknowns<'s> {
    all: Vec<Unknown<'s>>,
    /// Those that have a solution, in the order they were solved in.
    solved: Vec<usize>,
}

pub struct Unknown<'s> {
    /// The parameter that it is the argument for, and what leaves it out.
    pub parameter: &'s str,
    pub node: Node<'s>,
    solution: Option<Value>,
}

impl<'s> Unknowns<'s> {
    pub fn add(&mut self, parameter: &'s str, node: Node<'s>) -> Value {
        self.all.push(Unknown {
            parameter,
            node,
            solution: None,
        });
        Value::Unknown(self.all.len() - 1)
    }

    /// The arguments of a call for the parameters that are types, each unknown.
    pub fn of(&mut self, signature: &Signature<'s>, call: Node<'s>) -> Vec<Option<Value>> {
        let parameters = signature.parameters.iter();
        let argument = |(parameter, ty): &(Parameter<'s>, Term)| {
            (*ty == Term::Type).then(|| self.add(parameter.name, call))
        };
        parameters.map(argument).collect()
    }

    pub fn count(&self) -> usize {
        self.all.len()
    }

    /// The first of those added since there were this many that nothing has solved.
    pub fn unsolved(&self, since: usize) -> Option<&Unknown<'s>> {
        self.all[since..].iter().find(|it| it.solution.is_none())
    }

    /// The first in the type that nothing has solved.
    pub fn unsolved_in(&self, ty: &Value) -> Option<&Unknown<'s>> {
        let ty = self.solved(ty);
        let number = (0..self.all.len()).find(|number| holds(&ty, *number));
        number.map(|number| &self.all[number])
    }

    /// Whether the two could be one type. This solves nothing, and forgets the unknowns added since there were this
    /// many.
    pub fn could_unify(&mut self, one: &Value, other: &Value, count: usize) -> bool {
        let solved = self.solved.len();
        let answer = self.unify(one, other);
        for number in self.solved.drain(solved..) {
            self.all[number].solution = None;
        }
        self.all.truncate(count);
        answer
    }

    /// Whether the two can be one type, which solves the unknowns that must be something for it.
    pub fn unify(&mut self, one: &Value, other: &Value) -> bool {
        match (self.solved(one), self.solved(other)) {
            (Value::Unknown(one), Value::Unknown(other)) if one == other => true,
            // The later one is solved, so that what a call leaves open is only ever its caller's.
            (Value::Unknown(one), Value::Unknown(other)) => {
                self.solve(one.max(other), Value::Unknown(one.min(other)))
            }
            (Value::Unknown(number), ty) | (ty, Value::Unknown(number)) => self.solve(number, ty),
            (Value::Data(one, ones), Value::Data(other, others)) => {
                one == other && self.unify_all(&ones, &others)
            }
            (Value::Fn(ones, one), Value::Fn(others, other)) => {
                ones.len() == others.len()
                    && self.unify_all(&ones, &others)
                    && self.unify(&one, &other)
            }
            (one, other) => one == other,
        }
    }

    fn unify_all(&mut self, ones: &[Value], others: &[Value]) -> bool {
        let mut pairs = ones.iter().zip(others);
        pairs.all(|(one, other)| self.unify(one, other))
    }

    /// The type with each unknown in it that is solved replaced by what it is.
    pub fn solved(&self, ty: &Value) -> Value {
        match ty {
            Value::Unknown(number) => match &self.all[*number].solution {
                Some(solution) => self.solved(solution),
                None => ty.clone(),
            },
            Value::Data(id, arguments) => Value::Data(*id, self.solved_each(arguments)),
            Value::Fn(taken, result) => {
                Value::Fn(self.solved_each(taken), Box::new(self.solved(result)))
            }
            _ => ty.clone(),
        }
    }

    fn solved_each(&self, types: &[Value]) -> Vec<Value> {
        types.iter().map(|it| self.solved(it)).collect()
    }

    /// Writes the solutions into a term, where each of its unknowns is solved.
    pub fn fill(&self, term: &mut Term) {
        match term {
            Term::Unknown { number, depth } => {
                *term = read_back(&self.solved(&Value::Unknown(*number)), *depth);
            }
            Term::Call(part, parts) | Term::Lambda(parts, part) | Term::Fn(parts, part) => {
                self.fill(part);
                self.fill_all(parts);
            }
            Term::Make(of, _, fields) => {
                self.fill(of);
                self.fill_all(fields);
            }
            Term::Field(of, part, _) => self.fill_all([of, part].map(|it| &mut **it)),
            Term::Run(part) | Term::Fact(part, _) => self.fill(part),
            Term::Proof(proof) => self.fill_all(&mut proof.arguments),
            Term::Done { ty, value } => self.fill_all([ty, value].map(|it| &mut **it)),
            Term::Let { ty, value, body } => {
                self.fill_all([ty, value, body].map(|it| &mut **it));
            }
            Term::Then {
                ty,
                result,
                step,
                rest,
            } => self.fill_all([ty, result, step, rest].map(|it| &mut **it)),
            Term::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => {
                self.fill_all([subject, of, result].map(|it| &mut **it));
                self.fill_all(arms.iter_mut().flatten());
                self.fill_all(rest.as_deref_mut());
            }
            Term::Local(_)
            | Term::Global(_)
            | Term::Type
            | Term::Builtin(_)
            | Term::Number(..)
            | Term::Bool(_)
            | Term::Text(_)
            | Term::Unit => {}
            Term::SomeRun(_) => unreachable!("only a witness is one"),
        }
    }

    fn fill_all<'t>(&self, terms: impl IntoIterator<Item = &'t mut Term>) {
        terms.into_iter().for_each(|term| self.fill(term));
    }

    //
    // Solving
    //

    /// A type that held itself would have no end. An unknown is the type of some value, so it is no fact and not `Type`.
    fn solve(&mut self, number: usize, ty: Value) -> bool {
        let is_of_values = !matches!(ty, Value::Type | Value::Fact | Value::Holds(_));
        let fits = is_of_values && !holds(&ty, number);
        if fits {
            self.all[number].solution = Some(ty);
            self.solved.push(number);
        }
        fits
    }
}

/// Whether the unknown is part of the type, which is called the occurs check.
fn holds(ty: &Value, unknown: usize) -> bool {
    ty.any(&|part| *part == Value::Unknown(unknown))
}
