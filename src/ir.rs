//! What is left to run: every type is known, every function is first-order, and every result has a name.

pub struct Program {
    pub functions: Vec<Function>,
    pub main: FunctionId,
}

/// An index into a program's functions.
#[derive(Clone, Copy)]
pub struct FunctionId(pub usize);

pub struct Function {
    pub locals: Vec<Type>,
    pub result: Type,
    pub body: Block,
}

#[derive(Clone, Copy)]
pub enum Type {
    I32,
}

pub type Block = Vec<Statement>;

/// An index into a function's locals.
#[derive(Clone, Copy)]
pub struct Local(pub usize);

pub enum Statement {
    Let(Local, Value),
    Return(Local),
}

pub enum Value {
    /// The bits of a number, which the type of its local says how to read.
    Number(u64),
}
