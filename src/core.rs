//! What the elaborator produces: one kind of term for values and types, with nothing left to infer.

use std::collections::BTreeMap;
use std::hash::{Hash, Hasher};
use std::mem;
use std::rc::Rc;

use crate::report::Place;

pub struct Program {
    pub definitions: Vec<Definition>,
    /// Functions that all reach each other, types that all hold each other, or a definition alone. Each comes after
    /// those it uses.
    pub groups: Vec<Vec<Id>>,
    pub main: Id,
}

/// Where a definition is found: a program, or as much of one as is elaborated.
pub trait Definitions {
    /// As messages write it.
    fn name(&self, id: Id) -> String;

    /// Where the arguments that a call writes are among all that the function is given, in the order written.
    fn round(&self, _: Id, count: usize) -> Vec<usize> {
        (0..count).collect()
    }

    fn definition(&self, id: Id) -> &Definition;

    fn cases(&self, id: Id) -> &[Case] {
        match &self.definition(id).what {
            What::Data(cases) => cases,
            _ => unreachable!("only a struct and an enum have cases"),
        }
    }

    /// As messages write it. That of a struct has the struct's own name.
    fn name_of_case(&self, id: Id, case: usize) -> String {
        let (of, cases) = (self.name(id), self.cases(id));
        let case = &cases[case].name;
        match cases.len() == 1 && of.rsplit('.').next() == Some(case) {
            true => of,
            false => format!("{of}.{case}"),
        }
    }

    /// Whether nothing is known of what this gives but its type.
    fn is_opaque(&self, id: Id) -> bool {
        self.definition(id).is_opaque()
    }

    /// The functions that an `impl` makes its instance of, under what it takes, if this is one that makes it.
    fn instance_fields(&self, id: Id) -> Option<&[Term]> {
        let What::Function { body, .. } = &self.definition(id).what else {
            return None;
        };
        match body {
            Term::Make(of, _, fields) if self.is_class(of.data().0) => Some(fields),
            _ => None,
        }
    }

    /// Whether the type has a function for a field. A value of it is known while compiling.
    fn is_class(&self, id: Id) -> bool {
        let What::Data(cases) = &self.definition(id).what else {
            return false;
        };
        let mut fields = cases.iter().flat_map(|case| &case.fields);
        fields.any(|field| matches!(field.ty, Term::Fn(..)))
    }
}

impl Definitions for Program {
    fn name(&self, id: Id) -> String {
        self.definitions[id.0].name.clone()
    }

    fn definition(&self, id: Id) -> &Definition {
        &self.definitions[id.0]
    }
}

/// An index into a program's definitions. Two types of the same fields are different types: a type is its `Id`, and
/// what it is applied to.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub struct Id(pub usize);

pub struct Definition {
    /// A program may use a name of the prelude's, or of another module's, for something of its own.
    pub module: String,
    pub name: String,
    pub place: Place,
    /// The types of the parameters, which are the variables from 0 on.
    pub taken: Vec<Term>,
    /// The type of what this is, or of what it gives. A program gives a `Run`.
    pub result: Term,
    pub what: What,
}

pub enum What {
    Constant(Term),
    /// One that gives a `Type` is there for types to name. An `impl` is a function of what it asks for, whose body makes the
    /// instance.
    Function {
        body: Term,
        /// Where it reaches itself.
        recursion: Option<Recursion>,
    },
    /// A function that the compiler supplies, by its row in `primitives`.
    Primitive(usize),
    /// A function that the host supplies, named by a module and a name in it, and some value that it could give.
    Extern {
        module: String,
        name: String,
        witness: Term,
    },
    /// A struct has one case, of its own name, and an enum any number.
    Data(Vec<Case>),
}

/// What is known of a function that reaches itself.
pub enum Recursion {
    /// Every call of itself is on a part of the parameter at this place, so it ends.
    OnAPart(usize),
    /// Nothing says that it ends. This is a value of the type that it gives.
    Unknown(Term),
}

