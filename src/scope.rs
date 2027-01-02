use std::collections::BTreeMap;
use std::mem;
use std::rc::Rc;

use crate::core::{Arm, Term};

//
// Public API
//

/// A term and its type.
pub type Typed = (Term, Term);

/// The variables in scope, and what stands in front of the term being elaborated, up to the binder or the body it is
/// under.
#[derive(Default)]
pub struct Scope<'s> {
    /// The innermost is last.
    variables: Vec<Variable<'s>>,
    /// The number of the next that is bound. Those of the definition's parameters come before all others.
    pub count: usize,
    /// The instances that search may find here, by the numbers of their variables.
    pub offered: Vec<usize>,
    /// What is known of variables, by their numbers: the value that one is bound to, or the fact that it is a proof of.
    learned: BTreeMap<usize, Term>,
    before: Vec<Bound>,
    /// Whether no handler is there for what is elaborated.
    pub is_pure: bool,
}

pub struct Variable<'s> {
    number: usize,
    /// It is `_` where it has none.
    name: &'s str,
    /// The variable, whose name in messages is another than that of any that it hides.
    pub term: Term,
    pub ty: Term,
}

/// What a term is not under, while it is elaborated under variables of its own.
pub struct Outer {
    variables: usize,
    first: usize,
    before: Vec<Bound>,
}

/// A term under variables of its own, this many from `first` on, with all that was bound in front of it. With a step among
/// that it is a run.
pub struct Body {
    first: usize,
    count: usize,
    pub term: Term,
    pub ty: Term,
    pub form: Form,
}

impl Body {
    /// A value as a run that does nothing and gives it, where a run is asked for.
    pub fn in_form(self, form: Form) -> Term {
        match (self.form, form) {
            (Form::Value, Form::Run) => done(self.term, self.ty),
            _ => self.term,
        }
    }

    pub fn arm(self, form: Form) -> Arm {
        Arm {
            first: self.first,
            count: self.count,
            body: self.in_form(form),
        }
    }
}

impl<'s> Scope<'s> {
    pub fn local(&self, name: &str) -> Option<Typed> {
        let mut outward = self.variables.iter().rev();
        let found = outward.find(|it| it.name == name)?;
        Some((found.term.clone(), found.ty.clone()))
    }

    /// The nearest variable of such a type.
    pub fn nearest(&self, is_so: impl Fn(&Term) -> bool) -> Option<Term> {
        let mut outward = self.variables.iter().rev();
        outward.find(|it| is_so(&it.ty)).map(|it| it.term.clone())
    }

