use std::collections::HashMap;
use std::ops::Range;
use std::{mem, slice};

use crate::core::{self, Definition, Definitions, Proof, Recursion, What};
use crate::eval::{self, evaluate, read_back, unboxed};
use crate::export::{Binder, Export, Kind, TermNumber, recursor_name};
use crate::primitives::PRIMITIVES;
use crate::recursor::{self, Case, Data, Level};
use crate::value;

//
// Public API
//

/// What every export starts from: Lean's own declarations, and ours of `base/Volute.lean`.
pub const BASE: &str = include_str!("../base/base.ndjson");

/// The program's declarations in Lean's export format, as the lines that follow the base.
pub fn export(program: &core::Program) -> String {
    let mut declared: Vec<Vec<Data>> = Vec::new();
    let mut lowering = Lowering::after(program, BASE);
    for group in &program.groups {
        let types = data(program, group);
        match types.is_empty() {
            true => lowering.values(group),
            false => {
                lowering.to.types(&types, &declared);
                declared.push(types);
            }
        }
    }
    lowering.to.lines
}

/// The declaration of a group of types, as the lines that follow a program's.
pub fn types(program: &str, group: &[Data], containers: &[Vec<Data>]) -> String {
    let mut export = Export::after(&[BASE, program].concat());
    export.types(group, containers);
    export.lines
}

/// The theorem that `main` gives `result`, as the lines that follow a program's. Its proof is that both sides
/// compute to the same number.
pub fn main_gives(program: &str, result: i32) -> String {
    let mut export = Export::after(&[BASE, program].concat());
    let int32 = export.constant("Int32", &[]);
    let result = export.int32(result);
    let main = export.constant("user.main", &[]);
    let statement = export.apply("Eq", &[Level::One], &[int32, main, result]);
    let proof = export.apply("Eq.refl", &[Level::One], &[int32, result]);
    export.prove("user.main.result", statement, proof);
    export.lines
}

/// The equations that each function which calls itself on parts gives what its body does as it is written, as the lines that
/// follow a program's. To see that, the kernel may have to compute what a body only mentions, so only the tests ask.
pub fn are_their_bodies(program: &core::Program, export: &str) -> String {
    let mut lowering = Lowering::after(program, &[BASE, export].concat());
    let ids = (0..program.definitions.len()).map(core::Id);
    ids.filter_map(|id| itself(program, id))
        .for_each(|itself| lowering.is_its_body(itself));
    lowering.to.lines
}

//
// Names. A module's is a single part of a name, as `user/geo/shapes` is, so nothing of one module is ever under a name of
// another. No name of the base begins with such a part
//

fn kernel_name(Definition { module, name, .. }: &Definition) -> String {
    format!("{module}.{name}")
}

// What the compiler adds to a binding is under a number, since no name in a source is one.

/// The body of a function that is not known to end is a declaration apart, and so are the equations of one that is.
fn body_name(definition: &Definition) -> String {
    format!("{}.1", kernel_name(definition))
}

/// `name` is the kernel's name of the type.
fn case_name(name: &str, case: &core::Case) -> String {
    format!("{name}.0.{}", case.name)
}

//
// Core as kernel terms. The kernel too names a variable by the binders between it and its own. But a function that calls
// itself is put together anew, so what is kept of a variable is what does not change then: its *place*, the number of
// binders outside of its own
//

struct Lowering<'p> {
    program: &'p core::Program,
    to: Export,
    /// The place of each variable of core that is in scope, the innermost last.
    scope: Vec<usize>,
    /// The binders around what is being written, the innermost last.
    around: Vec<Binder>,
    /// The function being written, and the arm of the recursor that this is.
    within: Option<(Itself<'p>, Arm)>,
    /// Whether what is being written is what the definition returns, and not only something on the way to that.
    is_returned: bool,
}

impl<'p> Lowering<'p> {
    fn after(program: &'p core::Program, lines: &str) -> Self {
        Lowering {
            program,
            to: Export::after(lines),
            scope: Vec::new(),
            around: Vec::new(),
            within: None,
            is_returned: true,
        }
    }

