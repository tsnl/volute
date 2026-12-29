use std::mem;

use crate::core::Term;
use crate::eval::read_back;
use crate::value::Value;

//
// Public API
//

/// A term and its type.
pub type Typed = (Term, Value);

/// The type is `None` for a variable that no name reaches.
pub type Variable<'s> = Option<(&'s str, Value)>;

/// The variables in scope, and what stands in front of the term being elaborated, up to the binder or the body it is
/// under.
#[derive(Default)]
pub struct Scope<'s> {
    /// The innermost is last.
    pub variables: Vec<Variable<'s>>,
    /// The instances that search may find here, each by how many variables were in scope before it.
    pub offered: Vec<usize>,
    /// Each binds the innermost variable of the scope as it was then.
    before: Vec<Bound>,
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
pub struct Operand {
    pub term: Term,
    depth: usize,
}

impl<'s> Scope<'s> {
    pub fn local(&self, name: &str) -> Option<Typed> {
        let mut outward = self.variables.iter().rev().enumerate();
        outward.find_map(|(index, variable)| match variable {
            Some((other, ty)) if *other == name => Some((Term::Local(index), ty.clone())),
            _ => None,
        })
    }

    /// What the variable at an index is to a type that names it.
    pub fn variable(&self, index: usize) -> Value {
        let before = self.variables.len() - 1 - index;
        let named = self.variables[before].as_ref();
        Value::Variable(before, named.expect("a type has a name").0.into())
    }

    /// The term for a type that stands here.
    pub fn read_back(&self, ty: &Value) -> Term {
        read_back(ty, self.variables.len())
    }

    /// The nearest variable of this type.
    pub fn nearest(&self, wanted: &Value) -> Option<Operand> {
        let mut outward = self.variables.iter().rev();
        let is_wanted = |it: &Variable| it.as_ref().is_some_and(|(_, ty)| ty == wanted);
        Some(self.here(Term::Local(outward.position(is_wanted)?)))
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
        let before = mem::replace(&mut self.before, outer.before).into_iter();
        before.enumerate().rfold(body, |body, (number, bound)| {
            bound.in_front_of(body, result, first + number)
        })
    }

    pub fn bind(&mut self, name: Option<&'s str>, form: Form, (term, ty): Typed) -> Typed {
        self.variables.push(name.map(|name| (name, ty.clone())));
        let result = (Term::Local(0), ty.clone());
        let term = Some(term);
        self.before.push(Bound { form, term, ty });
        result
    }

    /// Binds what is computed here, in its turn, and elaborated later.
    pub fn reserve(&mut self, form: Form, ty: Value) -> Reserved {
        let place = self.variables.len();
        self.variables.push(None);
        self.before.push(Bound {
            form,
            term: None,
            ty,
        });
        Reserved { place, form }
    }

    /// Takes the reserved variable out of scope, and those bound after it.
    pub fn go_back_to(&mut self, reserved: &Reserved) -> Vec<Variable<'s>> {
        self.variables.split_off(reserved.place)
    }

    /// Gives the reserved variable, the first of those taken out, its term, and puts them back.
    pub fn return_with(&mut self, taken: Vec<Variable<'s>>, term: Term) {
        let index = self.before.len() - taken.len();
        self.before[index].term = Some(term);
        self.variables.extend(taken);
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

/// An instance under this many more variables. What it is made of is types, variables and other instances.
fn under(term: Term, more: usize) -> Term {
    match term {
        Term::Local(index) => Term::Local(index + more),
        Term::Unknown { number, depth } => Term::Unknown {
            number,
            depth: depth + more,
        },
        Term::Call(function, arguments) if more > 0 => {
            let arguments = arguments.into_iter().map(|it| under(it, more));
            Term::Call(function, arguments.collect())
        }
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
