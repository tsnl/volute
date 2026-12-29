//! What is left to run: every type is known, every function is first-order, and every result has a name.

use std::ops::Range;

use crate::primitives::Primitive;
use crate::report::Place;

pub struct Program {
    pub types: Vec<Data>,
    /// What each kind of box holds.
    pub arcs: Vec<Type>,
    pub functions: Vec<Function>,
    /// Functions of no parameters that are called once, when the program starts. Each comes after those it reaches.
    pub constants: Vec<FunctionId>,
    /// The bytes of every text that is written in the program.
    pub data: Vec<u8>,
    pub main: FunctionId,
}

/// An index into a program's types.
#[derive(Clone, Copy, PartialEq)]
pub struct DataId(pub usize);

/// A struct, which has one case, or an enum, at one choice of its type arguments.
pub struct Data {
    /// As messages write it, and where it is defined.
    pub name: String,
    pub place: Place,
    /// The types of each case's fields.
    pub cases: Vec<Vec<Type>>,
}

/// An index into a program's kinds of boxes.
#[derive(Clone, Copy, PartialEq)]
pub struct ArcId(pub usize);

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
    pub body: Body,
}

pub enum Body {
    Block(Block),
    /// The host's function of this name in this module. Its parameters are all the locals.
    Host {
        module: String,
        name: String,
    },
}

#[derive(Clone, Copy, PartialEq)]
pub enum Type {
    I32,
    Bool,
    Text,
    /// Nothing is there at run time.
    Unit,
    Data(DataId),
    /// A box, which counts who holds it.
    Arc(ArcId),
}

pub type Block = Vec<Statement>;

/// An index into a function's locals.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Local(pub usize);

pub enum Statement {
    Let(Local, Value),
    /// Runs one block. The list says which, for each number that the local may be: a tag, or 0 for `false` and 1 for
    /// `true`.
    Switch(Local, Vec<usize>, Vec<Block>),
    Return(Local),
    /// Returns what a call gives, which needs nothing of this function any more.
    Tail(FunctionId, Vec<Local>),
    /// One more holds each box that is in the value. `perceus` adds this and the next.
    Retain(Local),
    /// One fewer does, and a box that no one holds is freed.
    Release(Local),
}

pub enum Value {
    /// The bits of a number, which the type of its local says how to read.
    Number(u64),
    /// Which bytes of the program's data.
    Text(Range<usize>),
    Unit,
    Copy(Local),
    Operate(&'static Primitive, Vec<Local>),
    Call(FunctionId, Vec<Local>),
    /// What a constant's function gave when the program started.
    Constant(ConstantId),
    /// The case of this number, of its fields. The type is the local's.
    Make(usize, Vec<Local>),
    /// Of the case of the first number, the field of the second.
    Field(Local, usize, usize),
    /// The number of the case that this is, of a type that does not have exactly one.
    Tag(Local),
}
