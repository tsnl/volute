use std::collections::{BTreeMap, HashMap};
use std::ops::Range;
use std::rc::Rc;
use std::{iter, mem, slice};

use crate::core::{
    self, Definition, Definitions, Line, Proof, Reason, Recursion, Term, Theorem, What,
};
use crate::eval;
use crate::export::{Binder, Export, Kind, Level, Recursor, TermNumber, Type, Types};
use crate::primitives::PRIMITIVES;

//
// Public API
//

/// What every export starts from: Lean's own declarations, and ours of `base/Volute.lean`.
pub const BASE: &str = include_str!("../base/base.ndjson");

/// The program's declarations in Lean's export format, as the lines that follow the base.
pub fn export(program: &core::Program) -> String {
    let mut to = Export::after(BASE);
    let key = to.constant("Volute.Key", &[]);
    let mut lowering = Lowering {
        program,
        to,
        scope: Vec::new(),
        around: vec![Binder::Takes("lam", key)],
        within: None,
        proofs: HashMap::new(),
    };
    for group in &program.groups {
        match program.what(group[0]) {
            What::Data { parameters, .. } => lowering.types(group, parameters),
            _ => lowering.values(group),
        }
    }
    lowering.to.lines
}

/// The theorem that `main` gives `result`, as the lines that follow a program's. Its proof is that both sides
/// compute to the same number.
pub fn main_gives(program: &str, result: i32) -> String {
    let mut export = Export::after(&[BASE, program].concat());
    let [int32, master] = ["Int32", "Volute.Key.master"].map(|name| export.constant(name, &[]));
    let result = export.int32(result);
    let main = export.apply("user.main", &[], &[master]);
    let statement = export.apply("Eq", &[Level::One], &[int32, main, result]);
    let proof = export.apply("Eq.refl", &[Level::One], &[int32, result]);
    export.prove("user.main.result", statement, proof);
    export.lines
}

//
// Names. A module's is a single part of a name, as `user/geo/shapes` is, so nothing of one module is ever under a name of
// another. No name of the base begins with such a part
//

fn kernel_name(Definition { module, name, .. }: &Definition) -> String {
    format!("{module}.{name}")
}

// What the compiler adds to a binding is under a number, since no name in a source is one.

/// `name` is the kernel's name of the type.
fn case_name(name: &str, case: &core::Case) -> String {
    format!("{name}.0.{}", case.name)
}

/// What is made beside a binding: what is behind a lock, or a body that may not end.
fn name_beside(name: &str) -> String {
    format!("{name}.1")
}

//
// Core as kernel terms. The kernel names a variable by the binders between it and its own (de Bruijn, "Lambda calculus
// notation with nameless dummies", 1972). What is kept of one here is what does not change under more binders: its *place*,
// the number of binders outside of its own
//

/// The places of the key, of a function's first parameter, and of what stands for a function in a theorem about it.
const KEY: usize = 0;
const PARAMETERS: usize = 1;
const ITSELF: usize = 1;

struct Lowering<'p> {
    program: &'p core::Program,
    to: Export,
    /// The number in core of each variable in scope, and its place, the innermost last.
    scope: Vec<(usize, usize)>,
    /// The binders around what is being written, the innermost last. The outermost is that of the key.
    around: Vec<Binder>,
    /// The function whose body is being written, and the arm for a case that this is.
    within: Option<(Itself<'p>, Arm)>,
    /// The proofs that are written already, by the theorem, the places of what it is given and the number of binders around
    /// it. One may stand in what another is about, and that in the next.
    proofs: HashMap<(*const Theorem, Vec<usize>, usize), TermNumber>,
}

/// As a definition, as a theorem, or hidden.
type Declare = fn(&mut Export, &str, TermNumber, TermNumber);

