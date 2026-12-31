//! What the elaborator produces: one kind of term for values and types, with nothing left to infer.

use std::collections::BTreeMap;
use std::hash::{Hash, Hasher};
use std::rc::Rc;

use crate::modules::PRELUDE;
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

    fn what(&self, id: Id) -> &What;

    fn cases(&self, id: Id) -> &[Case] {
        match self.what(id) {
            What::Data { cases, .. } => cases,
            _ => unreachable!("only a struct and an enum have cases"),
        }
    }

    /// Whether this is the prelude's `Arc`. Its declaration has no cases, but a box has values.
    fn is_box(&self, id: Id) -> bool;

    /// Whether nothing is known of what this gives but its type.
    fn is_opaque(&self, id: Id) -> bool {
        self.what(id).is_opaque()
    }

    /// The functions that an `impl` makes its instance of, under what it takes.
    fn instance_fields(&self, id: Id) -> &[Term] {
        if let What::Value { value, .. } = self.what(id)
            && let Term::Lambda(_, body) = value
            && let Term::Make(_, _, fields) = &**body
        {
            return fields;
        }
        unreachable!("evaluating it gave an instance")
    }

    /// Whether the type has a function for a field. A value of it is known while compiling.
    fn is_class(&self, id: Id) -> bool {
        let What::Data { cases, .. } = self.what(id) else {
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

    fn what(&self, id: Id) -> &What {
        &self.definitions[id.0].what
    }

    fn is_box(&self, id: Id) -> bool {
        let Definition { module, name, .. } = &self.definitions[id.0];
        [&**module, name] == [PRELUDE, "Arc"]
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
    pub what: What,
}

pub enum What {
    /// A function, if its type is `Fn`, or else a constant. One that gives a `Run` is a program, and one that gives a
    /// `Type` is there for types to name. An `impl` is a function of what it asks for, whose body makes the instance.
    Value {
        ty: Term,
        value: Term,
        /// For a function that reaches itself.
        recursion: Option<Recursion>,
    },
    /// A function that the compiler supplies, by its row in `primitives`.
    Primitive { ty: Term, row: usize },
    /// A function that the host supplies, named by a module and a name in it.
    Extern {
        ty: Term,
        witness: Term,
        module: String,
        name: String,
    },
    /// A struct has one case, of its own name, and an enum any number. The fields' types are under a variable for each
    /// parameter, whose types these are.
    Data {
        parameters: Vec<Term>,
        cases: Vec<Case>,
    },
}

/// What is known of a function that reaches itself.
pub enum Recursion {
    /// Every call of itself is on a part of the parameter at this place, so it ends.
    OnAPart(usize),
    /// Nothing says that it ends. This is a value of the type that it gives.
    Unknown(Term),
}

impl What {
    /// Whether the kernel is told its type alone, and not that it is its body. A lemma counts as such: the kernel is told
    /// both, but any two proofs of a fact are equal to it.
    pub fn is_opaque(&self) -> bool {
        match self {
            What::Value { ty, recursion, .. } => {
                ty.is_of_a_lemma() || matches!(recursion, Some(Recursion::Unknown(_)))
            }
            What::Extern { .. } => true,
            What::Primitive { .. } | What::Data { .. } => false,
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

#[derive(Clone, PartialEq, Eq, Hash)]
pub enum Term {
    /// A de Bruijn index: how many binders lie between the variable and its own.
    Local(usize),
    /// A type that is not known yet, under this many variables. None is left when the elaborator ends.
    Unknown {
        number: usize,
        depth: usize,
    },
    Global(Id),
    /// The type of types.
    Type,
    Builtin(Builtin),
    Number(i128, Builtin),
    Bool(bool),
    Text(String),
    /// The value of `unit`.
    Unit,
    /// The statement that two values of a type are one: the type, and the two. It is the type of its proofs, which are erased.
    Same(Box<[Term; 3]>),
    Proof(Proof<Term>),
    /// The type of a function: the type of each parameter, under those before it, and its result's, under all of them.
    /// A type or an instance is known while compiling, and the function is copied for each.
    Fn(Vec<Term>, Box<Term>),
    /// Binds a variable of each type in its body, the first outermost.
    Lambda(Vec<Term>, Box<Term>),
    /// A `Global` that is a function or a type with parameters, or the `Field` of an instance, and an argument for each
    /// parameter, those that no one wrote too.
    Call(Box<Term>, Vec<Term>),
    /// Binds its value in its body.
    Let {
        ty: Box<Term>,
        value: Box<Term>,
        body: Box<Term>,
    },
    /// The type of a run of a program: what the program does until it gives a value of this type, if it ends.
    Run(Box<Term>),
    /// The run that does nothing and gives this value.
    Done {
        ty: Box<Term>,
        value: Box<Term>,
    },
    /// Runs the step, and then the rest, which gives a `result`. Binds what the step gave, of type `ty`, in the rest.
    Then {
        ty: Box<Term>,
        result: Box<Term>,
        step: Box<Term>,
        rest: Box<Term>,
    },
    /// Some run that gives a value of this type, of which nothing is said. It stands only as a witness.
    SomeRun(Box<Term>),
    /// There is an arm for each case of the subject's type, in order, and it binds a variable for each field. A case
    /// without one takes `rest`, which binds nothing. `if`, `and` and `or` are matches on a `bool`, whose cases are
    /// `false` and `true`: there an arm binds one variable, the fact that the subject is that case.
    Match {
        subject: Box<Term>,
        of: Box<Term>,
        arms: Vec<Option<Term>>,
        rest: Option<Box<Term>>,
        result: Box<Term>,
    },
    /// The case of this number of a type, of the values of its fields in the order it declares them.
    Make(Box<Term>, usize, Vec<Term>),
    /// The field of this number of a value of the struct.
    Field(Id, Box<Term>, usize),
}

/// A theorem, applied to the values that it is about and to proofs of the facts that it starts from.
#[derive(Clone)]
pub struct Proof<T> {
    pub theorem: Rc<Theorem>,
    pub arguments: Vec<T>,
}

/// Two proofs of one statement are equal to the kernel, so a term that has the one is a term that has the other.
impl<T> PartialEq for Proof<T> {
    fn eq(&self, _: &Self) -> bool {
        true
    }
}

impl<T> Eq for Proof<T> {}

impl<T> Hash for Proof<T> {
    fn hash<H: Hasher>(&self, _: &mut H) {}
}

/// That two values are one, for any values of these types of which these facts hold. It names nothing of the place
/// that it was found for.
pub struct Theorem {
    /// The types and the facts, each under a variable for each of those before it.
    pub taken: Vec<Term>,
    /// These are under all of them.
    pub lines: BTreeMap<usize, Line<Term>>,
}

/// A proof is written in numbered lines, and the last is what it shows.
#[derive(Clone)]
pub enum Line<T> {
    /// What a theorem of the base is about: a value, a type, a function, or one of the facts that are taken.
    Of(T),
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

impl<T> Line<T> {
    pub fn map<U>(self, of: impl FnOnce(T) -> U) -> Line<U> {
        match self {
            Line::Of(it) => Line::Of(of(it)),
            Line::By(reason, about) => Line::By(reason, about),
        }
    }
}

impl Term {
    /// The statement that a test comes out so.
    pub fn came(test: Term, outcome: bool) -> Term {
        let ty = Term::Builtin(Builtin::Bool);
        Term::Same(Box::new([ty, test, Term::Bool(outcome)]))
    }

    /// Whether this type is a fact, or that of a function that gives one.
    pub fn is_of_a_lemma(&self) -> bool {
        match self {
            Term::Fn(_, result) => result.is_of_a_lemma(),
            ty => matches!(ty, Term::Same(_)),
        }
    }

    /// The definition that this names, or is a call of.
    pub fn global(&self) -> Id {
        match self {
            Term::Global(id) => *id,
            Term::Call(function, _) => function.global(),
            _ => unreachable!("this names no definition"),
        }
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
