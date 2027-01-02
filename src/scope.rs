use std::collections::BTreeMap;
use std::mem;

use crate::core::Term;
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
    /// Whether no handler is there for what is elaborated.
    pub is_pure: bool,
}

/// What a term is not under, while it is elaborated under variables of its own.
pub struct Outer {
    variables: usize,
    before: Vec<Bound>,
}

/// A term under variables of its own, with all that was bound in front of it. With a step among that it is a run.
pub struct Body {
    pub term: Term,
    pub ty: Value,
    pub form: Form,
    /// How many variables are in scope for it.
    depth: usize,
}

impl Body {
    /// A value as a run that does nothing and gives it, where a run is asked for.
    pub fn in_form(self, form: Form) -> Term {
        match (self.form, form) {
            (Form::Value, Form::Run) => Term::Done {
                ty: Box::new(read_back(&self.ty, self.depth)),
                value: Box::new(self.term),
            },
            _ => self.term,
        }
    }
}

/// A term, and how many variables were in scope where it was elaborated.
pub struct Operand {
    term: Term,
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
        learned.filter(|it| !matches!(it, Term::Same(_)))
    }

    /// The facts that are known, the nearest first, each with the place of its proof.
    pub fn facts(&self) -> impl Iterator<Item = (usize, &Term)> {
        let inward = self.learned.iter().rev();
        let facts = inward.filter(|(_, it)| matches!(it, Term::Same(_)));
        facts.map(|(place, fact)| (*place, fact))
    }

    /// The term for a type that stands here.
    pub fn read_back(&self, ty: &Value) -> Term {
        read_back(ty, self.variables.len())
    }

    /// The nearest variable of such a type.
    pub fn nearest(&self, is_so: impl Fn(&Value) -> bool) -> Option<Term> {
        let mut outward = self.variables.iter().rev();
        outward.position(|(_, ty)| is_so(ty)).map(Term::Local)
    }

    pub fn here(&self, term: Term) -> Operand {
        let depth = self.variables.len();
        Operand { term, depth }
    }

    /// The operand here, where a step may have been bound since.
    pub fn placed(&self, Operand { mut term, depth }: Operand) -> Term {
        term.shift(self.variables.len() - depth, 0);
        term
    }

    pub fn enter(&mut self, variables: impl IntoIterator<Item = Variable<'s>>) -> Outer {
        let outer = Outer {
            variables: self.variables.len(),
            before: mem::take(&mut self.before),
        };
        self.variables.extend(variables);
        outer
    }

    /// The term with all that was bound in front of it.
    pub fn leave(&mut self, outer: Outer, (mut term, ty): Typed) -> Body {
        let depth = self.variables.len() - self.before.len();
        let mut before = mem::replace(&mut self.before, outer.before);
        self.variables.truncate(outer.variables);
        self.offered.retain(|place| *place < outer.variables);
        let _ = self.learned.split_off(&outer.variables);
        let is_run = before.iter().any(|it| it.form == Form::Run);
        let form = if is_run { Form::Run } else { Form::Value };
        // A run whose last step gives what it does ends in that step, which takes its place.
        let ends_in_a_step = before.last().is_some_and(|it| it.form == Form::Run);
        if ends_in_a_step && term == Term::Local(0) {
            term = before.pop().unwrap().term;
        } else if is_run {
            let ty = Box::new(read_back(&ty, depth + before.len()));
            let value = Box::new(term);
            term = Term::Done { ty, value };
        }
        let bound = before.into_iter().enumerate();
        let term = bound.rfold(term, |term, (number, it)| {
            it.in_front_of(term, &ty, depth + number)
        });
        Body {
            term,
            ty,
            form,
            depth,
        }
    }

    pub fn bind(&mut self, name: Option<&'s str>, form: Form, (term, ty): Typed) -> Typed {
        let outside = self.variables.len();
        self.variables.push((name.unwrap_or("_"), ty.clone()));
        if form == Form::Value {
            self.learn(match &ty {
                Value::Same(_) => read_back(&ty, outside),
                _ => term.clone(),
            });
        }
        let result = (Term::Local(0), ty.clone());
        self.before.push(Bound { form, term, ty });
        result
    }

    /// What is bound in front where it is a run, whose result then stands for it.
    pub fn standing(&mut self, body: Body) -> Typed {
        let typed = (body.term, body.ty);
        match body.form {
            Form::Run => self.bind(None, Form::Run, typed),
            Form::Value => typed,
        }
    }

    /// Of the innermost variable.
    pub fn learn(&mut self, learned: Term) {
        self.learned.insert(self.variables.len() - 1, learned);
    }
}

//
// What a term of core is to its result
//

/// The result itself, or a run that gives it.
#[derive(Clone, Copy, PartialEq)]
pub enum Form {
    Value,
    Run,
}

impl Form {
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

/// A value, or a step, and the type of its result.
struct Bound {
    form: Form,
    term: Term,
    ty: Value,
}

impl Bound {
    /// Binds the result in a body, which gives a `result`, where this many variables are in scope.
    fn in_front_of(self, body: Term, result: &Value, depth: usize) -> Term {
        let (ty, term, body) = (
            Box::new(read_back(&self.ty, depth)),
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
                result: Box::new(read_back(result, depth)),
                step: term,
                rest: body,
            },
        }
    }
}
