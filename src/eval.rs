use std::cell::Cell;
use std::collections::BTreeMap;
use std::rc::Rc;

use crate::core::{
    BUILTIN_TYPES, Builtin, Definitions, Id, Line, Proof, Recursion, Term, Theorem, What,
};
use crate::primitives::{Code, Operator, PRIMITIVES, Primitive};
use crate::value::{Arm, Value};

//
// Public API
//

/// What a type or an instance is, once each function in it is applied. `variable` gives the value of the variable at an
/// index. This ends, since no function that gives a type reaches itself, and neither the fields of a type nor what an
/// instance holds is looked into.
pub fn evaluate(
    definitions: &impl Definitions,
    ty: &Term,
    variable: &dyn Fn(usize) -> Value,
) -> Value {
    let evaluation = Evaluation {
        definitions,
        extent: Extent::Open,
        steps: None,
    };
    evaluation.value(ty, variable)
}

/// What is made of a statement in at most `STEPS`. They are counted on from those that were `taken` already, so that what is
/// bound in an arm has a number of its own.
pub fn work_out<'d, D: Definitions>(
    definitions: &'d D,
    extent: Extent,
    taken: &'d Cell<usize>,
    work: impl FnOnce(&Evaluation<'d, D>) -> Value,
) -> Option<Value> {
    let evaluation = Evaluation {
        definitions,
        extent,
        steps: Some((taken, taken.get() + STEPS)),
    };
    let value = work(&evaluation);
    evaluation.pay_for(&value);
    (!evaluation.is_spent()).then_some(value)
}

/// How far a statement is worked out, each further than the one before.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Extent {
    /// Not at all. A name stands for itself.
    AsWritten,
    /// No function but an `impl`'s is looked into, and no `match` taken apart, however little is left to do.
    SameWords,
    /// All but what stands behind a lock: a function that calls itself.
    Locked,
    /// All, as the kernel does where every lock is open.
    Open,
}

/// The variables whose values these are, the outermost first.
pub fn bound(values: &[Value]) -> impl Fn(usize) -> Value {
    |index| values[values.len() - 1 - index].clone()
}

/// The term that evaluates to this value under `depth` variables, and names only variables, structs, enums and what
/// evaluation does not look into.
pub fn read_back(value: &Value, depth: usize) -> Term {
    read_back_where(value, depth, &|_| {
        unreachable!("the arm that binds it is around it")
    })
}

/// The same, where `place` says how many variables are outside of what an arm binds.
fn read_back_where(value: &Value, depth: usize, place: &dyn Fn(usize) -> usize) -> Term {
    let read = |value: &Value| read_back_where(value, depth, place);
    let boxed = |value: &Value| Box::new(read(value));
    let each = |values: &[Value]| values.iter().map(read).collect::<Vec<_>>();
    let under = |arm: &Arm| {
        let own = |number: usize| match arm.binds(number) {
            true => depth + number - arm.first,
            false => place(number),
        };
        read_back_where(&arm.body, depth + arm.count, &own)
    };
    match value {
        Value::Type => Term::Type,
        Value::Builtin(builtin) => Term::Builtin(*builtin),
        Value::Fn(taken, result) => {
            let result = read_back(result, depth + taken.len());
            Term::Fn(read_back_each(taken, depth), Box::new(result))
        }
        Value::Data(id, arguments) if arguments.is_empty() => Term::Global(*id),
        Value::Data(id, arguments) | Value::Instance(id, arguments) => {
            Term::Call(Box::new(Term::Global(*id)), each(arguments))
        }
        Value::Variable(before, _) => Term::Local(depth - 1 - before),
        Value::Bound(number) => Term::Local(depth - 1 - place(*number)),
        Value::Unknown(number) => Term::Unknown {
            number: *number,
            depth,
        },
        Value::Fact => unreachable!("a proof is kept where it is read back"),
        Value::Number(number, ty) => Term::Number(*number, *ty),
        Value::Bool(value) => Term::Bool(*value),
        Value::Text(text) => Term::Text(text.to_string()),
        Value::Unit => Term::Unit,
        Value::Make(of, case, fields) => Term::Make(boxed(of), *case, each(fields)),
        Value::Field(id, subject, number) => Term::Field(*id, boxed(subject), *number),
        Value::Call(function, arguments) => Term::Call(boxed(function), each(arguments)),
        Value::Function(id) => Term::Global(*id),
        Value::Match {
            subject,
            of,
            arms,
            rest,
            result,
        } => Term::Match {
            subject: boxed(subject),
            of: boxed(of),
            arms: arms.iter().map(|arm| arm.as_ref().map(under)).collect(),
            rest: rest.as_ref().map(|rest| boxed(rest)),
            result: boxed(result),
        },
        Value::Proof(Proof { theorem, arguments }) => Term::Proof(Proof {
            theorem: theorem.clone(),
            arguments: each(arguments),
        }),
        Value::Came(test, outcome) => Term::Fact(boxed(test), *outcome),
        Value::Lambda(ty, arm) => Term::Lambda(vec![read(ty)], Box::new(under(arm))),
    }
}