impl<'p> Lowering<'p> {
    fn values(&mut self, group: &[core::Id]) {
        let program = self.program;
        let definitions = || group.iter().map(|id| (*id, &program.definitions[id.0]));
        for (_, definition) in definitions() {
            if let What::Extern {
                ty: ty @ Term::Fn(_, taken, _),
                witness,
                ..
            }
            | What::Value {
                ty: ty @ Term::Fn(_, taken, _),
                recursion: Some(Recursion::Unknown(witness)),
                ..
            } = &definition.what
            {
                let (ty, value) = (self.lower(ty), self.under("lam", 0, taken, witness));
                self.declare(Export::hide, &kernel_name(definition), ty, value);
            }
        }
        for (id, definition) in definitions() {
            let name = kernel_name(definition);
            let (name, ty, value) = match &definition.what {
                What::Value {
                    ty: Term::Fn(_, taken, result),
                    value: Term::Lambda(.., body),
                    recursion: Some(Recursion::OnAPart(on)),
                } => {
                    self.recursive(Itself {
                        id,
                        taken,
                        result,
                        body,
                        on: *on,
                        of: &taken[*on],
                    });
                    continue;
                }
                What::Value {
                    ty,
                    value,
                    recursion: Some(Recursion::Unknown(_)),
                } => (name_beside(&name), ty, self.lower(value)),
                What::Value { ty, value, .. } => (name, ty, self.lower(value)),
                What::Primitive { ty, row } => {
                    let constant = format!("Volute.{}", PRIMITIVES[*row].name);
                    (name, ty, self.to.constant(&constant, &[]))
                }
                What::Extern { .. } | What::Data { .. } => continue,
            };
            let how = match ty.is_of_a_lemma() {
                true => Export::prove,
                false => Export::define,
            };
            let ty = self.lower(ty);
            self.declare(how, &name, ty, value);
        }
    }

    /// All that a program says is about any key.
    fn declare(&mut self, how: Declare, name: &str, ty: TermNumber, value: TermNumber) {
        let sides = [("forallE", ty), ("lam", value)];
        let [ty, value] = sides.map(|(kind, body)| self.for_any_key(kind, body));
        how(&mut self.to, name, ty, value);
    }

    /// What is written under no binder but the key's, as a function of it.
    fn for_any_key(&mut self, kind: Kind, body: TermNumber) -> TermNumber {
        let key = self.to.constant("Volute.Key", &[]);
        self.to.bind(Binder::Takes(kind, key), body)
    }

    /// What a name of the program is with the key.
    fn with_the_key(&mut self, name: &str) -> TermNumber {
        let key = self.variable(KEY);
        self.to.apply(name, &[], &[key])
    }

    fn lower(&mut self, term: &Term) -> TermNumber {
        match term {
            Term::Variable(..) => {
                let place = self.place(term).unwrap();
                self.variable(place)
            }
            Term::Global(id) => {
                let name = kernel_name(&self.program.definitions[id.0]);
                self.with_the_key(&name)
            }
            Term::Data(id, arguments) => {
                let name = kernel_name(&self.program.definitions[id.0]);
                self.applied(&name, &**arguments)
            }
            Term::Type => self.to.sort(Level::One),
            Term::Builtin(builtin) => {
                let name = match builtin {
                    core::Builtin::I32 => "Int32",
                    core::Builtin::Bool => "Bool",
                    core::Builtin::Text => "Volute.Text",
                    core::Builtin::Unit => "Unit",
                    core::Builtin::Io => "Volute.IO",
                };
                self.to.constant(name, &[])
            }
            Term::Unknown(_) => unreachable!("the elaborator solves each"),
            Term::Number(number, _) => self.to.int32(*number as i32),
            Term::Bool(value) => self.to.bool(*value),
            Term::Text(text) => self.to.text(text),
            Term::Unit => self.to.constant("Unit.unit", &[]),
            Term::Fn(first, taken, result) => self.under("forallE", *first, taken, result),
            Term::Same(sides) => {
                let sides = self.each(&**sides);
                self.to.apply("Eq", &[Level::One], &sides)
            }
            Term::Proof(proof) => self.proof(proof),
            Term::Lambda(first, taken, body) => self.under("lam", *first, taken, body),
            Term::Call(function, given) => self.call(function, given),
            Term::Let {
                variable,
                ty,
                value,
                body,
            } => self.closed(|it| {
                // A second name of a variable is that variable.
                let place = it.place(value).unwrap_or_else(|| {
                    let [ty, value] = [ty, value].map(|term| it.lower(term));
                    it.open(Binder::Let(ty, value))
                });
                it.with([(*variable, place)], body)
            }),
            Term::Run(result) => self.applied("Volute.Run", [&**result]),
            Term::Done { ty, value } => self.applied("Volute.Run.done", [&**ty, value]),
            Term::Then {
                variable,
                ty,
                result,
                step,
                rest,
            } => {
                let run = self.applied("Volute.Run.bind", [&**ty, result, step]);
                let rest = self.under("lam", *variable, slice::from_ref(&**ty), rest);
                self.to.call(run, &[rest])
            }
            Term::SomeRun(result) => self.applied("Volute.Run.mk", [&**result]),
            Term::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => match (self.settled(subject), &**of) {
                (Some(arm), _) => match &arms[arm.case] {
                    Some(own) => self.with((own.first..).zip(arm.fields), &own.body),
                    None => self.lower(rest.as_deref().unwrap()),
                },
                (None, Term::Builtin(_)) => self.if_else(subject, arms, result),
                (None, of) => self.match_on(of, subject, arms, rest.as_deref(), result),
            },
            Term::Make(of, case, fields) => {
                let fields = self.each(&**fields);
                self.case_of(of, *case, &fields)
            }
            Term::Field(id, subject, number) => {
                let subject = self.lower(subject);
                let ty = kernel_name(&self.program.definitions[id.0]);
                self.to.field(&ty, *number, subject)
            }
        }
    }

