//! What the elaborator produces: one kind of term for values and types, with nothing left to infer.

pub struct Program {
    /// Each comes after those it uses.
    pub definitions: Vec<Definition>,
    pub main: Id,
}

/// An index into a program's definitions.
#[derive(Clone, Copy)]
pub struct Id(pub usize);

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
