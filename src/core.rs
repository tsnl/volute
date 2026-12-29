//! What the elaborator produces: one kind of term for values and types, with nothing left to infer.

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
    fn name(&self, id: Id) -> &str;

    fn what(&self, id: Id) -> &What;

    fn cases(&self, id: Id) -> &[Case] {
        match self.what(id) {
            What::Data { cases, .. } => cases,
            _ => unreachable!("only a struct and an enum have cases"),
        }
    }
}

impl Definitions for Program {
    fn name(&self, id: Id) -> &str {
        &self.definitions[id.0].name
    }

    fn what(&self, id: Id) -> &What {
        &self.definitions[id.0].what
    }
}

/// An index into a program's definitions. Two types of the same fields are different types: a type is its `Id`, and
/// what it is applied to.
#[derive(Clone, Copy, PartialEq)]
pub struct Id(pub usize);

pub struct Definition {
    pub name: String,
    pub place: Place,
    pub what: What,
}

pub enum What {
    /// A function, if its type is `Fn`, or else a constant. One that gives a `Run` is a program, and one that gives a
    /// `Type` is there for types to name.
    Value {
        ty: Term,
        value: Term,
        /// For a function that reaches itself, a value of the type that it gives.
        witness: Option<Term>,
    },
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

#[derive(Clone, PartialEq)]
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
    Operate(Operator, Vec<Term>),
    /// The type of a function: the type of each parameter, under those before it, and its result's, under all of them.
    /// One whose type is `Type` is known while compiling, and the function is copied for each.
    Fn(Vec<Term>, Box<Term>),
    /// Binds a variable of each type in its body, the first outermost.
    Lambda(Vec<Term>, Box<Term>),
    /// A function, or a type that has parameters, and an argument for each, those that no one wrote too.
    Call(Id, Vec<Term>),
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
    /// `false` and `true`: there an arm binds one variable, which is erased, the fact that the subject is that case.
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

/// What no program can define.
#[derive(Clone, Copy, PartialEq)]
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

/// An index into the rows of `primitives`.
#[derive(Clone, Copy, PartialEq)]
pub struct Operator(pub usize);