    /// The theorem's own proof, about what it is given here.
    fn proof(&mut self, Proof { theorem, arguments }: &Proof) -> TermNumber {
        self.closed(|it| {
            let mut places = Vec::new();
            for (ty, argument) in theorem.taken.iter().zip(arguments.iter()) {
                let place = it.place(argument).unwrap_or_else(|| {
                    let value = it.lower(argument);
                    let ty = it.written_at(&places, |it| it.lower(ty));
                    it.open(Binder::Let(ty, value))
                });
                places.push(place);
            }
            let key = (Rc::as_ptr(theorem), places.clone(), it.around.len());
            if let Some(number) = it.proofs.get(&key) {
                return *number;
            }
            let mut lines = BTreeMap::new();
            for (number, line) in &theorem.lines {
                let line = it.written_at(&places, |it| match line {
                    Line::Of(term) => it.lower(term),
                    Line::By(Reason::Opening, about) => it.opening(theorem, about),
                    Line::By(Reason::Base(name), about) => {
                        let given: Vec<TermNumber> = about.iter().map(|it| lines[it]).collect();
                        it.to.apply(&format!("Volute.{name}"), &[], &given)
                    }
                    Line::By(Reason::Case(id, case), about) => {
                        let name = kernel_name(&it.program.definitions[id.0]);
                        let theorem = it.with_the_key(&format!("{}.{case}", name_beside(&name)));
                        let given: Vec<TermNumber> = about.iter().map(|it| lines[it]).collect();
                        it.to.call(theorem, &given)
                    }
                });
                lines.insert(*number, line);
            }
            let (_, last) = lines.pop_last().unwrap();
            it.proofs.insert(key, last);
            last
        })
    }

    /// That a value is another, where both name nothing but the key: with the one that turns they compute to the same.
    fn opening(&mut self, theorem: &Theorem, about: &[usize]) -> TermNumber {
        let (around, within) = (self.around.split_off(1), self.within.take());
        let [ty, value, made] = [0, 1, 2].map(|it| match &theorem.lines[&about[it]] {
            Line::Of(term) => self.lower(term),
            Line::By(..) => unreachable!("it is about values"),
        });
        self.around.extend(around);
        self.within = within;
        let of_any = [ty, value, made].map(|it| self.for_any_key("lam", it));
        let master = self.to.constant("Volute.Key.master", &[]);
        let [ty, _, made] = of_any.map(|it| self.to.call(it, &[master]));
        let same = self.to.apply("Eq.refl", &[Level::One], &[ty, made]);
        let given = [&of_any[..], &[same, self.variable(KEY)]].concat();
        self.to.apply("Volute.by_opening", &[], &given)
    }

    /// What is written of a theorem, whose variables are at these places.
    fn written_at<T>(&mut self, places: &[usize], write: impl FnOnce(&mut Self) -> T) -> T {
        let own = places.iter().copied().enumerate().collect();
        let scope = mem::replace(&mut self.scope, own);
        let written = write(self);
        self.scope = scope;
        written
    }