/// The types of variables that are bound one after another, each under those before it.
pub fn read_back_each(types: &[Value], depth: usize) -> Vec<Term> {
    let types = types.iter().enumerate();
    types
        .map(|(before, ty)| read_back(ty, depth + before))
        .collect()
}

/// The types of the fields of a case, in a struct or an enum at its arguments.
pub fn fields(definitions: &impl Definitions, of: &Value, case: usize) -> Vec<Value> {
    let (id, arguments) = of.data();
    let fields = definitions.cases(id)[case].fields.iter();
    fields
        .map(|field| evaluate(definitions, &field.ty, &bound(arguments)))
        .collect()
}

/// How many variables an arm binds.
pub fn bound_in_arm(definitions: &impl Definitions, of: &Term, case: usize) -> usize {
    match of {
        Term::Builtin(_) => 1,
        of => definitions.cases(of.global())[case].fields.len(),
    }
}

/// What is in a box, for a type as for a value. To the kernel a box is what it holds, and nothing is done to make or read one.
pub fn unboxed<'t>(definitions: &impl Definitions, term: &'t Term) -> &'t Term {
    match term {
        Term::Call(function, given) => match **function {
            Term::Global(id) if definitions.is_box(id) || is_of_boxes(definitions.what(id)) => {
                unboxed(definitions, given.last().unwrap())
            }
            _ => term,
        },
        _ => term,
    }
}

/// Whether this makes a box or reads one.
fn is_of_boxes(what: &What) -> bool {
    let is_code = |row: usize| matches!(PRIMITIVES[row].code, Code::Box | Code::Unbox);
    matches!(what, What::Primitive { row, .. } if is_code(*row))
}

//
// Evaluation: what the kernel would make of a term too, and never more. An operator waits until all its operands are
// known, as it does in the base, and a function that is opaque there is not looked into
//

/// How much is worked out for one statement. The kernel does it all again, and must not run out of stack.
pub const STEPS: usize = 10_000;

/// The theorem that a value is itself. The kernel takes it for the proof that another is the same which it computes to that.
pub const BY_EVALUATION: &str = "by_evaluation";

/// That a test which is known came out as it did.
fn by_evaluation(test: bool) -> Value {
    let [ty, test] = [Term::Builtin(Builtin::Bool), Term::Bool(test)];
    let theorem = Theorem {
        taken: Vec::new(),
        lines: BTreeMap::from([
            (0, Line::Of(ty)),
            (1, Line::Of(test)),
            (2, Line::By(BY_EVALUATION.into(), vec![0, 1])),
        ]),
    };
    Value::Proof(Proof {
        theorem: Rc::new(theorem),
        arguments: Vec::new(),
    })
}

pub struct Evaluation<'d, D> {
    definitions: &'d D,
    extent: Extent,
    /// How many were taken so far, and at how many this ends, for a statement. Where they are not counted, values that run are
    /// not worked out.
    steps: Option<(&'d Cell<usize>, usize)>,
}

