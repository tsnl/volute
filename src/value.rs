//! What is known while compiling evaluates to, and what a statement does. Two types are one type when their values are
//! equal, once what is unknown is solved. Two statements are one when they read back as one term.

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
    /// A variable in scope of which nothing more is known, by how many were in scope before it, and its name.
    Variable(usize, Rc<str>),
    /// A type to be found, by its number in `unify`.
    Unknown(usize),
    /// The type of a proof, or a proof that is not kept.
    Fact,
    /// The type of the proofs that a test is `true`, where it is said which test.
    Holds(Box<Value>),
    //
    // What only a statement has in it
    //
    Number(i128, Builtin),
    Bool(bool),
    Text(Rc<str>),
    Unit,
    /// Shared, so that a long list is not copied each time that it is named.
    Make(Rc<Value>, usize, Rc<[Value]>),
    /// The field of what is not known to be made of its fields, or of an instance that is not known.
    Field(Box<Value>, Box<Value>, usize),
    /// A function that is not looked into, or an operator that waits for an operand.
    Call(Box<Value>, Vec<Value>),
    Function(Id),
    /// A match on what is not known, with every arm worked out all the same.
    Match {
        subject: Box<Value>,
        of: Box<Value>,
        arms: Vec<Option<Arm>>,
        rest: Option<Box<Value>>,
        result: Box<Value>,
    },
    /// What an arm binds, by its number.
    Bound(usize),
    Proof(&'static str, Vec<Value>),
    /// A function of the fact that a test came out so, which only a proof is about.
    Given(Box<Value>, bool, Box<Arm>),
}

/// The value under what an arm binds: this many, numbered from `first` on. No other arm around it has these numbers.
#[derive(Clone, PartialEq)]
pub struct Arm {
    pub first: usize,
    pub count: usize,
    pub body: Value,
}

impl Value {
    /// The struct or the enum that this is, and its arguments.
    pub fn data(&self) -> (Id, &[Value]) {
        match self {
            Value::Data(id, arguments) => (*id, arguments),
            _ => unreachable!("only a struct and an enum have cases"),
        }
    }

    /// What an `if` tests, and its arms, the second first.
    pub fn choice(&self) -> Option<(&Value, [&Arm; 2])> {
        match self {
            Value::Match {
                subject, of, arms, ..
            } if **of == Value::Builtin(Builtin::Bool) => match &arms[..] {
                [Some(no), Some(yes)] => Some((subject, [no, yes])),
                _ => unreachable!("an `if` has two arms"),
            },
            _ => None,
        }
    }

    /// The left side and the right of `a and b`, which are both `true` if it is, or of `a or b`, which are both `false`
    /// if it is.
    pub fn sides(&self, outcome: bool) -> Option<(&Value, &Arm)> {
        let (left, arms) = self.choice()?;
        let settles = arms[!outcome as usize].body == Value::Bool(!outcome);
        settles.then_some((left, arms[outcome as usize]))
    }

    /// Whether this, or anything that it is made of, is so.
    pub fn any(&self, is_so: &dyn Fn(&Value) -> bool) -> bool {
        self.find(is_so).is_some()
    }

    /// The first of this and of all that it is made of that is so.
    pub fn find(&self, is_so: &dyn Fn(&Value) -> bool) -> Option<&Value> {
        let itself = is_so(self).then_some(self);
        itself.or_else(|| self.parts().find_map(|part| part.find(is_so)))
    }

    /// How many values it is made of.
    pub fn size(&self) -> usize {
        1 + self.parts().map(Value::size).sum::<usize>()
    }

    pub fn parts(&self) -> impl Iterator<Item = &Value> {
        let (one, other, parts): (Option<&Value>, Option<&Value>, &[Value]) = match self {
            Value::Fn(taken, result) => (Some(result), None, taken),
            Value::Data(_, parts) | Value::Instance(_, parts) | Value::Proof(_, parts) => {
                (None, None, parts)
            }
            Value::Make(one, _, parts) => (Some(one), None, parts),
            Value::Call(one, parts) => (Some(one), None, parts),
            Value::Field(_, one, _) | Value::Holds(one) => (Some(one), None, &[]),
            Value::Match { subject, rest, .. } => (Some(subject), rest.as_deref(), &[]),
            Value::Given(test, _, arm) => (Some(test), Some(&arm.body), &[]),
            _ => (None, None, &[]),
        };
        let arms = match self {
            Value::Match { arms, .. } => &arms[..],
            _ => &[],
        };
        let arms = arms.iter().flatten().map(|arm| &arm.body);
        parts.iter().chain(one).chain(other).chain(arms)
    }
}