    fn each<'t>(&mut self, terms: impl IntoIterator<Item = &'t Term>) -> Vec<TermNumber> {
        terms.into_iter().map(|term| self.lower(term)).collect()
    }

    /// A constant that is declared at no levels, applied to arguments of core.
    fn applied<'t>(&mut self, name: &str, given: impl IntoIterator<Item = &'t Term>) -> TermNumber {
        let given = self.each(given);
        self.to.apply(name, &[], &given)
    }

    /// In an arm of the recursor that a function is, a call of itself is what the recursor gave for the part. In the
    /// theorem about the case it is one of the variable that stands for the function.
    fn call(&mut self, function: &Term, given: &[Term]) -> TermNumber {
        let (function, given) = match self.within.clone() {
            Some((itself, arm)) if *function == Term::Global(itself.id) => {
                match arm.gave.get(&self.place(&given[itself.on]).unwrap()) {
                    Some(gave) => {
                        let others = itself.others().map(|number| &given[number]);
                        (self.variable(*gave), self.each(others))
                    }
                    None => (self.variable(ITSELF), self.each(given)),
                }
            }
            _ => (self.lower(function), self.each(given)),
        };
        self.to.call(function, &given)
    }

    fn case_of(&mut self, of: &Term, case: usize, fields: &[TermNumber]) -> TermNumber {
        let (id, arguments) = of.data();
        let name = kernel_name(&self.program.definitions[id.0]);
        let case = self.applied(&case_name(&name, &self.program.cases(id)[case]), arguments);
        self.to.call(case, fields)
    }

    fn if_else(&mut self, subject: &Term, arms: &[Option<core::Arm>], result: &Term) -> TermNumber {
        let level = match result {
            Term::Same(_) => Level::Zero,
            _ => Level::One,
        };
        let [subject, result] = [subject, result].map(|term| self.lower(term));
        let [no, yes] = [false, true].map(|outcome| {
            self.closed(|it| {
                let fact = it.to.fact(subject, outcome);
                let place = it.open(Binder::Takes("lam", fact));
                let arm = arms[outcome as usize].as_ref().unwrap();
                it.with([(arm.first, place)], &arm.body)
            })
        });
        let given = [result, subject, yes, no];
        self.to.apply("Volute.ite", &[level], &given)
    }

    fn match_on(
        &mut self,
        of: &Term,
        subject: &Term,
        arms: &[Option<core::Arm>],
        rest: Option<&Term>,
        result: &Term,
    ) -> TermNumber {
        self.closed(|it| {
            // What several cases take is written once, bound in front.
            let rest = rest.map(|rest| {
                let [ty, rest] = [result, rest].map(|term| it.lower(term));
                it.open(Binder::Let(ty, rest))
            });
            let gives = |it: &mut Self, _| it.lower(result);
            let body = |it: &mut Self, arm: &Arm| match &arms[arm.case] {
                Some(own) => it.with((own.first..).zip(arm.fields.clone()), &own.body),
                None => it.variable(rest.unwrap()),
            };
            let function = it.recursor(of, &gives, &body);
            let subject = it.lower(subject);
            it.to.call(function, &[subject])
        })
    }

    /// The arm that this is, where the subject is the parameter that is the arm's case, which is bound after all that
    /// the arm binds.
    fn settled(&self, subject: &Term) -> Option<Arm> {
        let (_, arm) = self.within.as_ref()?;
        let whole = arm.fields.end + arm.gave.len();
        (self.place(subject) == Some(whole)).then(|| arm.clone())
    }

    /// The function that has an arm for each case of a type. `gives` writes the type of what it gives for the value at a
    /// place. A recursor wants arms for the others of the type's group too, where this gives the one value of `PUnit`.
    fn recursor(
        &mut self,
        of: &Term,
        gives: &dyn Fn(&mut Self, usize) -> TermNumber,
        body: &dyn Fn(&mut Self, &Arm) -> TermNumber,
    ) -> TermNumber {
        let (id, arguments) = of.data();
        let members = members(self.program, group_of(self.program, id)).into_iter();
        let members: Vec<Term> = members.map(|it| it.with(0, arguments)).collect();
        let gives = |it: &mut Self, member: usize, place: usize| match members[member] == *of {
            true => gives(it, place),
            false => it.to.apply("PUnit", &[Level::One], &[]),
        };
        let mut given = self.each(arguments);
        for (number, member) in members.iter().enumerate() {
            given.push(self.closed(|it| {
                let subject = it.take_one("lam", member);
                gives(it, number, subject)
            }));
        }
        for (member, case) in self.cases(&members) {
            given.push(self.closed(|it| {
                let arm = it.arm("lam", &members, (member, case), &gives);
                match members[member] == *of {
                    true => body(it, &arm),
                    false => it.to.apply("PUnit.unit", &[Level::One], &[]),
                }
            }));
        }
        let name = kernel_name(&self.program.definitions[id.0]);
        self.to.apply(&format!("{name}.rec"), &[Level::One], &given)
    }

    /// The cases of the members in the order that a recursor takes their arms in, each by the number of its member and its
    /// own.
    fn cases(&self, members: &[Term]) -> Vec<(usize, usize)> {
        let count = |member: &Term| self.program.cases(member.data().0).len();
        let members = members.iter().enumerate();
        let cases = members.flat_map(|(number, it)| (0..count(it)).map(move |case| (number, case)));
        cases.collect()
    }

    /// Opens a binder for each field of a case, and then one for what is given for each that is a part: a value of a
    /// member. `gives` writes the type of that, for the member of this number and the field at this place.
    fn arm(
        &mut self,
        kind: Kind,
        members: &[Term],
        (member, case): (usize, usize),
        gives: &dyn Fn(&mut Self, usize, usize) -> TermNumber,
    ) -> Arm {
        let types = eval::fields(self.program, &members[member], case);
        let fields = self.take_fields(kind, &types);
        let gave = parts(members, fields.clone(), &types).into_iter();
        let gave = gave.map(|(part, member)| {
            let ty = gives(self, member, part);
            (part, self.open(Binder::Takes(kind, ty)))
        });
        Arm {
            case,
            gave: gave.collect(),
            fields,
        }
    }
}

