use tree_sitter::Node;

use crate::core::Term;
use crate::eval::read_back;
use crate::value::Value;

//
// Public API
//

/// The types that the program leaves out. Each is found by comparing a type that it is part of with another.
#[derive(Default)]
pub struct Unknowns<'s>(Vec<Unknown<'s>>);

pub struct Unknown<'s> {
    /// The parameter that it is the argument for, and what leaves it out.
    pub parameter: &'s str,
    pub node: Node<'s>,
    solution: Option<Value>,
}

impl<'s> Unknowns<'s> {
    pub fn add(&mut self, parameter: &'s str, node: Node<'s>) -> Value {
        self.0.push(Unknown {
            parameter,
            node,
            solution: None,
        });
        Value::Unknown(self.0.len() - 1)
    }

    pub fn count(&self) -> usize {
        self.0.len()
    }

    /// The first of those added since there were this many that nothing has solved.
    pub fn unsolved(&self, since: usize) -> Option<&Unknown<'s>> {
        self.0[since..].iter().find(|it| it.solution.is_none())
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
                let mut pairs = ones.iter().zip(&others);
                one == other && pairs.all(|(one, other)| self.unify(one, other))
            }
            (one, other) => one == other,
        }
    }

    /// The type with each unknown in it that is solved replaced by what it is.
    pub fn solved(&self, ty: &Value) -> Value {
        match ty {
            Value::Unknown(number) => match &self.0[*number].solution {
                Some(solution) => self.solved(solution),
                None => ty.clone(),
            },
            Value::Data(id, arguments) => {
                Value::Data(*id, arguments.iter().map(|it| self.solved(it)).collect())
            }
            _ => ty.clone(),
        }
    }

    /// Writes the solutions into a term, where each of its unknowns is solved.
    pub fn fill(&self, term: &mut Term) {
        match term {
            Term::Unknown { number, depth } => {
                *term = read_back(&self.solved(&Value::Unknown(*number)), *depth);
            }
            Term::Operate(_, parts) | Term::Call(_, parts) => self.fill_all(parts),
            Term::Make(of, _, fields) => {
                self.fill(of);
                self.fill_all(fields);
            }
            Term::Field(_, part, _) | Term::Run(part) => self.fill(part),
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
            Term::Fn(..) | Term::Lambda(..) | Term::SomeRun(_) => {
                unreachable!("only a definition is one, and it states its types")
            }
        }
    }

    fn fill_all<'t>(&self, terms: impl IntoIterator<Item = &'t mut Term>) {
        terms.into_iter().for_each(|term| self.fill(term));
    }

    //
    // Solving
    //

    /// A type that held itself would have no end. An unknown is the type of some value, so it is not `Type`.
    fn solve(&mut self, number: usize, ty: Value) -> bool {
        let fits = ty != Value::Type && !holds(&ty, number);
        if fits {
            self.0[number].solution = Some(ty);
        }
        fits
    }
}

/// Whether the unknown is part of the type, which is called the occurs check.
fn holds(ty: &Value, unknown: usize) -> bool {
    match ty {
        Value::Unknown(number) => *number == unknown,
        Value::Data(_, arguments) => arguments.iter().any(|it| holds(it, unknown)),
        _ => false,
    }
}