    fn values(&mut self, group: &[core::Id]) {
        let program = self.program;
        let definitions = || group.iter().map(|id| (*id, &program.definitions[id.0]));
        for (_, definition) in definitions() {
            if let What::Extern { ty, witness, .. }
            | What::Value {
                ty,
                recursion: Some(Recursion::Unknown(witness)),
                ..
            } = &definition.what
            {
                self.hide(&kernel_name(definition), ty, witness);
            }
        }
        for (id, definition) in definitions() {
            if let What::Primitive { ty, row } = &definition.what {
                let value = self.to.constant(PRIMITIVES[*row].kernel, &[]);
                self.declare(&kernel_name(definition), ty, value);
            } else if let Some(itself) = itself(program, id) {
                self.recursive(itself);
            } else if let What::Value {
                ty,
                value,
                recursion,
            } = &definition.what
            {
                let name = match recursion {
                    Some(_) => body_name(definition),
                    None => kernel_name(definition),
                };
                let value = self.lower(value);
                self.declare(&name, ty, value);
            }
        }
    }

    /// A lemma is a theorem.
    fn declare(&mut self, name: &str, ty: &core::Term, value: TermNumber) {
        let stated = self.lower(ty);
        match ty.is_of_a_lemma() {
            true => self.to.prove(name, stated, value),
            false => self.to.define(name, stated, value),
        }
    }

    /// Declares a function that is not known to end, or one of the host's. The witness has the type of what it gives.
    fn hide(&mut self, name: &str, ty: &core::Term, witness: &core::Term) {
        let core::Term::Fn(parameters, _) = ty else {
            unreachable!("a constant does not reach itself")
        };
        let ty = self.lower(ty);
        let value = self.under("lam", parameters, witness);
        self.to.hide(name, ty, value);
    }

    /// A term on the way to what the one around it gives: an argument, a test, a type.
    fn lower(&mut self, term: &core::Term) -> TermNumber {
        let is_returned = mem::take(&mut self.is_returned);
        let number = self.lower_in_place(term);
        self.is_returned = is_returned;
        number
    }

    /// A term that gives what the one around it gives: what follows a binding, or an arm.
    fn lower_in_place(&mut self, term: &core::Term) -> TermNumber {
        let term = unboxed(self.program, term);
        match term {
            core::Term::Local(_) => {
                let place = self.place(term).unwrap();
                self.variable(place)
            }
            core::Term::Global(id) => {
                let name = kernel_name(&self.program.definitions[id.0]);
                self.to.constant(&name, &[])
            }
            core::Term::Type | core::Term::Builtin(_) => self.to.tree(&type_of(self.program, term)),
            core::Term::Unknown { .. } => unreachable!("the elaborator solves each"),
            core::Term::Number(number, _) => self.to.int32(*number as i32),
            core::Term::Bool(value) => self.to.bool(*value),
            core::Term::Text(text) => self.to.text(text),
            core::Term::Unit => self.to.constant("Unit.unit", &[]),
            core::Term::Fn(parameters, result) => self.under("forallE", parameters, result),
            core::Term::Fact(test, outcome) => {
                let test = self.lower(test);
                self.to.fact(test, *outcome)
            }
            core::Term::Proof(Proof { theorem, arguments }) => self.applied(theorem, arguments),
            core::Term::Lambda(parameters, body) => self.under("lam", parameters, body),
            core::Term::Call(function, given) => self.call(function, given),
            core::Term::Let { ty, value, body } => self.closed(|it| {
                // A second name of a variable is that variable.
                let place = it.place(value).unwrap_or_else(|| {
                    let [ty, value] = [ty, value].map(|term| it.lower(term));
                    it.open(Binder::Let(ty, value))
                });
                it.with([place], body)
            }),
            core::Term::Run(result) => self.applied("Volute.Run", [&**result]),
            core::Term::Done { ty, value } => self.applied("Volute.Run.done", [&**ty, value]),
            core::Term::Then {
                ty,
                result,
                step,
                rest,
            } => {
                let run = self.applied("Volute.Run.bind", [&**ty, result, step]);
                let rest = self.under("lam", slice::from_ref(ty), rest);
                self.to.call(run, &[rest])
            }
            core::Term::SomeRun(result) => self.applied("Volute.Run.mk", [&**result]),
            core::Term::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => match (self.settled(subject), &**of) {
                (Some(arm), _) => match &arms[arm.case] {
                    Some(body) => self.with(arm.fields, body),
                    None => self.with([], rest.as_deref().unwrap()),
                },
                (None, core::Term::Builtin(_)) => self.if_else(subject, arms, result),
                (None, of) => self.match_on(of, subject, arms, rest.as_deref(), result),
            },
            core::Term::Make(of, case, fields) => {
                let fields = self.each(fields);
                self.case_of(of, *case, &fields)
            }
            core::Term::Field(of, subject, number) => {
                // nanoda lays the subjects of two such fields beside each other as they are written, and where only one of them
                // is a `let` it works the other out, however long that is. So each is one.
                let subject = self.closed(|it| {
                    let [ty, value] = [of, subject].map(|term| it.lower(term));
                    let place = it.open(Binder::Let(ty, value));
                    it.variable(place)
                });
                let ty = kernel_name(&self.program.definitions[head(of).0.0]);
                self.to.field(&ty, *number, subject)
            }
        }
    }

