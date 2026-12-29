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
    /// Each binds the innermost variable of the scope as it was then.
    before: Vec<Bound>,
}

/// What a term is not under, while it is elaborated under variables of its own.
pub struct Outer {
    variables: usize,
    before: Vec<Bound>,
}

/// A term, and how many variables were in scope where it was elaborated.
pub struct Operand {
    pub term: Term,
    pub ty: Value,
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

    /// The nearest handler in scope of this type.
    pub fn handler(&self, wanted: &Value) -> Option<Operand> {
        let mut outward = self.variables.iter().rev();
        let is_wanted = |it: &Variable| it.as_ref().is_some_and(|(_, ty)| ty == wanted);
        Some(Operand {
            term: Term::Local(outward.position(is_wanted)?),
            ty: wanted.clone(),
            depth: self.variables.len(),
        })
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
        self.variables.truncate(outer.variables);
        let before = mem::replace(&mut self.before, outer.before).into_iter();
        before.rfold(body, |body, bound| bound.in_front_of(body, result))
    }

    pub fn bind(&mut self, name: Option<&'s str>, form: Form, (term, ty): Typed) -> Typed {
        self.variables.push(name.map(|name| (name, ty.clone())));
        let result = (Term::Local(0), ty.clone());
        self.before.push(Bound { form, term, ty });
        result
    }

    /// One that `goes_first` is bound, so that it is computed before what comes after it. A variable already is.
    pub fn operand(&mut self, computed: Typed, goes_first: bool) -> Operand {
        let (term, ty) = match computed {
            (Term::Local(index), ty) => (Term::Local(index), ty),
            computed if goes_first => self.bind(None, Form::Value, computed),
            computed => computed,
        };
        let depth = self.variables.len();
        Operand { term, ty, depth }
    }

    /// The operand here, under the variables bound since. If there are any, it is a variable itself.
    pub fn placed(&self, operand: Operand) -> Term {
        match operand.term {
            Term::Local(index) => Term::Local(index + self.variables.len() - operand.depth),
            term => term,
        }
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
    pub fn give(self, value: Term, ty: &Value) -> Term {
        match self {
            Form::Value => value,
            Form::Run => Term::Done {
                ty: Box::new(read_back(ty)),
                value: Box::new(value),
            },
        }
    }

    pub fn ty(self, result: &Value) -> Term {
        match self {
            Form::Value => read_back(result),
            Form::Run => Term::Run(Box::new(read_back(result))),
        }
    }
}

//
// What is bound
//

/// A value, or a step, and the type of its result.
struct Bound {
    form: Form,
    term: Term,
    ty: Value,
}

impl Bound {
    /// Binds the result in a body, which gives a `result`.
    fn in_front_of(self, body: Term, result: &Value) -> Term {
        let (ty, term, body) = (
            Box::new(read_back(&self.ty)),
            Box::new(self.term),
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
                result: Box::new(read_back(result)),
                step: term,
                rest: body,
            },
        }
    }
}
