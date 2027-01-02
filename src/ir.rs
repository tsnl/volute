//! What is left to run: every type is known, every function is first-order, and every result has a name.

use crate::primitives::Primitive;

pub struct Program {
    pub types: Vec<Data>,
    pub hosts: Vec<Host>,
    pub functions: Vec<Function>,
    /// Functions of no parameters that are called once, when the program starts. Each comes after those it reaches.
    pub constants: Vec<FunctionId>,
    /// Every text that is written in the program.
    pub texts: Vec<String>,
    pub main: FunctionId,
}

/// A struct, which has one case, or an enum, at one choice of its type arguments: the types of each case's fields.
pub type Data = Vec<Vec<Type>>;

/// An index into a program's types.
#[derive(Clone, Copy, PartialEq)]
pub struct DataId(pub usize);

#[derive(Clone, Copy, PartialEq)]
pub enum Type {
    I32,
    Bool,
    Text,
    /// Nothing is there at run time.
    Unit,
    Data(DataId),
}

/// The host's function of this name in this module.
#[derive(PartialEq)]
pub struct Host {
    pub module: String,
    pub name: String,
    pub parameters: Vec<Type>,
    pub result: Type,
}

pub struct Function {
    /// Whether it asks the host for something, itself or through others.
    pub asks: bool,
    /// How many of the locals are parameters, which come first.
    pub parameters: usize,
    pub locals: Vec<Type>,
    pub result: Type,
    pub body: Block,
}

/// An index into a program's functions.
#[derive(Clone, Copy)]
pub struct FunctionId(pub usize);

pub type Block = Vec<Statement>;

/// An index into a function's locals.
#[derive(Clone, Copy, PartialEq)]
pub struct Local(pub usize);

pub enum Statement {
    Let(Local, Value),
    /// Runs one block. The list says which, for each number that the local may be: a tag, or 0 for `false` and 1 for
    /// `true`.
    Switch(Local, Vec<usize>, Vec<Block>),
    Return(Local),
    /// Returns what a call gives, which needs nothing of this function any more.
    Tail(FunctionId, Vec<Local>),
}

pub enum Value {
    /// The bits of a number, which the type of its local says how to read.
    Number(u64),
    /// An index into the program's texts.
    Text(usize),
    Unit,
    Copy(Local),
    Operate(&'static Primitive, Vec<Local>),
    Call(FunctionId, Vec<Local>),
    /// What the host's function of this number gives.
    Ask(usize, Vec<Local>),
    /// What the constant of this number came to when the program started.
    Constant(usize),
    /// The case of this number, of its fields. The type is the local's.
    Make(usize, Vec<Local>),
    /// Of the case of the first number, the field of the second.
    Field(Local, usize, usize),
    /// The number of the case that this is, of a type that does not have exactly one.
    Tag(Local),
}