    fn each<'t>(&mut self, terms: impl IntoIterator<Item = &'t core::Term>) -> Vec<TermNumber> {
        terms.into_iter().map(|term| self.lower(term)).collect()
    }

    /// A constant that is declared at no levels, applied to arguments of core.
    fn applied<'t>(
        &mut self,
        name: &str,
        given: impl IntoIterator<Item = &'t core::Term>,
    ) -> TermNumber {
        let given = self.each(given);
        self.to.apply(name, &[], &given)
    }

    /// In an arm of the recursor that a function is, a call of itself is what the recursor gave for the part.
    fn call(&mut self, function: &core::Term, given: &[core::Term]) -> TermNumber {
        let (function, given) = match self.within.clone() {
            Some((itself, arm)) if *function == core::Term::Global(itself.id) => {
                let part = self.place(&given[itself.on]).unwrap();
                let (_, proof) = self.number(itself.id);
                let others = self.each(itself.others().map(|number| &given[number]));
                let given = [vec![proof], others].concat();
                (self.variable(arm.gave[&part]), given)
            }
            _ => (self.lower(function), self.each(given)),
        };
        self.to.call(function, &given)
    }

    fn case_of(&mut self, of: &core::Term, case: usize, fields: &[TermNumber]) -> TermNumber {
        let (id, arguments) = head(of);
        let name = kernel_name(&self.program.definitions[id.0]);
        let case = self.applied(&case_name(&name, &self.program.cases(id)[case]), arguments);
        self.to.call(case, fields)
    }

    fn if_else(
        &mut self,
        subject: &core::Term,
        arms: &[Option<core::Term>],
        result: &core::Term,
    ) -> TermNumber {
        let level = match result {
            core::Term::Fact(..) => Level::Zero,
            _ => Level::One,
        };
        let [subject, result] = [subject, result].map(|term| self.lower(term));
        let [no, yes] = [false, true].map(|outcome| {
            self.closed(|it| {
                let fact = it.to.fact(subject, outcome);
                let place = it.open(Binder::Takes("lam", fact));
                it.with([place], arms[outcome as usize].as_ref().unwrap())
            })
        });
        let given = [result, subject, yes, no];
        self.to.apply("Volute.ite", &[level], &given)
    }

    fn match_on(
        &mut self,
        of: &core::Term,
        subject: &core::Term,
        arms: &[Option<core::Term>],
        rest: Option<&core::Term>,
        result: &core::Term,
    ) -> TermNumber {
        self.closed(|it| {
            // What several cases take is written once, bound in front.
            let rest = rest.map(|rest| {
                let (ty, rest) = (it.lower(result), it.with([], rest));
                it.open(Binder::Let(ty, rest))
            });
            let gives = |it: &mut Self, _| it.lower(result);
            let body = |it: &mut Self, arm: &Arm| match &arms[arm.case] {
                Some(body) => it.with(arm.fields.clone(), body),
                None => it.variable(rest.unwrap()),
            };
            let function = it.recursor(of, &gives, &body);
            let subject = it.lower(subject);
            it.to.call(function, &[subject])
        })
    }

    /// The arm that is being written, if a `match` on this subject is returned and the subject is the parameter, which is
    /// bound after all that the arm binds.
    fn settled(&self, subject: &core::Term) -> Option<Arm> {
        let (_, arm) = self.within.as_ref().filter(|_| self.is_returned)?;
        let whole = arm.fields.end + arm.gave.len();
        (self.place(subject) == Some(whole)).then(|| arm.clone())
    }

    /// The function that has an arm for each case of a type. `gives` writes the type of what it gives for the value at a
    /// place.
    fn recursor(
        &mut self,
        of: &core::Term,
        gives: &dyn Fn(&mut Self, usize) -> TermNumber,
        body: &dyn Fn(&mut Self, &Arm) -> TermNumber,
    ) -> TermNumber {
        let (id, arguments) = head(of);
        let mut given = self.each(arguments);
        let ty = self.lower(of);
        given.push(self.closed(|it| {
            let subject = it.open(Binder::Takes("lam", ty));
            gives(it, subject)
        }));
        for case in 0..self.program.cases(id).len() {
            given.push(self.closed(|it| {
                let arm = it.arm("lam", of, case, gives);
                body(it, &arm)
            }));
        }
        let name = recursor_name(&kernel_name(&self.program.definitions[id.0]));
        self.to.apply(&name, &[], &given)
    }

    /// Opens a binder for each field of a case, and then one for what is given for each that is a part.
    fn arm(
        &mut self,
        kind: Kind,
        of: &core::Term,
        case: usize,
        gives: &dyn Fn(&mut Self, usize) -> TermNumber,
    ) -> Arm {
        let types = self.field_types(of, case);
        let fields = self.around.len()..self.around.len() + types.len();
        for ty in &types {
            let ty = self.lower(ty);
            let _ = self.open(Binder::Takes(kind, ty));
        }
        let part = |(place, ty)| (unboxed(self.program, ty) == of).then_some(place);
        let parts: Vec<usize> = fields.clone().zip(&types).filter_map(part).collect();
        let gave = parts.into_iter().map(|part| {
            let ty = gives(self, part);
            (part, self.open(Binder::Takes(kind, ty)))
        });
        Arm {
            case,
            fields,
            gave: gave.collect(),
        }
    }

    /// The type of each field of a case, for a type that stands here.
    fn field_types(&self, of: &core::Term, case: usize) -> Vec<core::Term> {
        let depth = self.scope.len();
        let variable = |index| value::Value::Variable(depth - 1 - index, "_".into());
        let fields = eval::fields(self.program, &evaluate(self.program, of, &variable), case);
        fields.iter().map(|ty| read_back(ty, depth)).collect()
    }
}