/// The fields that are values of the members, by their places, each with the number of its member.
fn parts(members: &[Term], fields: Range<usize>, types: &[Term]) -> Vec<(usize, usize)> {
    let member = |ty: &Term| members.iter().position(|member| member == ty);
    let fields = fields.zip(types);
    fields
        .filter_map(|(place, ty)| Some((place, member(ty)?)))
        .collect()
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

//
// Variables and binders
//

impl Lowering<'_> {
    /// The place of a variable.
    fn place(&self, term: &Term) -> Option<usize> {
        match term {
            Term::Variable(number, _) => {
                let found = self.scope.iter().rfind(|(it, _)| it == number);
                found.map(|(_, place)| *place)
            }
            _ => None,
        }
    }

    fn variable(&mut self, place: usize) -> TermNumber {
        self.to.variable(self.around.len() - 1 - place)
    }

    fn variables(&mut self, places: impl IntoIterator<Item = usize>) -> Vec<TermNumber> {
        places.into_iter().map(|it| self.variable(it)).collect()
    }

    /// The same as `lower`, where these variables are at these places.
    fn with(
        &mut self,
        places: impl IntoIterator<Item = (usize, usize)>,
        term: &Term,
    ) -> TermNumber {
        self.closed(|it| {
            it.scope.extend(places);
            it.lower(term)
        })
    }

    /// The kernel's functions take one argument, so there is a binder for each parameter, the last innermost.
    fn under(&mut self, kind: Kind, first: usize, taken: &[Term], body: &Term) -> TermNumber {
        self.closed(|it| {
            it.take(kind, first, taken);
            it.lower(body)
        })
    }

    fn take(&mut self, kind: Kind, first: usize, taken: &[Term]) {
        for (number, ty) in (first..).zip(taken) {
            let place = self.take_one(kind, ty);
            self.scope.push((number, place));
        }
    }

    /// Their places. No name reaches them.
    fn take_fields(&mut self, kind: Kind, types: &[Term]) -> Range<usize> {
        let first = self.around.len();
        types.iter().for_each(|ty| {
            let _ = self.take_one(kind, ty);
        });
        first..self.around.len()
    }

    fn take_one(&mut self, kind: Kind, ty: &Term) -> usize {
        let ty = self.lower(ty);
        self.open(Binder::Takes(kind, ty))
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
// A function that calls itself on parts of a parameter is the recursor of that parameter's type. What the recursor
// gives is a function of the other parameters, since they may change from call to call. In the arm for a case the
// parameter is that case, a `match` on it is the arm that it has there, and a call of the function is what the recursor
// gave for the part
//

#[derive(Clone, Copy)]
struct Itself<'p> {
    id: core::Id,
    taken: &'p [Term],
    result: &'p Term,
    body: &'p Term,
    /// The number of the parameter that the function goes through, and its type.
    on: usize,
    of: &'p Term,
}

impl Itself<'_> {
    /// The parameters that may change from call to call.
    fn others(&self) -> impl Iterator<Item = usize> {
        let is_type = |number: &usize| self.taken[*number] == Term::Type;
        (0..self.taken.len()).filter(move |number| *number != self.on && !is_type(number))
    }
}