impl<D: Definitions> Evaluation<'_, D> {
    /// Each term is a step, and so is each part of what a variable stands for. A made value is shared, and one step to
    /// name.
    pub fn value(&self, term: &Term, variable: &dyn Fn(usize) -> Value) -> Value {
        let _ = self.pay(1);
        if self.is_spent() {
            return Value::Unit;
        }
        let is_worked_out = self.extent >= Extent::Locked;
        let boxed = |term: &Term| Box::new(self.value(term, variable));
        let each = |terms: &[Term]| -> Vec<Value> {
            terms.iter().map(|it| self.value(it, variable)).collect()
        };
        let under = |inner: &[Value], term: &Term| {
            let variable = |index: usize| match index < inner.len() {
                true => bound(inner)(index),
                false => variable(index - inner.len()),
            };
            self.value(term, &variable)
        };
        let arm = |count, body: &Term| {
            let first = self.pay(count);
            let own: Vec<Value> = (first..first + count).map(Value::Bound).collect();
            let body = under(&own, body);
            Arm { first, count, body }
        };
        match term {
            Term::Type => Value::Type,
            Term::Builtin(builtin) => Value::Builtin(*builtin),
            Term::Local(index) => {
                let value = variable(*index);
                if !matches!(value, Value::Make(..)) {
                    self.pay_for(&value);
                }
                value
            }
            Term::Unknown { number, .. } => Value::Unknown(*number),
            Term::Global(id) => self.apply(*id, vec![]),
            Term::Fn(taken, result) => {
                let under = |before: usize, ty| self.value(ty, &|index| variable(index - before));
                let types = taken.iter().enumerate();
                let types = types.map(|(before, ty)| under(before, ty)).collect();
                Value::Fn(types, Box::new(under(taken.len(), result)))
            }
            Term::Call(function, given) => match &**function {
                Term::Lambda(_, body) => under(&each(given), body),
                Term::Field(class, instance, number) => match *boxed(instance) {
                    Value::Instance(id, known) => {
                        self.apply_field(id, [known, each(given)].concat(), *number)
                    }
                    instance => {
                        let function = Value::Field(*class, Box::new(instance), *number);
                        Value::Call(Box::new(function), each(given))
                    }
                },
                function => self.apply(function.global(), each(given)),
            },
            Term::Fact(..) | Term::Proof(_) if self.steps.is_none() => Value::Fact,
            Term::Fact(test, outcome) => Value::Came(boxed(test), *outcome),
            Term::Proof(Proof { theorem, arguments }) => Value::Proof(Proof {
                theorem: theorem.clone(),
                arguments: each(arguments),
            }),
            Term::Number(number, ty) => Value::Number(*number, *ty),
            Term::Bool(value) => Value::Bool(*value),
            Term::Text(text) => Value::Text(text.as_str().into()),
            Term::Unit => Value::Unit,
            Term::Let { value, body, .. } => under(&[self.value(value, variable)], body),
            Term::Make(of, case, fields) => {
                Value::Make(self.value(of, variable).into(), *case, each(fields).into())
            }
            Term::Field(id, subject, number) => match *boxed(subject) {
                Value::Make(_, _, fields) if self.extent > Extent::AsWritten => {
                    fields[*number].clone()
                }
                subject => Value::Field(*id, Box::new(subject), *number),
            },
            Term::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => {
                let subject = self.value(subject, variable);
                let (case, bound): (usize, Rc<[Value]>) = match &subject {
                    Value::Bool(value) if is_worked_out => {
                        (*value as usize, [by_evaluation(*value)].into())
                    }
                    Value::Make(_, case, fields) if is_worked_out => (*case, fields.clone()),
                    _ => {
                        let arms = arms.iter().enumerate();
                        let arms = arms.map(|(case, body)| {
                            let count = bound_in_arm(self.definitions, of, case);
                            body.as_ref().map(|body| arm(count, body))
                        });
                        return Value::Match {
                            subject: Box::new(subject),
                            of: boxed(of),
                            arms: arms.collect(),
                            rest: rest.as_ref().map(|rest| boxed(rest)),
                            result: boxed(result),
                        };
                    }
                };
                match &arms[case] {
                    Some(arm) => under(&bound, arm),
                    None => self.value(rest.as_ref().unwrap(), variable),
                }
            }
            Term::Lambda(..) => unreachable!("a function is only called, or held by an `impl`"),
            Term::Run(_) | Term::Done { .. } | Term::Then { .. } | Term::SomeRun(_) => {
                unreachable!("no type and no statement has a step in it")
            }
        }
    }

    /// Then nothing that it gave is to be used.
    fn is_spent(&self) -> bool {
        self.steps.is_some_and(|(taken, end)| taken.get() >= end)
    }

    /// So that nothing that is worked out is larger than the number of steps, however much of it is shared.
    fn pay_for(&self, value: &Value) {
        let _ = self.pay(1);
        if !self.is_spent() {
            value.parts().for_each(|part| self.pay_for(part));
        }
    }

    /// The number of the first of these steps.
    fn pay(&self, steps: usize) -> usize {
        self.steps
            .map_or(0, |(taken, _)| taken.replace(taken.get() + steps))
    }

    /// What a call comes to where what it is given stays as it is.
    pub fn called(&self, value: &Value) -> Value {
        match value {
            Value::Call(function, given) if let Value::Function(id) = **function => {
                self.apply(id, given.clone())
            }
            value => value.clone(),
        }
    }

    fn apply(&self, id: Id, mut given: Vec<Value>) -> Value {
        let call = |given| Value::Call(Box::new(Value::Function(id)), given);
        if self.steps.is_some() && self.definitions.is_opaque(id) {
            return call(given);
        }
        match self.definitions.what(id) {
            What::Data { .. } => Value::Data(id, given),
            _ if self.extent == Extent::AsWritten => call(given),
            // A recursor waits for the case, and behind a lock for the key.
            What::Value {
                recursion: Some(Recursion::OnAPart(place)),
                ..
            } if self.extent != Extent::Open || !matches!(given[*place], Value::Make(..)) => {
                call(given)
            }
            What::Value { value, .. } => match value {
                Term::Lambda(_, body) => match &**body {
                    Term::Make(of, ..) if self.definitions.is_class(of.global()) => {
                        Value::Instance(id, given)
                    }
                    _ if self.extent < Extent::Locked => call(given),
                    body => self.value(body, &bound(&given)),
                },
                constant => self.value(constant, &bound(&[])),
            },
            // To the kernel a box is what it holds.
            what if is_of_boxes(what) => given.pop().unwrap(),
            What::Primitive { ty, row } => {
                let operands: Option<Vec<i32>> = given.iter().map(literal).collect();
                match (&PRIMITIVES[*row].operator, operands) {
                    (Some(operator), Some(operands)) => operate(operator, ty, operands),
                    _ => call(given),
                }
            }
            What::Extern { .. } => unreachable!("one is opaque, and gives no type"),
        }
    }

    /// The function of this number that an `impl` holds, of what the `impl` takes and what the function does.
    fn apply_field(&self, id: Id, given: Vec<Value>, number: usize) -> Value {
        match &self.definitions.instance_fields(id)[number] {
            Term::Lambda(_, body) => self.value(body, &bound(&given)),
            _ => unreachable!("an instance holds only functions"),
        }
    }
}

