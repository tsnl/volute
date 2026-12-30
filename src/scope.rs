use std::collections::BTreeMap;
use std::mem;

use crate::core::{Proof, Term};
use crate::eval::read_back;
use crate::value::Value;

//
// Public API
//

/// A term and its type.
pub type Typed = (Term, Value);

/// Its name, which is `_` where it has none, and its type.
pub type Variable<'s> = (&'s str, Value);

/// The variables in scope, and what stands in front of the term being elaborated, up to the binder or the body it is
/// under.
#[derive(Default)]
pub struct Scope<'s> {
    /// The innermost is last.
    pub variables: Vec<Variable<'s>>,
    /// The instances that search may find here, each by how many variables were in scope before it.
    pub offered: Vec<usize>,
    /// What is known of variables, each by how many were in scope before it: the value that it is bound to, or the fact that
    /// it is a proof of. A term is under those.
    pub learned: BTreeMap<usize, Term>,
    /// Each binds the innermost variable of the scope as it was then.
    before: Vec<Bound>,
}

/// The variables taken out of scope while one that was reserved is elaborated, and what is known of them.
pub struct Taken<'s> {
    variables: Vec<Variable<'s>>,
    learned: BTreeMap<usize, Term>,
}

/// What a term is not under, while it is elaborated under variables of its own.
pub struct Outer {
    variables: usize,
    before: Vec<Bound>,
}

/// A variable whose term is not elaborated yet, and how many were in scope before it.
pub struct Reserved {
    place: usize,
    pub form: Form,
}

impl Reserved {
    pub fn operand(&self) -> Operand {
        Operand {
            term: Term::Local(0),
            depth: self.place + 1,
        }
    }
}

/// A term, and how many variables were in scope where it was elaborated.
#[derive(Clone)]
pub struct Operand {
    pub term: Term,
    depth: usize,
}

impl<'s> Scope<'s> {
    pub fn local(&self, name: &str) -> Option<Typed> {
        let mut outward = self.variables.iter().rev().enumerate();
        let found = outward.find(|(_, (other, _))| *other == name);
        found.map(|(index, (_, ty))| (Term::Local(index), ty.clone()))
    }

    /// What the variable at an index is to a type that names it.
    pub fn variable(&self, index: usize) -> Value {
        let place = self.variables.len() - 1 - index;
        Value::Variable(place, self.variables[place].0.into())
    }

    /// What the variable at a place is to a statement, if nothing more is known of it. Messages tell it from those that hide
    /// it.
    pub fn unknown(&self, place: usize) -> Value {
        let name = self.variables[place].0;
        let further_in = self.variables[place + 1..].iter();
        let hiding = further_in.filter(|(other, _)| *other == name);
        let written = match name {
            "_" => "an unnamed value".to_string(),
            name => "outer ".repeat(hiding.count()) + name,
        };
        Value::Variable(place, written.into())
    }

    /// The value that a variable is bound to, if it is to one.
    pub fn bound_to(&self, place: usize) -> Option<&Term> {
        let learned = self.learned.get(&place);
        learned.filter(|it| !matches!(it, Term::Fact(..)))
    }

    /// The facts that are known, the nearest first, each with the place of its proof.
    pub fn facts(&self) -> impl Iterator<Item = (usize, &Term)> {
        let inward = self.learned.iter().rev();
        let facts = inward.filter(|(_, it)| matches!(it, Term::Fact(..)));
        facts.map(|(place, fact)| (*place, fact))
    }

    /// The term for a type that stands here.
    pub fn read_back(&self, ty: &Value) -> Term {
        read_back(ty, self.variables.len())
    }

    /// The nearest variable of such a type.
    pub fn nearest(&self, is_so: impl Fn(&Value) -> bool) -> Option<Operand> {
        let mut outward = self.variables.iter().rev();
        let index = outward.position(|(_, ty)| is_so(ty))?;
        Some(self.here(Term::Local(index)))
    }

    pub fn here(&self, term: Term) -> Operand {
        let depth = self.variables.len();
        Operand { term, depth }
    }

    pub fn enter(&mut self, variables: impl IntoIterator<Item = Variable<'s>>) -> Outer {
        let outer = Outer {
            variables: self.variables.len(),
            before: mem::take(&mut self.before),
        };
        self.variables.extend(variables);
        outer
    }

    /// The body with all that was bound in front of it. It gives a `result`.
    pub fn leave(&mut self, outer: Outer, body: Term, result: &Value) -> Term {
        let first = self.variables.len() - self.before.len();
        self.variables.truncate(outer.variables);
        self.offered.retain(|place| *place < outer.variables);
        let _ = self.learned.split_off(&outer.variables);
        let before = mem::replace(&mut self.before, outer.before).into_iter();
        before.enumerate().rfold(body, |body, (number, bound)| {
            bound.in_front_of(body, result, first + number)
        })
    }

