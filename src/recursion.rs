//! Whether a function that calls itself ends, as far as its body shows it. No value has parts without end, so a function
//! ends if every call of itself is on a part of what it was given (Giménez, "Codifying guarded definitions with recursive
//! schemes", 1995).

use std::mem;

use crate::core::{Definitions, Id, Term, What};
use crate::eval::{bound_in_arm, unboxed};

//
// Public API
//

/// The parameter in whose place every call of itself has a part of it: a field that a `match` on the parameter binds,
/// where the function returns what the `match` gives. Of several it is the one that is matched so first. The types that
/// the function takes stay the same, and all else may change. Nothing is said of a function that reaches itself through
/// others, which are in its `group` too.
pub fn on_a_part(definitions: &impl Definitions, group: &[Id]) -> Option<usize> {
    let [id] = group else { return None };
    let What::Value {
        value: Term::Lambda(taken, body),
        ..
    } = definitions.what(*id)
    else {
        unreachable!("only a function reaches itself")
    };
    let mut uses = Uses {
        definitions,
        itself: Term::Global(*id),
        calls: Vec::new(),
        matched: Vec::new(),
        scope: (0..taken.len()).map(Is::Parameter).collect(),
        is_returned: true,
    };
    uses.visit_in_place(body);
    let each_has = |place, is| uses.calls.iter().all(|given: &Vec<Is>| given[place] == is);
    let is_kept = |place| taken[place] != Term::Type || each_has(place, Is::Parameter(place));
    let mut parameters = uses.matched.iter().copied();
    parameters.find(|place| (0..taken.len()).all(is_kept) && each_has(*place, Is::PartOf(*place)))
}

//
// What a body does with the parameters
//

struct Uses<'d, D> {
    definitions: &'d D,
    itself: Term,
    /// What each call of itself is given.
    calls: Vec<Vec<Is>>,
    /// The parameters that a returned `match` is on, in this order: the body waits for the first.
    matched: Vec<usize>,
    /// The innermost is last.
    scope: Vec<Is>,
    /// Whether what is visited is what the function returns, and not only something on the way to that.
    is_returned: bool,
}

/// What a value is to the parameter at a place.
#[derive(Clone, Copy, PartialEq)]
enum Is {
    Parameter(usize),
    PartOf(usize),
    Neither,
}

impl<D: Definitions> Uses<'_, D> {
    /// A term on the way to what the one around it gives: an argument, a test.
    fn visit(&mut self, term: &Term) {
        let is_returned = mem::take(&mut self.is_returned);
        self.visit_in_place(term);
        self.is_returned = is_returned;
    }

    /// A term that gives what the one around it gives: what follows a binding, or an arm. Proofs are left out, since they
    /// only repeat calls that the body makes, or that it states something of.
    fn visit_in_place(&mut self, term: &Term) {
        match unboxed(self.definitions, term) {
            Term::Call(function, given) => {
                self.visit(function);
                given.iter().for_each(|it| self.visit(it));
                if **function == self.itself {
                    self.calls
                        .push(given.iter().map(|it| self.is(it)).collect());
                }
            }
            Term::Make(_, _, fields) => fields.iter().for_each(|it| self.visit(it)),
            Term::Field(_, part, _) | Term::Fact(part, _) => self.visit(part),
            Term::Let { ty, value, body } => {
                self.visit(ty);
                self.visit(value);
                self.visit_under(1, self.is(value), body);
            }
            Term::Match {
                subject,
                of,
                arms,
                rest,
                ..
            } => {
                self.visit(subject);
                let is_bool = matches!(**of, Term::Builtin(_));
                let bound = match self.is(subject) {
                    Is::Parameter(place) if self.is_returned && !is_bool => {
                        self.matched.push(place);
                        Is::PartOf(place)
                    }
                    _ => Is::Neither,
                };
                for (case, arm) in arms.iter().enumerate() {
                    let count = bound_in_arm(self.definitions, of, case);
                    arm.iter().for_each(|it| self.visit_under(count, bound, it));
                }
                rest.iter().for_each(|it| self.visit_in_place(it));
            }
            _ => {}
        }
    }

    fn visit_under(&mut self, count: usize, is: Is, body: &Term) {
        let outside = self.scope.len();
        self.scope.resize(outside + count, is);
        self.visit_in_place(body);
        self.scope.truncate(outside);
    }

    fn is(&self, term: &Term) -> Is {
        match unboxed(self.definitions, term) {
            Term::Local(index) => self.scope[self.scope.len() - 1 - index],
            _ => Is::Neither,
        }
    }
}
