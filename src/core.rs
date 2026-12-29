//! What the elaborator produces: one kind of term for values and types, with nothing left to infer.

pub struct Program {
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
    Builtin(Builtin),
    Number(u128, Builtin),
}

/// What no program can define.
#[derive(Clone, Copy)]
pub enum Builtin {
    I32,
}