impl<'p> Lowering<'p> {
    /// The recursor, the function, which is that behind a lock, and for each case that it gives what its body does. It
    /// does so behind a lock because the recursor does, where both sides compute to the same.
    fn recursive(&mut self, itself: Itself<'p>) {
        let name = kernel_name(&self.program.definitions[itself.id.0]);
        let behind = name_beside(&name);
        let ty = self.under("forallE", 0, itself.taken, itself.result);
        let recursor = self.recursion(itself);
        self.declare(Export::define, &behind, ty, recursor);
        let (key, recursor) = (self.variable(KEY), self.with_the_key(&behind));
        // The type of a function that takes a type is of a higher universe.
        let takes_a_type = itself.taken.contains(&Term::Type);
        let level = [[Level::One], [Level::Two]][takes_a_type as usize];
        let value = (self.to).apply("Volute.locked", &level, &[ty, key, recursor]);
        self.declare(Export::define, &name, ty, value);
        let own = (0..itself.taken.len()).map(|number| Term::Variable(number, "".into()));
        let call = Term::Call(Term::Global(itself.id).into(), own.collect());
        for case in 0..self.program.cases(itself.of.data().0).len() {
            let mut of_any = |kind, equality, terms: &[&Term]| {
                self.closed(|it| {
                    let _ = it.open(Binder::Takes("lam", ty));
                    let arm = it.take_at(kind, itself, case);
                    let given = it.in_the_arm((itself, arm), terms);
                    it.to.apply(equality, &[Level::One], &given)
                })
            };
            let is_so = of_any("forallE", "Eq", &[itself.result, &call, itself.body]);
            let same = of_any("lam", "Eq.refl", &[itself.result, &call]);
            let same = self.to.call(same, &[recursor]);
            let given = [ty, key, recursor, is_so, same];
            let proof = self.to.apply("Volute.unlocked", &level, &given);
            let function = self.with_the_key(&name);
            let statement = self.to.call(is_so, &[function]);
            self.declare(Export::prove, &format!("{behind}.{case}"), statement, proof);
        }
    }

    fn recursion(&mut self, itself: Itself<'p>) -> TermNumber {
        self.closed(|it| {
            it.take("lam", 0, itself.taken);
            let gives = |it: &mut Self, whole| {
                it.closed(|it| {
                    it.take_anew("forallE", itself, whole);
                    it.lower(itself.result)
                })
            };
            let function = it.recursor(itself.of, &gives, &|it, arm| {
                let whole = it.take_the_case(itself, arm);
                it.take_anew("lam", itself, whole);
                it.in_the_arm((itself, arm.clone()), &[itself.body])[0]
            });
            let given = iter::once(itself.on).chain(itself.others());
            let given = it.variables(given.map(|number| PARAMETERS + number));
            it.to.call(function, &given)
        })
    }