    pub fn variable(&self, number: usize) -> &Variable<'s> {
        let place = self.variables.partition_point(|it| it.number < number);
        &self.variables[place]
    }

    /// The value that a variable is bound to, if it is to one.
    pub fn bound_to(&self, number: usize) -> Option<&Term> {
        let learned = self.learned.get(&number);
        learned.filter(|it| !matches!(it, Term::Same(_)))
    }

    /// The variables that are bound to a value, by their numbers.
    pub fn names(&self) -> impl Iterator<Item = usize> {
        let learned = self.learned.iter();
        let bound = learned.filter(|(_, it)| !matches!(it, Term::Same(_)));
        bound.map(|(number, _)| *number)
    }

    /// The facts that are known, the nearest last, each with the number of its proof.
    pub fn facts(&self) -> impl Iterator<Item = (usize, &Term)> {
        let facts = self.learned.iter();
        let facts = facts.filter(|(_, it)| matches!(it, Term::Same(_)));
        facts.map(|(number, fact)| (*number, fact))
    }

    pub fn add(&mut self, name: &'s str, ty: Term) -> Term {
        self.count += 1;
        self.add_parameter(self.count - 1, name, ty)
    }

    pub fn add_parameter(&mut self, number: usize, name: &'s str, ty: Term) -> Term {
        let hidden = self.variables.iter().filter(|it| it.name == name).count();
        let written = match name {
            "_" => "an unnamed value".to_string(),
            name => name.to_string() + &"'".repeat(hidden),
        };
        let term = Term::Variable(number, written.into());
        self.variables.push(Variable {
            number,
            name,
            term: term.clone(),
            ty,
        });
        term
    }

    /// What is known of the variable that was added last.
    pub fn learn(&mut self, learned: Term) {
        let last = self.variables.last().unwrap();
        self.learned.insert(last.number, learned);
    }

    pub fn enter(&mut self) -> Outer {
        Outer {
            variables: self.variables.len(),
            first: self.count,
            before: mem::take(&mut self.before),
        }
    }

    /// The term with all that was bound in front of it, under the first `count` of the variables that were added since.
    pub fn leave(&mut self, outer: Outer, count: usize, (term, ty): Typed) -> Body {
        let first = outer.first;
        let mut before = mem::replace(&mut self.before, outer.before);
        self.variables.truncate(outer.variables);
        self.offered.retain(|number| *number < first);
        let _ = self.learned.split_off(&first);
        let is_run = before.iter().any(|it| it.form == Form::Run);
        let form = if is_run { Form::Run } else { Form::Value };
        let last = before.pop_if(|it| it.form == Form::Run && it.variable == term);
        let term = match last {
            // A run whose last step gives what it does ends in that step.
            Some(last) => last.term,
            None if is_run => done(term, ty.clone()),
            None => term,
        };
        let before = before.into_iter();
        let term = before.rfold(term, |term, it| it.in_front_of(term, &ty));
        Body {
            first,
            count,
            term,
            ty,
            form,
        }
    }

    pub fn bind(&mut self, name: &'s str, form: Form, (term, ty): Typed) -> Typed {
        let variable = self.add(name, ty.clone());
        if form == Form::Value {
            self.learn(match &ty {
                Term::Same(_) => ty.clone(),
                _ => term.clone(),
            });
        }
        self.before.push(Bound {
            form,
            variable: variable.clone(),
            term,
            ty: ty.clone(),
        });
        (variable, ty)
    }

    /// Names what a statement gives. If that is what a step gave, it is a variable already.
    pub fn name(&mut self, name: &'s str, (term, ty): Typed) {
        let is_last = |it: &mut Variable| it.name == "_" && it.term == term;
        match self.variables.pop_if(is_last) {
            Some(step) => {
                self.count = step.number;
                let variable = self.add(name, ty);
                self.before.last_mut().unwrap().variable = variable;
            }
            None => {
                let _ = self.bind(name, Form::Value, (term, ty));
            }
        }
    }

    /// What is bound in front where it is a run, whose result then stands for it.
    pub fn standing(&mut self, body: Body) -> Typed {
        let typed = (body.term, body.ty);
        match body.form {
            Form::Run => self.bind("_", Form::Run, typed),
            Form::Value => typed,
        }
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
            Form::Run => Term::Run(Rc::new(result)),
        }
    }
}

fn done(value: Term, ty: Term) -> Term {
    let [ty, value] = [ty, value].map(Rc::new);
    Term::Done { ty, value }
}

//
// What is bound
//

/// A value, or a step, the variable that is its result, and the type of that.
struct Bound {
    form: Form,
    variable: Term,
    term: Term,
    ty: Term,
}

impl Bound {
    /// Binds the result in a body, which gives a `result`.
    fn in_front_of(self, body: Term, result: &Term) -> Term {
        let Term::Variable(variable, _) = self.variable else {
            unreachable!("a result is bound to a variable")
        };
        let [ty, term, body] = [self.ty, self.term, body].map(Rc::new);
        match self.form {
            Form::Value => Term::Let {
                variable,
                ty,
                value: term,
                body,
            },
            Form::Run => Term::Then {
                variable,
                ty,
                result: Rc::new(result.clone()),
                step: term,
                rest: body,
            },
        }
    }
}