/// What an arm of a recursor binds: the fields of its case, and then what the recursor gives for each that is a part.
#[derive(Clone)]
struct Arm {
    case: usize,
    /// Their places.
    fields: Range<usize>,
    /// For the place of each part, that of what the recursor gives for it.
    gave: HashMap<usize, usize>,
}

/// The struct or the enum that a type is, and its arguments.
fn head(of: &core::Term) -> (core::Id, &[core::Term]) {
    match of {
        core::Term::Global(id) => (*id, &[]),
        core::Term::Call(function, arguments) => (function.global(), arguments),
        _ => unreachable!("only a struct and an enum have cases"),
    }
}

//
// Variables and binders
//

impl Lowering<'_> {
    /// The place of a variable, also where a box in it is read.
    fn place(&self, term: &core::Term) -> Option<usize> {
        match unboxed(self.program, term) {
            core::Term::Local(index) => Some(self.scope[self.scope.len() - 1 - index]),
            _ => None,
        }
    }

    fn variable(&mut self, place: usize) -> TermNumber {
        self.to.variable(self.around.len() - 1 - place)
    }

    fn variables(&mut self, places: impl IntoIterator<Item = usize>) -> Vec<TermNumber> {
        places.into_iter().map(|it| self.variable(it)).collect()
    }

    /// The same as `lower_in_place`, where the innermost variables of the term are those at these places.
    fn with(&mut self, places: impl IntoIterator<Item = usize>, term: &core::Term) -> TermNumber {
        self.closed(|it| {
            it.scope.extend(places);
            it.lower_in_place(term)
        })
    }

    /// The kernel's functions take one argument, so there is a binder for each parameter, the last innermost. The type of
    /// each is a term under those before it.
    fn under(&mut self, kind: Kind, taken: &[core::Term], body: &core::Term) -> TermNumber {
        self.closed(|it| {
            it.take(kind, taken);
            it.lower(body)
        })
    }

    fn take(&mut self, kind: Kind, taken: &[core::Term]) {
        for ty in taken {
            let ty = self.lower(ty);
            let place = self.open(Binder::Takes(kind, ty));
            self.scope.push(place);
        }
    }

    /// What this writes, under each binder that it opens, whose variables are then out of scope.
    fn closed(&mut self, write: impl FnOnce(&mut Self) -> TermNumber) -> TermNumber {
        let (variables, binders) = (self.scope.len(), self.around.len());
        let term = write(self);
        self.scope.truncate(variables);
        let inward = self.around.split_off(binders).into_iter();
        inward.rfold(term, |body, binder| self.to.bind(binder, body))
    }

    /// What is written from here on is under one more binder, whose variable has this place.
    fn open(&mut self, binder: Binder) -> usize {
        self.around.push(binder);
        self.around.len() - 1
    }
}

