//! Whether a function that calls itself ends, as far as its body shows it. No value has parts without end, so a function
//! ends if every call of itself is on a part of what it was given (Giménez, "Codifying guarded definitions with recursive
//! schemes", 1995).

use std::collections::HashMap;

use crate::core::{Definition, Definitions, Id, Term, What};

//
// Public API
//

/// The parameter in whose place every call of itself has a part of it: a field that a `match` on the parameter binds. Of
/// several it is the one that the function waits for, which is matched outermost. The types that the function takes stay
/// the same, and all else may change. Nothing is said of a function that reaches itself through others, which are in its
/// `group` too.
pub fn on_a_part(definitions: &impl Definitions, group: &[Id]) -> Option<usize> {
    let [id] = group else { return None };
    let Definition { taken, what, .. } = definitions.definition(*id);
    let What::Function { body, .. } = what else {
        unreachable!("only a function reaches itself")
    };
    let mut uses = Uses {
        itself: Term::Global(*id),
        calls: Vec::new(),
        matched: Vec::new(),
        bound: HashMap::new(),
        taken: taken.len(),
    };
    uses.visit(body);
    let each_has = |place, is| uses.calls.iter().all(|given: &Vec<Is>| given[place] == is);
    let is_kept = |place| taken[place] != Term::Type || each_has(place, Is::Parameter(place));
    let mut parameters = uses.matched.iter().copied();
    parameters.find(|place| (0..taken.len()).all(is_kept) && each_has(*place, Is::PartOf(*place)))
}

//
// What a body does with the parameters
//

struct Uses {
    itself: Term,
    /// What each call of itself is given.
    calls: Vec<Vec<Is>>,
    /// The parameters that a `match` is on, the outermost first.
    matched: Vec<usize>,
    /// What is bound in the body, by the numbers of the variables.
    bound: HashMap<usize, Is>,
    /// How many parameters there are, which are the variables before those.
    taken: usize,
}

/// What a value is to the parameter at a place.
#[derive(Clone, Copy, PartialEq)]
enum Is {
    Parameter(usize),
    PartOf(usize),
    Neither,
}

impl Uses {
    /// What the function gives comes before what is on the way to that. Proofs are left out, since they only repeat calls
    /// that the body makes, or that it states something of.
    fn visit(&mut self, term: &Term) {
        match term {
            Term::Proof(_) => return,
            Term::Call(function, given) if **function == self.itself => {
                let given = given.iter().map(|it| self.is(it)).collect();
                self.calls.push(given);
            }
            Term::Let {
                variable, value, ..
            } => {
                self.bound.insert(*variable, self.is(value));
            }
            Term::Match {
                subject, of, arms, ..
            } => {
                let is_bool = matches!(**of, Term::Builtin(_));
                let bound = match self.is(subject) {
                    Is::Parameter(place) if !is_bool => {
                        self.matched.push(place);
                        Is::PartOf(place)
                    }
                    _ => Is::Neither,
                };
                let own = arms.iter().flatten();
                let own = own.flat_map(|arm| arm.first..arm.first + arm.count);
                self.bound.extend(own.map(|number| (number, bound)));
            }
            _ => {}
        }
        let parts = term.parts().into_iter();
        parts.rev().for_each(|it| self.visit(it));
    }

    fn is(&self, term: &Term) -> Is {
        match term {
            Term::Variable(number, _) if *number < self.taken => Is::Parameter(*number),
            Term::Variable(number, _) => self.bound.get(number).copied().unwrap_or(Is::Neither),
            _ => Is::Neither,
        }
    }
}