    /// Terms where a call of the function and a `match` on the parameter are what they are in the arm for a case. A
    /// proof that names the function is another there.
    fn in_the_arm(&mut self, arm: (Itself<'p>, Arm), terms: &[&Term]) -> Vec<TermNumber> {
        self.within = Some(arm);
        let proofs = mem::take(&mut self.proofs);
        let written = self.each(terms.iter().copied());
        (self.within, self.proofs) = (None, proofs);
        written
    }

    /// Takes the parameters, and for the one that the function goes through the fields of a case, which it is.
    fn take_at(&mut self, kind: Kind, itself: Itself<'p>, case: usize) -> Arm {
        self.take(kind, 0, &itself.taken[..itself.on]);
        let types = eval::fields(self.program, itself.of, case);
        let (fields, gave) = (self.take_fields(kind, &types), HashMap::new());
        let arm = Arm { case, fields, gave };
        let whole = self.take_the_case(itself, &arm);
        self.scope.push((itself.on, whole));
        self.take(kind, itself.on + 1, &itself.taken[itself.on + 1..]);
        arm
    }

    fn take_the_case(&mut self, itself: Itself<'p>, arm: &Arm) -> usize {
        let fields = self.variables(arm.fields.clone());
        let ty = self.lower(itself.of);
        let made = self.case_of(itself.of, arm.case, &fields);
        self.open(Binder::Let(ty, made))
    }

    /// Takes the parameters again, where the one that the function goes through is the variable at `whole`. Those that
    /// may change from call to call have binders of their own.
    fn take_anew(&mut self, kind: Kind, itself: Itself<'p>, whole: usize) {
        for (number, ty) in itself.taken.iter().enumerate() {
            let place = match ty {
                _ if number == itself.on => whole,
                Term::Type => PARAMETERS + number,
                ty => self.take_one(kind, ty),
            };
            self.scope.push((number, place));
        }
    }
}

//
// Types. Each is declared with its *recursor*, the one function on it that the kernel knows how to compute, and all others
// are made of it. It takes an arm for each case, and an arm takes the case's fields and what the recursor gives for each
// part: a field that is itself a value of the type. Types that hold each other share their arms. So do the containers that
// hold them, as `List` in `children: List(Tree)`. All these are the *members* of a group
//

/// The types of a group at their own parameters, and then those of each container that a field applies to one, also a field
/// of such a container. The kernel adds all the types of a container at once, in the order that they are declared in.
fn members(program: &core::Program, group: &[core::Id]) -> Vec<Term> {
    let What::Data { parameters, .. } = program.what(group[0]) else {
        unreachable!("this is a group of types")
    };
    let own = (0..parameters.len()).map(|number| Term::Variable(number, "".into()));
    let own: Rc<[Term]> = own.collect();
    let of_the_group = |it: &Term| matches!(it, Term::Data(id, _) if group.contains(id));
    let mut members: Vec<Term> = Vec::new();
    members.extend(group.iter().map(|id| Term::Data(*id, own.clone())));
    let mut next = 0;
    while next < members.len() {
        for ty in held(program, &members[next]) {
            if let Term::Data(id, arguments) = &ty
                && !members.contains(&ty)
                && arguments.iter().any(|it| it.any(&of_the_group))
            {
                let container = group_of(program, *id).iter();
                members.extend(container.map(|id| Term::Data(*id, arguments.clone())));
            }
        }
        next += 1;
    }
    members
}

/// The types of all that a value of this one may hold.
fn held(program: &core::Program, of: &Term) -> Vec<Term> {
    let cases = 0..program.cases(of.data().0).len();
    let fields = cases.flat_map(|case| eval::fields(program, of, case));
    fields.collect()
}

fn group_of(program: &core::Program, id: core::Id) -> &[core::Id] {
    let mut groups = program.groups.iter();
    groups.find(|group| group.contains(&id)).unwrap()
}

/// What every recursor of a group takes before its subject, by the places.
struct Taken {
    /// The parameters, then for each member its motive, the type of what is given for a value of it, and then the arms.
    all: Range<usize>,
    motives: Range<usize>,
    arms: Range<usize>,
}

impl Lowering<'_> {
    /// The kernel makes the recursors too, and compares.
    fn types(&mut self, group: &[core::Id], parameters: &[Term]) {
        let members = members(self.program, group);
        let types = members[..group.len()].iter();
        let types = types.map(|ty| self.data(ty, parameters)).collect();
        let first = kernel_name(&self.program.definitions[group[0].0]);
        let names = members.iter().enumerate().map(|(number, member)| {
            match number.checked_sub(group.len()) {
                Some(container) => format!("{first}.rec_{}", container + 1),
                None => format!(
                    "{}.rec",
                    kernel_name(&self.program.definitions[member.data().0.0])
                ),
            }
        });
        let names: Vec<String> = names.collect();
        let recursors = (0..members.len())
            .map(|number| self.recursor_of(number, &members, &names, parameters))
            .collect();
        let is_recursive = members.iter().any(|it| {
            let held = held(self.program, it);
            held.iter().any(|ty| members.contains(ty))
        });
        self.to.types(&Types {
            parameters: parameters.len(),
            types,
            recursors,
            is_recursive,
        });
    }