//
// A function that calls itself on parts of a parameter is the recursor of that parameter's type. What the recursor gives
// is a function of the other parameters, since they may change from call to call. In the arm for a case a call of the
// function is what the recursor gave for the part, and a `match` on the parameter that is returned is the arm that it has
// there. Anywhere else the parameter is a variable: were the kernel told which case it is, it would go on where `eval` waits
//

#[derive(Clone, Copy)]
struct Itself<'p> {
    id: core::Id,
    taken: &'p [core::Term],
    result: &'p core::Term,
    body: &'p core::Term,
    /// The number of the parameter that the function goes through, and its type.
    on: usize,
    of: &'p core::Term,
}

fn itself(program: &core::Program, id: core::Id) -> Option<Itself<'_>> {
    match program.what(id) {
        What::Value {
            ty: core::Term::Fn(taken, result),
            value: core::Term::Lambda(_, body),
            recursion: Some(Recursion::OnAPart(on)),
        } => Some(Itself {
            id,
            taken,
            result,
            body,
            on: *on,
            of: unboxed(program, &taken[*on]),
        }),
        _ => None,
    }
}

impl Itself<'_> {
    /// The parameters that may change from call to call.
    fn others(&self) -> impl Iterator<Item = usize> {
        let is_type = |number: &usize| self.taken[*number] == core::Term::Type;
        (0..self.taken.len()).filter(move |number| *number != self.on && !is_type(number))
    }
}

impl<'p> Lowering<'p> {
    fn recursive(&mut self, itself: Itself<'p>) {
        let value = self.closed(|it| {
            it.take("lam", itself.taken);
            // The parameter's type is under those before it.
            it.scope.truncate(itself.on);
            let gives = |it: &mut Self, whole| it.gives(itself, whole);
            let function = it.recursor(itself.of, &gives, &|it, arm| {
                it.take_in_a_case("lam", itself, arm);
                it.within = Some((itself, arm.clone()));
                let body = it.lower_in_place(itself.body);
                it.within = None;
                body
            });
            let (_, proof) = it.number(itself.id);
            let subject = it.variable(itself.on);
            let given = [vec![subject, proof], it.variables(itself.others())].concat();
            it.to.call(function, &given)
        });
        let ty = self.under("forallE", itself.taken, itself.result);
        let name = kernel_name(&self.program.definitions[itself.id.0]);
        self.to.define(&name, ty, value);
    }

    /// An equation for each case of the parameter, both sides of which compute to the same.
    fn is_its_body(&mut self, itself: Itself<'p>) {
        let own = (0..itself.taken.len()).rev().map(core::Term::Local);
        let call = core::Term::Call(Box::new(core::Term::Global(itself.id)), own.collect());
        for case in 0..self.program.cases(head(itself.of).0).len() {
            let mut equation = |kind, equality, given: &[&core::Term]| {
                self.closed(|it| {
                    it.take(kind, itself.taken);
                    it.scope.truncate(itself.on);
                    let gives = |it: &mut Self, whole| it.gives(itself, whole);
                    let arm = it.arm(kind, itself.of, case, &gives);
                    it.take_in_a_case(kind, itself, &arm);
                    let given = it.each(given.iter().copied());
                    it.to.apply(equality, &[Level::One], &given)
                })
            };
            let statement = equation("forallE", "Eq", &[itself.result, &call, itself.body]);
            let proof = equation("lam", "Eq.refl", &[itself.result, &call]);
            let name = body_name(&self.program.definitions[itself.id.0]);
            self.to.prove(&format!("{name}.{case}"), statement, proof);
        }
    }

    /// The type of what the recursor gives for the value at this place.
    fn gives(&mut self, itself: Itself<'p>, whole: usize) -> TermNumber {
        self.closed(|it| {
            it.take_anew("forallE", itself, whole);
            it.lower(itself.result)
        })
    }

    /// Takes the parameters in an arm, where the one that the function goes through is given the arm's case.
    fn take_in_a_case(&mut self, kind: Kind, itself: Itself<'p>, arm: &Arm) {
        let fields = self.variables(arm.fields.clone());
        let ty = self.lower(itself.of);
        let made = self.case_of(itself.of, arm.case, &fields);
        let whole = self.open(Binder::Given(ty, made));
        self.take_anew(kind, itself, whole);
    }

