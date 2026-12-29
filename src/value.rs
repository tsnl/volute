//! What is known while compiling evaluates to. Two types are one type when their values are equal, once what is unknown
//! is solved.

use std::rc::Rc;

use crate::core::{Builtin, Id};

#[derive(Clone, PartialEq)]
pub enum Value {
    /// The type of types.
    Type,
    Builtin(Builtin),
    /// The type of a function: what it takes, and what it gives.
    Fn(Vec<Value>, Box<Value>),
    /// A struct or an enum, at an argument for each of its parameters.
    Data(Id, Vec<Value>),
    /// The struct of functions that an `impl` makes, at an argument for each of its parameters.
    Instance(Id, Vec<Value>),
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

    /// Whether this, or anything that it is made of, is so.
    pub fn any(&self, is_so: &dyn Fn(&Value) -> bool) -> bool {
        is_so(self) || self.parts().any(|part| part.any(is_so))
    }

    /// How many values it is made of.
    pub fn size(&self) -> usize {
        1 + self.parts().map(Value::size).sum::<usize>()
    }

    fn parts(&self) -> impl Iterator<Item = &Value> {
        let (parts, result) = match self {
            Value::Fn(taken, result) => (&taken[..], Some(&**result)),
            Value::Data(_, arguments) | Value::Instance(_, arguments) => (&arguments[..], None),
            _ => (&[][..], None),
        };
        parts.iter().chain(result)
    }
}