impl Definition {
    /// Whether the kernel is told its type alone, and not that it is its body. A lemma counts as such: the kernel is told
    /// both, but any two proofs of a fact are equal to it.
    pub fn is_opaque(&self) -> bool {
        let is_a_lemma = matches!(self.result, Term::Same(_));
        is_a_lemma || self.what.witness().is_some()
    }
}

impl What {
    /// What shows the kernel that the type of an opaque function has a value.
    pub fn witness(&self) -> Option<&Term> {
        match self {
            What::Extern { witness, .. }
            | What::Function {
                recursion: Some(Recursion::Unknown(witness)),
                ..
            } => Some(witness),
            _ => None,
        }
    }
}

#[derive(Clone)]
pub struct Case {
    pub name: String,
    pub fields: Vec<Field>,
}

#[derive(Clone)]
pub struct Field {
    pub name: String,
    pub ty: Term,
}

/// What a program says, and what that evaluates to: types and values alike. A variable is a number that no other variable
/// in scope has, so a term means the same wherever they are in scope. What a definition takes is numbered from 0 on.
#[derive(Clone, PartialEq, Eq, Hash)]
pub enum Term {
    /// Its number, and its name as messages write it.
    Variable(usize, Rc<str>),
    /// A type that is not known yet, by its number in `unify`. None is left when the elaborator ends.
    Unknown(usize),
    /// A function, an `impl` or a constant.
    Global(Id),
    /// The type of types.
    Type,
    Builtin(Builtin),
    /// A struct or an enum, at an argument for each of its parameters.
    Data(Id, Rc<[Term]>),
    Number(i128, Builtin),
    Bool(bool),
    Text(Rc<str>),
    /// The value of `unit`.
    Unit,
    /// The statement that two values of a type are one: the type, and the two. It is the type of its proofs, which are erased.
    Same(Rc<[Term; 3]>),
    Proof(Proof),
    /// The type of a function: the type of each parameter, which are numbered from the number on, and its result's.
    /// A type or an instance is known while compiling, and the function is copied for each.
    Fn(usize, Rc<[Term]>, Rc<Term>),
    /// Binds a variable of each type in its body, numbered from the number on.
    Lambda(usize, Rc<[Term]>, Rc<Term>),
    /// A `Global` that is a function, or the `Field` of an instance, and an argument for each parameter, those that no one
    /// wrote too.
    Call(Rc<Term>, Rc<[Term]>),
    /// Binds a value in its body, as the variable of this number. Or, where the value is a step, a run of a program: runs
    /// that, binds what it gave, of type `ty`, and goes on with the body, which is a run that gives a `result`.
    Let {
        form: Form,
        variable: usize,
        ty: Rc<Term>,
        value: Rc<Term>,
        body: Rc<Term>,
        result: Rc<Term>,
    },
    /// The type of a run of a program: what the program does until it gives a value of this type, if it ends.
    Run(Rc<Term>),
    /// The run that does nothing and gives this value.
    Done {
        ty: Rc<Term>,
        value: Rc<Term>,
    },
    /// Some run that gives a value of this type, of which nothing is said. It stands only as a witness.
    SomeRun(Rc<Term>),
    /// There is an arm for each case of the subject's type, in order. A case without one takes `rest`, which binds nothing.
    /// `if`, `and` and `or` are matches on a `bool`, whose cases are `false` and `true`: there an arm binds one variable, the
    /// fact that the subject is that case.
    Match {
        subject: Rc<Term>,
        of: Rc<Term>,
        arms: Vec<Option<Arm>>,
        rest: Option<Rc<Term>>,
        result: Rc<Term>,
    },
    /// The case of this number of a type, of the values of its fields in the order it declares them.
    Make(Rc<Term>, usize, Rc<[Term]>),
    /// The field of this number of a value of the struct.
    Field(Id, Rc<Term>, usize),
}

/// What a term is to its result: the result itself, or a run that gives it.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Form {
    Value,
    Run,
}