fn literal(value: &Value) -> Option<i32> {
    match value {
        Value::Number(number, _) => Some(*number as i32),
        Value::Bool(value) => Some(*value as i32),
        _ => None,
    }
}

fn operate(operator: &Operator, ty: &Term, operands: Vec<i32>) -> Value {
    let second = operands.get(1).copied().unwrap_or(0);
    let given = (operator.gives)(operands[0], second);
    match ty {
        Term::Fn(_, result) if **result == Term::Builtin(Builtin::Bool) => Value::Bool(given != 0),
        _ => Value::Number(given.into(), Builtin::I32),
    }
}

//
// A value as a program writes it
//

/// With `_` for what is unknown or has no name, and a call without what no one writes in one.
pub fn written(definitions: &impl Definitions, value: &Value) -> String {
    let written = |value: &Value| written(definitions, value);
    let operand = |value: &Value| match value {
        Value::Call(function, _) if operator(definitions, function).is_some() => {
            format!("({})", written(value))
        }
        Value::Match { .. } => format!("({})", written(value)),
        value => written(value),
    };
    let first = |value: &Value| match value {
        Value::Match { .. } => operand(value),
        value => written(value),
    };
    let last = |value: &Value, outcome| match value.sides(outcome) {
        Some(_) => written(value),
        None => first(value),
    };
    match value {
        Value::Type => "Type".to_string(),
        Value::Builtin(builtin) => {
            let mut types = BUILTIN_TYPES.iter();
            let found = types.find(|(_, other)| other == builtin);
            found.expect("no value is a handler").0.to_string()
        }
        Value::Fn(taken, result) => {
            format!("Fn ({}) {}", listed(definitions, taken), written(result))
        }
        Value::Function(id) => definitions.name(*id),
        Value::Data(id, arguments) | Value::Instance(id, arguments) => {
            match (definitions.name(*id), arguments.is_empty()) {
                (name, true) => name,
                (name, false) => format!("{name}({})", listed(definitions, arguments)),
            }
        }
        Value::Variable(_, name) => name.to_string(),
        Value::Number(number, _) => number.to_string(),
        Value::Bool(value) => value.to_string(),
        Value::Text(text) => format!("{text:?}"),
        Value::Make(of, case, parts) => {
            let id = of.data().0;
            let (all, made) = (definitions.cases(id), &definitions.cases(id)[*case]);
            let fields = made.fields.iter().zip(parts.iter());
            let fields = fields.map(|(it, part)| format!("{} := {}", it.name, written(part)));
            let fields: Vec<String> = fields.collect();
            let of = definitions.name(id);
            let is_struct = all.len() == 1 && of.rsplit('.').next() == Some(&made.name);
            let name = match is_struct {
                true => of,
                false => format!("{of}.{}", made.name),
            };
            match fields.is_empty() {
                true => name,
                false => format!("{name} {{{}}}", fields.join(", ")),
            }
        }
        Value::Field(id, subject, number) => {
            let field = &definitions.cases(*id)[0].fields[*number].name;
            format!("{}.{field}", operand(subject))
        }
        Value::Call(function, given) => match (operator(definitions, function), &given[..]) {
            (Some(symbol), [one]) => format!("{symbol}{}", operand(one)),
            (Some(symbol), [one, other]) => {
                format!("{} {symbol} {}", operand(one), operand(other))
            }
            _ => {
                let is_written = |it: &&Value| {
                    !matches!(
                        it,
                        Value::Type
                            | Value::Builtin(_)
                            | Value::Data(..)
                            | Value::Instance(..)
                            | Value::Fact
                            | Value::Proof(..)
                    )
                };
                let given: Vec<Value> = given.iter().filter(is_written).cloned().collect();
                format!("{}({})", written(function), listed(definitions, &given))
            }
        },
        Value::Match { subject, .. } => match (value.sides(true), value.sides(false)) {
            (Some((left, right)), _) => {
                format!("{} and {}", first(left), last(&right.body, true))
            }
            (_, Some((left, right))) => {
                format!("{} or {}", first(left), last(&right.body, false))
            }
            _ => match value.choice() {
                Some((test, arms)) => {
                    let [no, yes] = arms.map(|arm| written(&arm.body));
                    format!("if ({}) {yes} else {no}", written(test))
                }
                None => format!("match ({}) {{...}}", written(subject)),
            },
        },
        Value::Unit => "()".to_string(),
        Value::Came(..) => "a fact".to_string(),
        _ => "_".to_string(),
    }
}

fn listed(definitions: &impl Definitions, values: &[Value]) -> String {
    let values = values.iter().map(|it| written(definitions, it));
    values.collect::<Vec<_>>().join(", ")
}

fn operator(definitions: &impl Definitions, function: &Value) -> Option<&'static str> {
    let operator = &primitive(definitions, function)?.operator;
    operator.as_ref().map(|it| it.symbol)
}

/// The row of a function that the compiler supplies.
pub fn primitive(definitions: &impl Definitions, function: &Value) -> Option<&'static Primitive> {
    match function {
        Value::Function(id) if !definitions.is_opaque(*id) => match definitions.what(*id) {
            What::Primitive { row, .. } => Some(&PRIMITIVES[*row]),
            _ => None,
        },
        _ => None,
    }
}
