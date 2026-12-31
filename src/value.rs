//! What is known while compiling evaluates to, and what a statement does. Two types are one type when their values are
//! equal, once what is unknown is solved. Two statements are one when they read back as one term.

use std::cell::RefCell;
use std::collections::HashSet;
use std::mem;
use std::rc::Rc;

use crate::core::{Builtin, Id, Proof};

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
    /// The type of the proofs that two values are one, where it is said which: their type, and the two.
    Same(Box<[Value; 3]>),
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
    Field(Id, Box<Value>, usize),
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
    Proof(Proof<Value>),
    /// A function of a value of this type, or of a proof of this fact, which only a proof is about.
    Lambda(Box<Value>, Box<Arm>),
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

    /// Whether it is an `if` with an arm that uses the fact that the test came out so.
    pub fn uses_its_test(&self) -> bool {
        let uses_it = |arm: &&Arm| arm.body.any(&|it| *it == Value::Bound(arm.first));
        self.choice()
            .is_some_and(|(_, arms)| arms.iter().any(uses_it))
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
            Value::Data(_, parts) | Value::Instance(_, parts) => (None, None, parts),
            Value::Proof(proof) => (None, None, &proof.arguments),
            Value::Make(one, _, parts) => (Some(one), None, parts),
            Value::Call(one, parts) => (Some(one), None, parts),
            Value::Field(_, one, _) => (Some(one), None, &[]),
            Value::Same(sides) => (None, None, &**sides),
            Value::Match { subject, rest, .. } => (Some(subject), rest.as_deref(), &[]),
            _ => (None, None, &[]),
        };
        let arms = self.arms().map(|arm| &arm.body);
        parts.iter().chain(one).chain(other).chain(arms)
    }

    fn arms(&self) -> impl Iterator<Item = &Arm> {
        let arms = match self {
            Value::Match { arms, .. } => &arms[..],
            _ => &[],
        };
        arms.iter().flatten()
    }

    /// All that it is made of, the types too, and the subject of a match first.
    pub fn parts_mut(&mut self) -> Vec<&mut Value> {
        match self {
            Value::Fn(parts, one) | Value::Call(one, parts) => {
                parts.iter_mut().chain([&mut **one]).collect()
            }
            Value::Data(_, parts) | Value::Instance(_, parts) => parts.iter_mut().collect(),
            Value::Proof(proof) => proof.arguments.iter_mut().collect(),
            Value::Make(of, _, parts) => {
                let parts = Rc::make_mut(parts).iter_mut();
                parts.chain([Rc::make_mut(of)]).collect()
            }
            Value::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => {
                let arms = arms.iter_mut().flatten().map(|arm| &mut arm.body);
                let parts = [subject, of, result].map(|it| &mut **it).into_iter();
                parts.chain(arms).chain(rest.as_deref_mut()).collect()
            }
            Value::Lambda(ty, arm) => vec![ty, &mut arm.body],
            Value::Field(_, one, _) => vec![one],
            Value::Same(sides) => sides.iter_mut().collect(),
            _ => Vec::new(),
        }
    }

    /// The same value but for the parts, or the whole, for which `other` has another.
    pub fn but(mut self, other: &mut dyn FnMut(&Value) -> Option<Value>) -> Value {
        if let Some(other) = other(&self) {
            return other;
        }
        for part in self.parts_mut() {
            *part = mem::replace(part, Value::Unit).but(other);
        }
        self
    }

    /// Whether it is about a variable, or a type that is not known yet.
    pub fn names_a_variable(&self) -> bool {
        self.any(&|it| matches!(it, Value::Variable(..) | Value::Unknown(_)))
    }

    /// Whether it waits for nothing.
    pub fn is_made(&self) -> bool {
        matches!(
            self,
            Value::Number(..) | Value::Bool(_) | Value::Text(_) | Value::Unit | Value::Make(..)
        )
    }

    /// Whether nothing in it is bound by an arm around it. What an arm in it binds has numbers that nothing else has.
    pub fn is_closed(&self) -> bool {
        let inside = RefCell::new(HashSet::new());
        !self.any(&|it| {
            let own = it.arms().flat_map(|arm| arm.first..arm.first + arm.count);
            inside.borrow_mut().extend(own);
            matches!(it, Value::Bound(number) if !inside.borrow().contains(number))
        })
    }
}

impl Arm {
    /// What is under it, where the one variable that it binds is this.
    pub fn given(&self, value: &Value) -> Value {
        let is_it = |it: &Value| *it == Value::Bound(self.first);
        self.body
            .clone()
            .but(&mut |it| is_it(it).then(|| value.clone()))
    }

    /// Whether the variable of this number is one that the arm binds.
    pub fn binds(&self, number: usize) -> bool {
        (self.first..self.first + self.count).contains(&number)
    }
}