    pub fn bind(&mut self, name: Option<&'s str>, form: Form, (term, ty): Typed) -> Typed {
        let outside = self.variables.len();
        self.variables.push((name.unwrap_or("_"), ty.clone()));
        if let Form::Value = form {
            self.learn(match &ty {
                Value::Came(..) => read_back(&ty, outside),
                _ => term.clone(),
            });
        }
        let result = (Term::Local(0), ty.clone());
        let term = Some(term);
        self.before.push(Bound { form, term, ty });
        result
    }

    /// Binds what is computed here, in its turn, and elaborated later.
    pub fn reserve(&mut self, form: Form, ty: Value) -> Reserved {
        let place = self.variables.len();
        self.variables.push(("_", ty.clone()));
        self.before.push(Bound {
            form,
            term: None,
            ty,
        });
        Reserved { place, form }
    }

    /// Takes the reserved variable out of scope, and those bound after it.
    pub fn go_back_to(&mut self, reserved: &Reserved) -> Taken<'s> {
        Taken {
            learned: self.learned.split_off(&reserved.place),
            variables: self.variables.split_off(reserved.place),
        }
    }

    /// Gives the reserved variable, the first of those taken out, its term, and puts them back.
    pub fn return_with(&mut self, taken: Taken<'s>, term: Term) {
        let index = self.before.len() - taken.variables.len();
        let bound = &mut self.before[index];
        bound.term = Some(term.clone());
        if let Form::Value = bound.form {
            self.learned.insert(self.variables.len(), term);
        }
        self.variables.extend(taken.variables);
        self.learned.extend(taken.learned);
    }

    /// Of the innermost variable.
    pub fn learn(&mut self, learned: Term) {
        self.learned.insert(self.variables.len() - 1, learned);
    }

    /// One that `goes_first` is bound, so that it is computed before what comes after it. A variable already is.
    pub fn operand(&mut self, computed: Typed, goes_first: bool) -> Operand {
        let (term, _) = match computed {
            (Term::Local(index), ty) => (Term::Local(index), ty),
            computed if goes_first => self.bind(None, Form::Value, computed),
            computed => computed,
        };
        self.here(term)
    }

    /// The operand here, under the variables bound since. If there are any, it is a variable itself, or an instance.
    pub fn placed(&self, operand: Operand) -> Term {
        under(operand.term, self.variables.len() - operand.depth)
    }
}

/// An instance under this many more variables. What it is made of is types, variables, other instances, and proofs, each
/// a theorem at such as these.
fn under(term: Term, more: usize) -> Term {
    let each = |terms: Vec<Term>| terms.into_iter().map(|it| under(it, more)).collect();
    match term {
        Term::Local(index) => Term::Local(index + more),
        Term::Unknown { number, depth } => Term::Unknown {
            number,
            depth: depth + more,
        },
        Term::Call(function, arguments) if more > 0 => Term::Call(function, each(arguments)),
        Term::Proof(Proof { theorem, arguments }) => Term::Proof(Proof {
            theorem,
            arguments: each(arguments),
        }),
        term => term,
    }
}

//
// What a term of core is to its result
//

/// The result itself, or a run that gives it.
#[derive(Clone, Copy)]
pub enum Form {
    Value,
    Run,
}

impl Form {
    pub fn give(self, value: Term, ty: Term) -> Term {
        match self {
            Form::Value => value,
            Form::Run => Term::Done {
                ty: Box::new(ty),
                value: Box::new(value),
            },
        }
    }

    pub fn ty(self, result: Term) -> Term {
        match self {
            Form::Value => result,
            Form::Run => Term::Run(Box::new(result)),
        }
    }
}

//
// What is bound
//

/// A value, or a step, and the type of its result. There is no term while its place is only reserved.
struct Bound {
    form: Form,
    term: Option<Term>,
    ty: Value,
}

impl Bound {
    /// Binds the result in a body, which gives a `result`, where this many variables are in scope.
    fn in_front_of(self, body: Term, result: &Value, depth: usize) -> Term {
        let (ty, term, body) = (
            Box::new(read_back(&self.ty, depth)),
            Box::new(self.term.expect("what is reserved is given its term")),
            Box::new(body),
        );
        match self.form {
            Form::Value => Term::Let {
                ty,
                value: term,
                body,
            },
            Form::Run => Term::Then {
                ty,
                result: Box::new(read_back(result, depth)),
                step: term,
                rest: body,
            },
        }
    }
}