    fn data(&mut self, of: &Term, parameters: &[Term]) -> Type {
        let program = self.program;
        let id = of.data().0;
        let name = kernel_name(&program.definitions[id.0]);
        let cases = program.cases(id).iter().enumerate();
        let cases = cases.map(|(number, case)| {
            let fields = eval::fields(program, of, number);
            let ty = self.closed(|it| {
                it.take("forallE", 0, parameters);
                let _ = it.take_fields("forallE", &fields);
                it.lower(of)
            });
            (case_name(&name, case), fields.len(), ty)
        });
        Type {
            cases: cases.collect(),
            ty: self.under("forallE", 0, parameters, &Term::Type),
            name,
        }
    }

    fn recursor_of(
        &mut self,
        number: usize,
        members: &[Term],
        names: &[String],
        parameters: &[Term],
    ) -> Recursor {
        let (program, member) = (self.program, &members[number]);
        let ty = self.closed(|it| {
            let motives = it.take_members("forallE", members, parameters).motives;
            let subject = it.take_one("forallE", member);
            it.given_to(motives.start + number, [subject])
        });
        let id = member.data().0;
        let name = kernel_name(&program.definitions[id.0]);
        let cases = self.cases(members).into_iter().enumerate();
        let own = cases.filter(|(_, (member, _))| *member == number);
        let rules = own.map(|(arm, (_, case))| {
            let types = eval::fields(program, member, case);
            let value = self.closed(|it| {
                let taken = it.take_members("lam", members, parameters);
                let fields = it.take_fields("lam", &types);
                let mut given = it.variables(fields.clone());
                for (part, member) in parts(members, fields, &types) {
                    let recursor = it.to.constant(&names[member], &[Level::Parameter]);
                    let own = it.variables(taken.all.clone().chain([part]));
                    given.push(it.to.call(recursor, &own));
                }
                let arm = it.variable(taken.arms.start + arm);
                it.to.call(arm, &given)
            });
            (
                case_name(&name, &program.cases(id)[case]),
                types.len(),
                value,
            )
        });
        Recursor {
            rules: rules.collect(),
            name: names[number].clone(),
            ty,
        }
    }

    fn take_members(&mut self, kind: Kind, members: &[Term], parameters: &[Term]) -> Taken {
        let first = self.around.len();
        self.take(kind, 0, parameters);
        let motives = self.around.len();
        for member in members {
            let motive = self.closed(|it| {
                let _ = it.take_one("forallE", member);
                it.to.sort(Level::Parameter)
            });
            let _ = self.open(Binder::Takes(kind, motive));
        }
        let arms = self.around.len();
        let gives = |it: &mut Self, member, part| it.given_to(motives + member, [part]);
        for (member, case) in self.cases(members) {
            let arm = self.closed(|it| {
                let arm = it.arm("forallE", members, (member, case), &gives);
                let fields = it.variables(arm.fields);
                let made = it.case_of(&members[member], case, &fields);
                let motive = it.variable(motives + member);
                it.to.call(motive, &[made])
            });
            let _ = self.open(Binder::Takes(kind, arm));
        }
        Taken {
            all: first..self.around.len(),
            motives: motives..arms,
            arms: arms..self.around.len(),
        }
    }

    /// The variable at a place, applied to those at others.
    fn given_to(&mut self, function: usize, given: impl IntoIterator<Item = usize>) -> TermNumber {
        let (function, given) = (self.variable(function), self.variables(given));
        self.to.call(function, &given)
    }
}