impl Form {
    pub fn of(is_run: bool) -> Form {
        match is_run {
            true => Form::Run,
            false => Form::Value,
        }
    }

    pub fn ty(self, result: Term) -> Term {
        match self {
            Form::Value => result,
            Form::Run => Term::Run(result.into()),
        }
    }
}

/// What is given for a case. It binds a variable for each field: this many, numbered from `first` on.
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Arm {
    pub first: usize,
    pub count: usize,
    pub body: Term,
}

/// A theorem, applied to the values that it is about and to proofs of the facts that it starts from.
#[derive(Clone)]
pub struct Proof {
    pub theorem: Rc<Theorem>,
    pub arguments: Rc<[Term]>,
}

/// Two proofs of one statement are equal to the kernel, so a term that has the one is a term that has the other.
impl PartialEq for Proof {
    fn eq(&self, _: &Self) -> bool {
        true
    }
}

impl Eq for Proof {}

impl Hash for Proof {
    fn hash<H: Hasher>(&self, _: &mut H) {}
}

/// That two values are one, for any values of these types of which these facts hold. It names nothing of the place
/// that it was found for.
pub struct Theorem {
    /// The types and the facts. What has them is numbered from 0 on.
    pub taken: Vec<Term>,
    pub lines: BTreeMap<usize, Line>,
}

/// A proof is written in numbered lines, and the last is what it shows.
#[derive(Clone)]
pub enum Line {
    /// What a theorem of the base is about: a value, a type, a function, or one of the facts that are taken.
    Of(Term),
    /// A theorem, applied to the lines of these numbers.
    By(Reason, Vec<usize>),
}

#[derive(Clone, Copy)]
pub enum Reason {
    /// The theorem of the base that has this name.
    Base(&'static str),
    /// That a function which calls itself gives what its body does, for the case of this number.
    Case(Id, usize),
    /// That a value of a type is another, since it comes to that where every lock is open. Both name no variable.
    Opening,
}

impl From<&'static str> for Reason {
    fn from(theorem: &'static str) -> Self {
        Reason::Base(theorem)
    }
}

impl Term {
    /// All that it is made of.
    pub fn parts(&self) -> Vec<&Term> {
        match self {
            Term::Fn(_, parts, one)
            | Term::Lambda(_, parts, one)
            | Term::Call(one, parts)
            | Term::Make(one, _, parts) => parts.iter().chain([&**one]).collect(),
            Term::Data(_, parts) => parts.iter().collect(),
            Term::Same(sides) => sides.iter().collect(),
            Term::Proof(proof) => proof.arguments.iter().collect(),
            Term::Run(one) | Term::SomeRun(one) | Term::Field(_, one, _) => vec![one],
            Term::Done { ty, value } => vec![ty, value],
            Term::Let {
                ty,
                value,
                body,
                result,
                ..
            } => vec![ty, value, body, result],
            Term::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => {
                let arms = arms.iter().flatten().map(|arm| &arm.body);
                let parts = [&**subject, of, result].into_iter();
                parts.chain(arms).chain(rest.as_deref()).collect()
            }
            _ => Vec::new(),
        }
    }

    /// The same, to be changed.
    pub fn parts_mut(&mut self) -> Vec<&mut Term> {
        match self {
            Term::Fn(_, parts, one)
            | Term::Lambda(_, parts, one)
            | Term::Call(one, parts)
            | Term::Make(one, _, parts) => {
                let parts = Rc::make_mut(parts).iter_mut();
                parts.chain([Rc::make_mut(one)]).collect()
            }
            Term::Data(_, parts) => Rc::make_mut(parts).iter_mut().collect(),
            Term::Same(sides) => Rc::make_mut(sides).iter_mut().collect(),
            Term::Proof(proof) => Rc::make_mut(&mut proof.arguments).iter_mut().collect(),
            Term::Run(one) | Term::SomeRun(one) | Term::Field(_, one, _) => vec![Rc::make_mut(one)],
            Term::Done { ty, value } => [ty, value].map(Rc::make_mut).into(),
            Term::Let {
                ty,
                value,
                body,
                result,
                ..
            } => [ty, value, body, result].map(Rc::make_mut).into(),
            Term::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => {
                let arms = arms.iter_mut().flatten().map(|arm| &mut arm.body);
                let parts = [subject, of, result].map(Rc::make_mut).into_iter();
                let rest = rest.as_mut().map(Rc::make_mut);
                parts.chain(arms).chain(rest).collect()
            }
            _ => Vec::new(),
        }
    }

