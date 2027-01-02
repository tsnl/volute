use std::cell::Cell;
use std::rc::Rc;

use crate::core::{
    Arm, BUILTIN_TYPES, Builtin, Definitions, Id, Line, Proof, Recursion, Term, Theorem, What,
};
use crate::primitives::{Operator, PRIMITIVES, Primitive};

//
// Public API
//

/// What a type or an instance is, once each function in it is applied. `variable` gives what stands for a variable, if it
/// is not to stand for itself. This ends, since no function that gives a type reaches itself, and neither the fields of a
/// type nor what an instance holds is looked into. Nor is a fact or a proof, which stays as it is.
pub fn evaluate(
    definitions: &impl Definitions,
    ty: &Term,
    variable: &dyn Fn(usize) -> Option<Term>,
) -> Term {
    let evaluation = Evaluation {
        definitions,
        extent: Extent::Open,
        steps: None,
    };
    evaluation.value(ty, variable)
}

/// What is made of a statement in at most `STEPS`. They are counted on from `taken`, and what is bound in an arm has the
/// number of a step. So that no variable in scope has it too, the count begins after those.
pub fn work_out<'d, D: Definitions>(
    definitions: &'d D,
    extent: Extent,
    taken: &'d Cell<usize>,
    work: impl FnOnce(&Evaluation<'d, D>) -> Term,
) -> Option<Term> {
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

/// What a definition takes, where it is given these values.
pub fn bound(values: &[Term]) -> impl Fn(usize) -> Option<Term> {
    |number| values.get(number).cloned()
}

/// The types of the fields of a case, in a struct or an enum at its arguments.
pub fn fields(definitions: &impl Definitions, of: &Term, case: usize) -> Vec<Term> {
    let (id, arguments) = of.data();
    let fields = definitions.cases(id)[case].fields.iter();
    fields
        .map(|field| evaluate(definitions, &field.ty, &bound(arguments)))
        .collect()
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
fn by_evaluation(test: bool) -> Term {
    let [ty, test] = [Term::Builtin(Builtin::Bool), Term::Bool(test)];
    let is_so = Line::By(BY_EVALUATION.into(), vec![0, 1]);
    let lines = (0..).zip([Line::Of(ty), Line::Of(test), is_so]).collect();
    let (taken, arguments) = (Vec::new(), [].into());
    let theorem = Rc::new(Theorem { taken, lines });
    Term::Proof(Proof { theorem, arguments })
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
    pub fn value(&self, term: &Term, variable: &dyn Fn(usize) -> Option<Term>) -> Term {
        let _ = self.pay(1);
        if self.is_spent() {
            return Term::Unit;
        }
        let is_worked_out = self.extent >= Extent::Locked;
        let shared = |term: &Rc<Term>| Rc::new(self.value(term, variable));
        let each = |terms: &[Term]| -> Rc<[Term]> {
            terms.iter().map(|it| self.value(it, variable)).collect()
        };
        let under = |first: usize, values: &[Term], term: &Term| {
            self.value(term, &|number| {
                let own = number.checked_sub(first).and_then(|it| values.get(it));
                own.cloned().or_else(|| variable(number))
            })
        };
        match term {
            Term::Variable(number, _) => {
                let value = variable(*number).unwrap_or_else(|| term.clone());
                if !matches!(value, Term::Make(..)) {
                    self.pay_for(&value);
                }
                value
            }
            Term::Global(_) => self.called(term.clone()),
            Term::Data(id, arguments) => Term::Data(*id, each(arguments)),
            Term::Fn(first, taken, result) => Term::Fn(*first, each(taken), shared(result)),
            Term::Call(function, given) => match &**function {
                Term::Lambda(first, _, body) => under(*first, &each(given), body),
                Term::Field(class, instance, number) => {
                    let (instance, given) = (shared(instance), each(given));
                    let gives = self.held(&instance, *number, &given);
                    gives.unwrap_or_else(|| {
                        let function = Term::Field(*class, instance, *number);
                        Term::Call(Rc::new(function), given)
                    })
                }
                _ => self.called(Term::Call(function.clone(), each(given))),
            },
            Term::Same(_) | Term::Proof(_) if self.steps.is_none() => term.clone(),
            Term::Same(sides) => {
                Term::Same(Rc::new(sides.each_ref().map(|it| self.value(it, variable))))
            }
            Term::Proof(Proof { theorem, arguments }) => Term::Proof(Proof {
                theorem: theorem.clone(),
                arguments: each(arguments),
            }),
            Term::Let {
                variable: number,
                value,
                body,
                ..
            } => under(*number, &[self.value(value, variable)], body),
            Term::Make(of, case, fields) => Term::Make(shared(of), *case, each(fields)),
            Term::Field(id, subject, number) => {
                let subject = shared(subject);
                match &*subject {
                    Term::Make(_, _, fields) if self.extent > Extent::AsWritten => {
                        fields[*number].clone()
                    }
                    _ => Term::Field(*id, subject, *number),
                }
            }
            Term::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => {
                let subject = shared(subject);
                let (case, bound): (usize, Rc<[Term]>) = match &*subject {
                    Term::Bool(value) if is_worked_out => {
                        (*value as usize, [by_evaluation(*value)].into())
                    }
                    Term::Make(_, case, fields) if is_worked_out => (*case, fields.clone()),
                    _ => {
                        let arm = |arm: &Arm| {
                            let (first, count) = (self.pay(arm.count), arm.count);
                            let own =
                                (first..first + count).map(|it| Term::Variable(it, "".into()));
                            let body = under(arm.first, &own.collect::<Vec<_>>(), &arm.body);
                            Arm { first, count, body }
                        };
                        return Term::Match {
                            subject,
                            of: shared(of),
                            arms: arms.iter().map(|it| it.as_ref().map(arm)).collect(),
                            rest: rest.as_ref().map(shared),
                            result: shared(result),
                        };
                    }
                };
                match &arms[case] {
                    Some(arm) => under(arm.first, &bound, &arm.body),
                    None => self.value(rest.as_ref().unwrap(), variable),
                }
            }
            Term::Lambda(..) => unreachable!("a function is only called, or held by an `impl`"),
            Term::Run(_) | Term::Done { .. } | Term::Then { .. } | Term::SomeRun(_) => {
                unreachable!("no type and no statement has a step in it")
            }
            Term::Unknown(_)
            | Term::Type
            | Term::Builtin(_)
            | Term::Number(..)
            | Term::Bool(_)
            | Term::Text(_)
            | Term::Unit => term.clone(),
        }
    }

    /// Then nothing that it gave is to be used.
    fn is_spent(&self) -> bool {
        self.steps.is_some_and(|(taken, end)| taken.get() >= end)
    }

    /// So that nothing that is worked out is larger than the number of steps, however much of it is shared.
    fn pay_for(&self, value: &Term) {
        let _ = self.pay(1);
        if !self.is_spent() {
            value.parts().iter().for_each(|part| self.pay_for(part));
        }
    }

    /// The number of the first of these steps.
    fn pay(&self, steps: usize) -> usize {
        self.steps
            .map_or(0, |(taken, _)| taken.replace(taken.get() + steps))
    }

    /// What a constant is, or the call of a function where what it is given stays as it is.
    pub fn called(&self, term: Term) -> Term {
        let (id, given): (Id, &[Term]) = match &term {
            Term::Global(id) => (*id, &[]),
            Term::Call(function, given) if let Term::Global(id) = **function => (id, given),
            _ => return term,
        };
        if self.extent == Extent::AsWritten || self.is_shut(id) {
            return term;
        }
        match self.definitions.what(id) {
            // A recursor waits for the case, and behind a lock for the key.
            What::Value {
                recursion: Some(Recursion::OnAPart(place)),
                ..
            } if self.extent != Extent::Open || !matches!(given[*place], Term::Make(..)) => term,
            What::Value {
                value: Term::Lambda(.., body),
                ..
            } => match self.definitions.instance_fields(id) {
                None if self.extent >= Extent::Locked => self.value(body, &bound(given)),
                _ => term,
            },
            What::Value { value, .. } => self.value(value, &|_| None),
            What::Primitive { ty, row } => {
                let operands: Option<Vec<i32>> = given.iter().map(literal).collect();
                match (&PRIMITIVES[*row].operator, operands) {
                    (Some(operator), Some(operands)) => operate(operator, ty, operands),
                    _ => term,
                }
            }
            What::Extern { .. } => unreachable!("one is opaque, and gives no type"),
            What::Data { .. } => unreachable!("a type is no call"),
        }
    }

    /// What the function of this number gives that an instance holds, if it is known which `impl` made that.
    fn held(&self, instance: &Term, number: usize, given: &[Term]) -> Option<Term> {
        let Term::Call(function, known) = instance else {
            return None;
        };
        let id = function.global();
        if self.is_shut(id) {
            return None;
        }
        let Term::Lambda(first, _, body) = &self.definitions.instance_fields(id)?[number] else {
            unreachable!("an instance holds only functions")
        };
        Some(self.value(body, &|it| match it.checked_sub(*first) {
            Some(it) => given.get(it).cloned(),
            None => known.get(it).cloned(),
        }))
    }

    /// Whether the kernel does not look into it either, for a statement.
    fn is_shut(&self, id: Id) -> bool {
        self.steps.is_some() && self.definitions.is_opaque(id)
    }
}

fn literal(value: &Term) -> Option<i32> {
    match value {
        Term::Number(number, _) => Some(*number as i32),
        Term::Bool(value) => Some(*value as i32),
        _ => None,
    }
}

fn operate(operator: &Operator, ty: &Term, operands: Vec<i32>) -> Term {
    let second = operands.get(1).copied().unwrap_or(0);
    let given = (operator.gives)(operands[0], second);
    match ty {
        Term::Fn(.., result) if **result == Term::Builtin(Builtin::Bool) => Term::Bool(given != 0),
        _ => Term::Number(given.into(), Builtin::I32),
    }
}

//
// A term as a program writes it
//

/// With `_` for what is unknown or has no name, and a call without what no one writes in one.
pub fn written(definitions: &impl Definitions, term: &Term) -> String {
    let written = |term: &Term| written(definitions, term);
    let operand = |term: &Term| match term {
        Term::Call(function, _) if operator(definitions, function).is_some() => {
            format!("({})", written(term))
        }
        Term::Match { .. } => format!("({})", written(term)),
        term => written(term),
    };
    let side = |term: &Term| match term {
        Term::Match { .. } => operand(term),
        term => written(term),
    };
    match term {
        Term::Type => "Type".to_string(),
        Term::Builtin(builtin) => {
            let mut types = BUILTIN_TYPES.iter();
            let found = types.find(|(_, other)| other == builtin);
            found.expect("no value is a handler").0.to_string()
        }
        Term::Fn(_, taken, result) => {
            format!("Fn ({}) {}", listed(definitions, taken), written(result))
        }
        Term::Global(id) => definitions.name(*id),
        Term::Data(id, arguments) => match (definitions.name(*id), arguments.is_empty()) {
            (name, true) => name,
            (name, false) => format!("{name}({})", listed(definitions, arguments)),
        },
        Term::Variable(_, name) => name.to_string(),
        Term::Number(number, _) => number.to_string(),
        Term::Bool(value) => value.to_string(),
        Term::Text(text) => format!("{text:?}"),
        Term::Make(of, case, parts) => {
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
                false => format!("{name} {{ {} }}", fields.join(", ")),
            }
        }
        Term::Field(id, subject, number) => {
            let field = &definitions.cases(*id)[0].fields[*number].name;
            format!("{}.{field}", operand(subject))
        }
        Term::Call(function, given) => match (operator(definitions, function), &given[..]) {
            (Some(symbol), [one]) => format!("{symbol}{}", operand(one)),
            (Some(symbol), [one, other]) => {
                format!("{} {symbol} {}", operand(one), operand(other))
            }
            _ => {
                let places = match **function {
                    Term::Global(id) => definitions.round(id, given.len()),
                    _ => (0..given.len()).collect(),
                };
                let given: Vec<Term> = places.into_iter().map(|it| given[it].clone()).collect();
                format!("{}({})", written(function), listed(definitions, &given))
            }
        },
        Term::Match { subject, .. } => match term.choice() {
            Some((test, [no, yes])) => match (&no.body, &yes.body) {
                (Term::Bool(false), other) => format!("{} and {}", side(test), side(other)),
                (other, Term::Bool(true)) => format!("{} or {}", side(test), side(other)),
                (no, yes) => {
                    format!(
                        "if ({}) {} else {}",
                        written(test),
                        written(yes),
                        written(no)
                    )
                }
            },
            None => format!("match ({}) {{...}}", written(subject)),
        },
        Term::Same(sides) => match &**sides {
            [_, test, Term::Bool(true)] => written(test),
            [_, test, Term::Bool(false)] => format!("!{}", operand(test)),
            [_, one, other] => format!("{} = {}", side(one), side(other)),
        },
        Term::Unit => "()".to_string(),
        _ => "_".to_string(),
    }
}

fn listed(definitions: &impl Definitions, terms: &[Term]) -> String {
    let terms = terms.iter().map(|it| written(definitions, it));
    terms.collect::<Vec<_>>().join(", ")
}

fn operator(definitions: &impl Definitions, function: &Term) -> Option<&'static str> {
    let operator = &primitive(definitions, function)?.operator;
    operator.as_ref().map(|it| it.symbol)
}

/// The row of a function that the compiler supplies.
pub fn primitive(definitions: &impl Definitions, function: &Term) -> Option<&'static Primitive> {
    match function {
        Term::Global(id) if !definitions.is_opaque(*id) => match definitions.what(*id) {
            What::Primitive { row, .. } => Some(&PRIMITIVES[*row]),
            _ => None,
        },
        _ => None,
    }
}
