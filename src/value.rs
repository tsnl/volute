//! What a type evaluates to. Two types are one type when their values are equal, once what is unknown is solved.

use std::rc::Rc;

use crate::core::{Builtin, Id};

#[derive(Clone, PartialEq)]
pub enum Value {
    /// The type of types.
    Type,
    Builtin(Builtin),
    /// A struct or an enum, at an argument for each of its parameters.
    Data(Id, Vec<Value>),
    /// A parameter that is a type, by how many variables were in scope before it, and its name.
    Variable(usize, Rc<str>),
    /// A type to be found, by its number in `unify`.
    Unknown(usize),
}

impl Value {
    /// The struct or the enum that this is, and its arguments.
    pub fn data(&self) -> (Id, &[Value]) {
        match self {
            Value::Data(id, arguments) => (*id, arguments),
            _ => unreachable!("only a struct and an enum have cases"),
        }
    }
}
