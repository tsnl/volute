//! What is left to run: every type is known, every function is first-order, and every result has a name.

use crate::primitives::Primitive;

pub struct Program {
    pub functions: Vec<Function>,
    /// Functions of no parameters that are called once, when the program starts. Each comes after those it reaches.
    pub constants: Vec<FunctionId>,
    pub main: FunctionId,
}

/// An index into a program's functions.
#[derive(Clone, Copy)]
pub struct FunctionId(pub usize);

/// An index into a program's constants.
#[derive(Clone, Copy)]
pub struct ConstantId(pub usize);

pub struct Function {
    /// How many of the locals are parameters, which come first.
    pub parameters: usize,
    pub locals: Vec<Type>,
    pub result: Type,
    pub body: Block,
}

#[derive(Clone, Copy)]
pub enum Type {
    I32,
    Bool,
}

pub type Block = Vec<Statement>;

/// An index into a function's locals.
#[derive(Clone, Copy)]
pub struct Local(pub usize);

pub enum Statement {
    Let(Local, Value),
    /// Runs one block: the first if the local is `false`, the second if it is `true`.
    Switch(Local, Vec<Block>),
    Return(Local),
    /// Returns what a call gives, which needs nothing of this function any more.
    Tail(FunctionId, Vec<Local>),
}

pub enum Value {
    /// The bits of a number, which the type of its local says how to read.
    Number(u64),
    Copy(Local),
    Operate(&'static Primitive, Vec<Local>),
    Call(FunctionId, Vec<Local>),
    /// What a constant's function gave when the program started.
    Constant(ConstantId),
}