    /// The same term but for the parts, or the whole, for which `other` has another.
    pub fn but(mut self, other: &mut dyn FnMut(&Term) -> Option<Term>) -> Term {
        if let Some(other) = other(&self) {
            return other;
        }
        for part in self.parts_mut() {
            *part = mem::replace(part, Term::Unit).but(other);
        }
        self
    }

    /// The same term, where the variables from `first` on are these values.
    pub fn with(self, first: usize, values: &[Term]) -> Term {
        self.but(&mut |it| match it {
            Term::Variable(number, _) => values.get(number.checked_sub(first)?).cloned(),
            _ => None,
        })
    }

    /// The first of this and of all that it is made of that is so.
    pub fn find(&self, is_so: &dyn Fn(&Term) -> bool) -> Option<&Term> {
        let itself = is_so(self).then_some(self);
        itself.or_else(|| self.parts().into_iter().find_map(|it| it.find(is_so)))
    }

    /// Whether this, or anything that it is made of, is so.
    pub fn any(&self, is_so: &dyn Fn(&Term) -> bool) -> bool {
        self.find(is_so).is_some()
    }

    /// How many terms it is made of.
    pub fn size(&self) -> usize {
        1 + self.parts().into_iter().map(Term::size).sum::<usize>()
    }

    pub fn names(&self, variable: usize) -> bool {
        self.any(&|it| matches!(it, Term::Variable(number, _) if *number == variable))
    }

    /// The statement that a test comes out so.
    pub fn came(test: Term, outcome: bool) -> Term {
        let ty = Term::Builtin(Builtin::Bool);
        Term::Same([ty, test, Term::Bool(outcome)].into())
    }

    /// The definition that this names, or is a call of.
    pub fn global(&self) -> Id {
        match self {
            Term::Global(id) => *id,
            Term::Call(function, _) => function.global(),
            _ => unreachable!("this names no definition"),
        }
    }

    /// The struct or the enum that this is, and its arguments.
    pub fn data(&self) -> (Id, &[Term]) {
        match self {
            Term::Data(id, arguments) => (*id, arguments),
            _ => unreachable!("only a struct and an enum have cases"),
        }
    }

    /// What an `if` tests, and its arms, the second first.
    pub fn choice(&self) -> Option<(&Term, [&Arm; 2])> {
        match self {
            Term::Match {
                subject, of, arms, ..
            } if **of == Term::Builtin(Builtin::Bool) => match &arms[..] {
                [Some(no), Some(yes)] => Some((subject, [no, yes])),
                _ => unreachable!("an `if` has two arms"),
            },
            _ => None,
        }
    }

    /// Whether it waits for nothing.
    pub fn is_made(&self) -> bool {
        matches!(
            self,
            Term::Number(..) | Term::Bool(_) | Term::Text(_) | Term::Unit | Term::Make(..)
        )
    }
}

impl Arm {
    /// What it gives for these values of what it binds.
    pub fn given(&self, values: &[Term]) -> Term {
        self.body.clone().with(self.first, values)
    }
}

/// What no program can define.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Builtin {
    I32,
    Bool,
    Text,
    Unit,
    /// The type of the handler that `main` is given, and that every act on the world asks for.
    Io,
}

/// The types that need no definition.
pub const BUILTIN_TYPES: [(&str, Builtin); 4] = [
    ("i32", Builtin::I32),
    ("bool", Builtin::Bool),
    ("Text", Builtin::Text),
    ("unit", Builtin::Unit),
];