    /// Takes the parameters again, where the one that the function goes through is the variable at `whole`. Those that may
    /// change from call to call have binders of their own, after one for the function's number.
    fn take_anew(&mut self, kind: Kind, itself: Itself<'p>, whole: usize) {
        let (is_itself, _) = self.number(itself.id);
        let _ = self.open(Binder::Takes(kind, is_itself));
        for (number, ty) in itself.taken.iter().enumerate() {
            let place = match ty {
                _ if number == itself.on => whole,
                core::Term::Type => number,
                ty => {
                    let ty = self.lower(ty);
                    self.open(Binder::Takes(kind, ty))
                }
            };
            self.scope.push(place);
        }
    }

    /// That a function's number is itself, and the proof. The kernel may lay two functions beside each other that wait for
    /// one value, and there may be more than it can compute in the facts that they ask for and in their arms. So the number
    /// stands before those facts in the type of what the recursor gives, and after the arms in a call: from whichever end
    /// the kernel compares the two, it comes to the numbers first.
    fn number(&mut self, id: core::Id) -> (TermNumber, TermNumber) {
        let (nat, number) = (self.to.constant("Nat", &[]), self.to.natural(&id.0.into()));
        let is_itself = self.to.apply("Eq", &[Level::One], &[nat, number, number]);
        let proof = self.to.apply("Eq.refl", &[Level::One], &[nat, number]);
        (is_itself, proof)
    }
}

//
// Types, as the recursors are made of them
//

/// The types of a group, where it is not one of values. The kernel is told nothing of `Arc`: a box is what it holds, so
/// a type that holds a box of itself is there one that holds itself.
fn data(program: &core::Program, group: &[core::Id]) -> Vec<Data> {
    let told = group.iter().filter(|id| !program.is_box(**id));
    let definitions = told.map(|id| &program.definitions[id.0]);
    let types = definitions.filter_map(|definition| match &definition.what {
        What::Data { parameters, cases } => Some((kernel_name(definition), parameters, cases)),
        _ => None,
    });
    types
        .map(|(name, parameters, cases)| {
            let parameters = parameters.iter().map(|ty| type_of(program, ty));
            let parameters: Vec<recursor::Term> = parameters.collect();
            let cases = cases.iter().map(|it| case(program, &name, &parameters, it));
            Data {
                cases: cases.collect(),
                ty: recursor::function(&parameters, recursor::Term::Sort(Level::One)),
                name,
            }
        })
        .collect()
}

/// A function from the type's parameters and the fields to the type, whose name in the kernel is `name`.
fn case(
    program: &core::Program,
    name: &str,
    parameters: &[recursor::Term],
    case: &core::Case,
) -> Case {
    let fields = case.fields.iter().enumerate();
    let fields = fields.map(|(before, it)| recursor::under(&type_of(program, &it.ty), before));
    let taken: Vec<recursor::Term> = parameters.iter().cloned().chain(fields).collect();
    let own = (0..parameters.len()).map(|index| recursor::Term::Bound(taken.len() - 1 - index));
    let own: Vec<recursor::Term> = own.collect();
    Case {
        name: case_name(name, case),
        ty: recursor::function(&taken, recursor::call(&recursor::constant(name), &own)),
    }
}

fn type_of(program: &core::Program, ty: &core::Term) -> recursor::Term {
    let each = |types: &[core::Term]| {
        let types = types.iter().map(|ty| type_of(program, ty));
        types.collect::<Vec<_>>()
    };
    match unboxed(program, ty) {
        core::Term::Type => recursor::Term::Sort(Level::One),
        core::Term::Builtin(builtin) => recursor::constant(match builtin {
            core::Builtin::I32 => "Int32",
            core::Builtin::Bool => "Bool",
            core::Builtin::Text => "Volute.Text",
            core::Builtin::Unit => "Unit",
            core::Builtin::Io => "Volute.IO",
        }),
        core::Term::Local(index) => recursor::Term::Bound(*index),
        core::Term::Global(id) => recursor::constant(&kernel_name(&program.definitions[id.0])),
        core::Term::Call(function, given) => {
            recursor::call(&type_of(program, function), &each(given))
        }
        core::Term::Fn(taken, result) => recursor::function(&each(taken), type_of(program, result)),
        _ => unreachable!("this is not a type"),
    }
}
