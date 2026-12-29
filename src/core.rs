//! What the elaborator produces: one kind of term for values and types, with nothing left to infer.

pub struct Program {
    pub definitions: Vec<Definition>,
    /// Each comes after those it uses.
    pub groups: Vec<Group>,
    pub main: Id,
}

/// An index into a program's definitions.
#[derive(Clone, Copy, PartialEq)]
pub struct Id(pub usize);

/// Functions that all reach each other, or a definition alone.
pub struct Group {
    pub members: Vec<Id>,
    pub reaches_itself: bool,
}

/// A function, if its type is `Fn`, or else a constant.
pub struct Definition {
    pub name: String,
    pub ty: Term,
    pub value: Term,
}

pub enum Term {
    /// A de Bruijn index: how many binders lie between the variable and its own.
    Local(usize),
    Global(Id),
    Builtin(Builtin),
    Number(i128, Builtin),
    Bool(bool),
    Operate(Operator, Vec<Term>),
    /// The type of a function: its parameters' types and its result's.
    Fn(Vec<Term>, Box<Term>),
    /// Binds a variable of each type in its body, the first outermost.
    Lambda(Vec<Term>, Box<Term>),
    Call(Id, Vec<Term>),
    /// Binds its value in its body.
    Let {
        ty: Box<Term>,
        value: Box<Term>,
        body: Box<Term>,
    },
    /// `if`, `and` and `or` are matches on a `bool`. There is an arm for each case, `false` first, and each binds one
    /// variable, which is erased: the fact that the subject is that case.
    Match {
        subject: Box<Term>,
        arms: Vec<Term>,
        result: Box<Term>,
    },
}

/// What no program can define.
#[derive(Clone, Copy, PartialEq)]
pub enum Builtin {
    I32,
    Bool,
}

/// An index into the rows of `primitives`.
#[derive(Clone, Copy)]
pub struct Operator(pub usize);
