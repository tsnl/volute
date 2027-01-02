use tree_sitter::Node;

use crate::core::Term;
use crate::signature::{Parameter, Signature};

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
    solution: Option<Term>,
}

impl<'s> Unknowns<'s> {
    pub fn add(&mut self, parameter: &'s str, node: Node<'s>) -> Term {
        self.all.push(Unknown {
            parameter,
            node,
            solution: None,
        });
        Term::Unknown(self.all.len() - 1)
    }

    /// The arguments of a call for the parameters that are types, each unknown.
    pub fn of(&mut self, signature: &Signature<'s>, call: Node<'s>) -> Vec<Option<Term>> {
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
    pub fn unsolved_in(&self, ty: &Term) -> Option<&Unknown<'s>> {
        let ty = self.solved(ty);
        let number = (0..self.all.len()).find(|number| holds(&ty, *number));
        number.map(|number| &self.all[number])
    }

    /// Whether the two could be one type. This solves nothing, and forgets the unknowns added since there were this
    /// many.
    pub fn could_unify(&mut self, one: &Term, other: &Term, count: usize) -> bool {
        let solved = self.solved.len();
        let answer = self.unify(one, other);
        for number in self.solved.drain(solved..) {
            self.all[number].solution = None;
        }
        self.all.truncate(count);
        answer
    }

    /// Whether the two can be one type, which solves the unknowns that must be something for it.
    pub fn unify(&mut self, one: &Term, other: &Term) -> bool {
        match (self.solved(one), self.solved(other)) {
            (Term::Unknown(one), Term::Unknown(other)) if one == other => true,
            // The later one is solved, so that what a call leaves open is only ever its caller's.
            (Term::Unknown(one), Term::Unknown(other)) => {
                self.solve(one.max(other), Term::Unknown(one.min(other)))
            }
            (Term::Unknown(number), ty) | (ty, Term::Unknown(number)) => self.solve(number, ty),
            (Term::Data(one, ones), Term::Data(other, others)) => {
                one == other && self.unify_all(&ones, &others)
            }
            (Term::Fn(_, ones, one), Term::Fn(_, others, other)) => {
                ones.len() == others.len()
                    && self.unify_all(&ones, &others)
                    && self.unify(&one, &other)
            }
            (one, other) => one == other,
        }
    }

    fn unify_all(&mut self, ones: &[Term], others: &[Term]) -> bool {
        let mut pairs = ones.iter().zip(others);
        pairs.all(|(one, other)| self.unify(one, other))
    }

    /// The type, or any other term, with what each unknown in it is that is solved.
    pub fn solved(&self, term: &Term) -> Term {
        term.clone().but(&mut |it| match it {
            Term::Unknown(number) => self.all[*number]
                .solution
                .as_ref()
                .map(|it| self.solved(it)),
            _ => None,
        })
    }

    //
    // Solving
    //

    /// A type that held itself would have no end. An unknown is the type of some value, so it is no fact and not `Type`.
    fn solve(&mut self, number: usize, ty: Term) -> bool {
        let is_of_values = !matches!(ty, Term::Type | Term::Same(_));
        let fits = is_of_values && !holds(&ty, number);
        if fits {
            self.all[number].solution = Some(ty);
            self.solved.push(number);
        }
        fits
    }
}

/// Whether the unknown is part of the type, which is called the occurs check.
fn holds(ty: &Term, unknown: usize) -> bool {
    ty.any(&|part| *part == Term::Unknown(unknown))
}
