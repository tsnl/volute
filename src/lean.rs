use std::collections::HashMap;

use num_bigint::BigUint;
use serde_json::{Value, json};

use crate::core::{self, Definition, Definitions, Proof, What};
use crate::primitives::PRIMITIVES;
use crate::recursor::{self, Case, Data, Level, Recursor, Recursors, Rule, recursors};

//
// Public API
//

/// What every export starts from: Lean's own declarations, and ours of `base/Volute.lean`.
pub const BASE: &str = include_str!("../base/base.ndjson");

/// The program's declarations in Lean's export format, as the lines that follow the base.
pub fn export(program: &core::Program) -> String {
    let mut export = Export::after(BASE);
    let mut declared: Vec<Vec<Data>> = Vec::new();
    for group in &program.groups {
        let types = data(program, group);
        match types.is_empty() {
            true => export.values(program, group),
            false => {
                export.types(&types, &declared);
                declared.push(types);
            }
        }
    }
    export.lines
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

//
// Core as kernel terms. A binder of core is one binder there, so an index stays as it is
//

/// A module's name is a single part of it, as `user/geo/shapes` is, so nothing of one module is ever under a name of
/// another. No name of the base begins with such a part.
fn kernel_name(Definition { module, name, .. }: &Definition) -> String {
    format!("{module}.{name}")
}

// What the compiler adds to a binding is under a number, since no name in a source is one.

/// The body of a function that reaches itself is a declaration apart.
fn body_name(definition: &Definition) -> String {
    format!("{}.1", kernel_name(definition))
}

/// `name` is the kernel's name of the type.
fn case_name(name: &str, case: &core::Case) -> String {
    format!("{name}.0.{}", case.name)
}

fn match_name(name: &str) -> String {
    format!("{name}.1")
}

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
    let own = |before| move |index| recursor::Term::Bound(index + before);
    let fields = fields.map(|(before, field)| type_at(program, &field.ty, &own(before)));
    let taken: Vec<recursor::Term> = parameters.iter().cloned().chain(fields).collect();
    let own = (0..parameters.len()).map(|index| recursor::Term::Bound(taken.len() - 1 - index));
    let own: Vec<recursor::Term> = own.collect();
    Case {
        name: case_name(name, case),
        ty: recursor::function(&taken, recursor::call(&recursor::constant(name), &own)),
    }
}

fn type_of(program: &core::Program, ty: &core::Term) -> recursor::Term {
    type_at(program, ty, &recursor::Term::Bound)
}

/// A type where it stands under other binders than it was made under. `variable` says what one of its own is there.
fn type_at(
    program: &core::Program,
    ty: &core::Term,
    variable: &dyn Fn(usize) -> recursor::Term,
) -> recursor::Term {
    let constant = |id: &core::Id| recursor::constant(&kernel_name(&program.definitions[id.0]));
    match ty {
        core::Term::Type => recursor::Term::Sort(Level::One),
        core::Term::Builtin(builtin) => recursor::constant(match builtin {
            core::Builtin::I32 => "Int32",
            core::Builtin::Bool => "Bool",
            core::Builtin::Text => "Volute.Text",
            core::Builtin::Unit => "Unit",
            core::Builtin::Io => "Volute.IO",
        }),
        core::Term::Local(index) => variable(*index),
        core::Term::Global(id) => constant(id),
        core::Term::Call(of, held) if program.is_box(of.global()) => {
            type_at(program, &held[0], variable)
        }
        core::Term::Call(function, arguments) => {
            let arguments = arguments.iter().map(|it| type_at(program, it, variable));
            recursor::call(
                &constant(&function.global()),
                &arguments.collect::<Vec<_>>(),
            )
        }
        core::Term::Fn(taken, result) => {
            let at = |before, ty| {
                let variable = |index: usize| recursor::under(&variable(index - before), before);
                type_at(program, ty, &variable)
            };
            let types = taken.iter().enumerate().map(|(before, ty)| at(before, ty));
            recursor::function(&types.collect::<Vec<_>>(), at(taken.len(), result))
        }
        _ => unreachable!("this is not a type"),
    }
}

/// The type of each field of a case, for a type at its arguments, under `before` more binders and the fields before it.
fn field_types(
    program: &core::Program,
    (id, arguments): (core::Id, &[core::Term]),
    case: usize,
    before: usize,
) -> Vec<recursor::Term> {
    let fields = program.cases(id)[case].fields.iter().enumerate();
    let types = fields.map(|(number, field)| {
        let outside = |index| recursor::Term::Bound(index + before + number);
        let argument = |index| type_at(program, &arguments[arguments.len() - 1 - index], &outside);
        type_at(program, &field.ty, &argument)
    });
    types.collect()
}

/// The struct or the enum that a type is, and its arguments.
fn head(of: &core::Term) -> (core::Id, &[core::Term]) {
    match of {
        core::Term::Global(id) => (*id, &[]),
        core::Term::Call(function, arguments) => (function.global(), arguments),
        _ => unreachable!("only a struct and an enum have cases"),
    }
}

impl Export {
    fn values(&mut self, program: &core::Program, group: &[core::Id]) {
        let definitions = || group.iter().map(|id| &program.definitions[id.0]);
        for definition in definitions() {
            if let What::Extern { ty, witness, .. }
            | What::Value {
                ty,
                witness: Some(witness),
                ..
            } = &definition.what
            {
                self.hide(program, &kernel_name(definition), ty, witness);
            }
        }
        for definition in definitions() {
            if let What::Primitive { ty, row } = &definition.what {
                let ty = self.lower(program, ty);
                let value = self.constant(PRIMITIVES[*row].kernel, &[]);
                self.define(&kernel_name(definition), &[], ty, value);
            }
            if let What::Value { ty, value, witness } = &definition.what {
                let name = match witness {
                    Some(_) => body_name(definition),
                    None => kernel_name(definition),
                };
                let [ty, value] = [ty, value].map(|term| self.lower(program, term));
                self.define(&name, &[], ty, value);
            }
        }
    }

    /// Declares a function that reaches itself, or one of the host's, as a constant of which the kernel knows the type
    /// and nothing more. The witness is there to show that the type has a value.
    fn hide(&mut self, program: &core::Program, name: &str, ty: &core::Term, witness: &core::Term) {
        let core::Term::Fn(parameters, _) = ty else {
            unreachable!("a constant does not reach itself")
        };
        let ty = self.lower(program, ty);
        let value = self.under(program, "lam", parameters, witness);
        let mut opaque = self.declaration(name, &[], ty, value);
        opaque["isUnsafe"] = json!(false);
        self.write(json!({"opaque": opaque}));
    }

    fn lower(&mut self, program: &core::Program, term: &core::Term) -> TermNumber {
        match term {
            core::Term::Local(index) => self.term(json!({"bvar": index})),
            core::Term::Global(id) => self.constant(&kernel_name(&program.definitions[id.0]), &[]),
            core::Term::Type | core::Term::Builtin(_) => self.tree(&type_of(program, term)),
            core::Term::Unknown { .. } => unreachable!("the elaborator solves each"),
            core::Term::Number(number, _) => self.int32(*number as i32),
            core::Term::Bool(value) => self.bool(*value),
            core::Term::Text(text) => self.text(text),
            core::Term::Unit => self.constant("Unit.unit", &[]),
            core::Term::Fn(parameters, result) => {
                self.under(program, "forallE", parameters, result)
            }
            core::Term::Fact(test, outcome) => {
                let test = self.lower(program, test);
                self.fact(test, *outcome)
            }
            core::Term::Proof(Proof { theorem, arguments }) => {
                self.applied(program, theorem, &all(arguments))
            }
            core::Term::Lambda(parameters, body) => self.under(program, "lam", parameters, body),
            core::Term::Call(of, held) if matches!(**of, core::Term::Global(id) if program.is_box(id)) => {
                self.lower(program, &held[0])
            }
            core::Term::Call(function, arguments) => {
                let function = self.lower(program, function);
                let arguments = arguments.iter().map(|it| self.lower(program, it));
                let arguments: Vec<TermNumber> = arguments.collect();
                self.call(function, &arguments)
            }
            core::Term::Let { ty, value, body } => {
                let [ty, value, body] = [ty, value, body].map(|term| self.lower(program, term));
                self.term(json!({"letE": {
                    "body": body, "name": ANONYMOUS, "nondep": false, "type": ty, "value": value,
                }}))
            }
            core::Term::Run(result) => self.applied(program, "Volute.Run", &[result]),
            core::Term::Done { ty, value } => {
                self.applied(program, "Volute.Run.done", &[ty, value])
            }
            core::Term::Then {
                ty,
                result,
                step,
                rest,
            } => {
                let run = self.applied(program, "Volute.Run.bind", &[ty, result, step]);
                let rest = self.under(program, "lam", [&**ty], rest);
                self.term(json!({"app": {"fn": run, "arg": rest}}))
            }
            core::Term::SomeRun(result) => self.applied(program, "Volute.Run.mk", &[result]),
            core::Term::Match {
                subject,
                of,
                arms,
                rest,
                result,
            } => {
                let subject = self.lower(program, subject);
                match **of {
                    core::Term::Builtin(_) => self.if_else(program, subject, arms, result),
                    _ => self.match_on(program, of, subject, arms, rest.as_deref(), result),
                }
            }
            core::Term::Make(of, case, fields) => {
                let (id, arguments) = head(of);
                let name = kernel_name(&program.definitions[id.0]);
                let case = case_name(&name, &program.cases(id)[*case]);
                self.applied(program, &case, &[all(arguments), all(fields)].concat())
            }
            core::Term::Field(id, subject, number) => {
                let subject = self.lower(program, subject);
                let ty = self.name(&kernel_name(&program.definitions[id.0]));
                self.term(json!({"proj": {"idx": number, "struct": subject, "typeName": ty}}))
            }
        }
    }

    /// A constant that is declared at no levels, applied to arguments of core.
    fn applied(
        &mut self,
        program: &core::Program,
        name: &str,
        arguments: &[&core::Term],
    ) -> TermNumber {
        let arguments = arguments.iter();
        let arguments = arguments.map(|it| self.lower(program, it));
        let arguments: Vec<TermNumber> = arguments.collect();
        self.apply(name, &[], &arguments)
    }

    fn if_else(
        &mut self,
        program: &core::Program,
        subject: TermNumber,
        arms: &[Option<core::Term>],
        result: &core::Term,
    ) -> TermNumber {
        let result = self.lower(program, result);
        let [no, yes] = [false, true].map(|outcome| {
            let arm = self.lower(program, arms[outcome as usize].as_ref().unwrap());
            let fact = self.fact(subject, outcome);
            self.bind("lam", fact, arm)
        });
        self.apply("Volute.ite", &[Level::One], &[result, subject, yes, no])
    }

    /// The type's own `match` takes an arm for each case, so `rest` is made one that ignores the fields.
    fn match_on(
        &mut self,
        program: &core::Program,
        of: &core::Term,
        subject: TermNumber,
        arms: &[Option<core::Term>],
        rest: Option<&core::Term>,
        result: &core::Term,
    ) -> TermNumber {
        let (id, arguments) = head(of);
        let rest = rest.map(|rest| self.lower(program, rest));
        let types = arguments.iter().chain([result]);
        let mut given: Vec<TermNumber> = types.map(|ty| self.lower(program, ty)).collect();
        for (case, arm) in arms.iter().enumerate() {
            let fields = |before| field_types(program, (id, arguments), case, before);
            given.push(match arm {
                Some(arm) => {
                    let arm = self.lower(program, arm);
                    self.function_of(&fields(0), arm)
                }
                None => {
                    let first = self.term(json!({"bvar": fields(1).len()}));
                    let ignoring = self.function_of(&fields(1), first);
                    let result = self.lower(program, result);
                    let ignoring = self.bind("lam", result, ignoring);
                    self.term(json!({"app": {"fn": ignoring, "arg": rest.unwrap()}}))
                }
            });
        }
        given.push(subject);
        let name = kernel_name(&program.definitions[id.0]);
        self.apply(&match_name(&name), &[Level::One], &given)
    }

    fn function_of(&mut self, fields: &[recursor::Term], body: TermNumber) -> TermNumber {
        fields.iter().rfold(body, |body, ty| {
            let ty = self.tree(ty);
            self.bind("lam", ty, body)
        })
    }

    /// The kernel's functions take one argument, so there is a binder for each parameter, the last innermost. The type
    /// of each is a term under those before it.
    fn under<'t>(
        &mut self,
        program: &core::Program,
        binder: &str,
        parameters: impl IntoIterator<Item = &'t core::Term, IntoIter: DoubleEndedIterator>,
        body: &core::Term,
    ) -> TermNumber {
        let body = self.lower(program, body);
        parameters.into_iter().rfold(body, |body, ty| {
            let ty = self.lower(program, ty);
            self.bind(binder, ty, body)
        })
    }

    /// The type of the proofs that `test` came out as `outcome`.
    fn fact(&mut self, test: TermNumber, outcome: bool) -> TermNumber {
        let (bool, outcome) = (self.constant("Bool", &[]), self.bool(outcome));
        self.apply("Eq", &[Level::One], &[bool, test, outcome])
    }

    fn bind(&mut self, binder: &str, ty: TermNumber, body: TermNumber) -> TermNumber {
        self.term(json!({binder: {
            "binderInfo": "default", "body": body, "name": ANONYMOUS, "type": ty,
        }}))
    }

    fn bool(&mut self, value: bool) -> TermNumber {
        self.constant(if value { "Bool.true" } else { "Bool.false" }, &[])
    }

    fn int32(&mut self, number: i32) -> TermNumber {
        let bits = self.natural(&(number as u32).into());
        self.apply("Int32.ofNat", &[], &[bits])
    }

    /// Its bytes are the digits of one number, so that a long text is no deeper a term than a short one.
    fn text(&mut self, text: &str) -> TermNumber {
        let length = self.natural(&text.len().into());
        let length = self.apply("UInt64.ofNat", &[], &[length]);
        let digits = self.natural(&BigUint::from_bytes_le(text.as_bytes()));
        let bytes = self.apply("Volute.Span.bytes", &[], &[length, digits]);
        self.apply("Volute.Text.mk", &[], &[bytes])
    }

    fn natural(&mut self, number: &BigUint) -> TermNumber {
        self.term(json!({"natVal": number.to_string()}))
    }
}

fn all(terms: &[core::Term]) -> Vec<&core::Term> {
    terms.iter().collect()
}

//
// Types: a declaration is the types of a group, their cases, and their recursors, which the kernel makes too and
// compares. After it comes the function for each type that a `match` on it calls
//

impl Export {
    fn types(&mut self, group: &[Data], containers: &[Vec<Data>]) {
        let made = recursors(group, containers);
        let own = || group.iter().zip(&made.recursors);
        let all: Vec<u64> = group.iter().map(|data| self.name(&data.name)).collect();
        let types: Vec<Value> = group
            .iter()
            .map(|data| self.type_line(data, &all, &made))
            .collect();
        let cases: Vec<Value> = own()
            .flat_map(|(data, recursor)| self.case_lines(data, recursor, made.parameters))
            .collect();
        let recursors: Vec<Value> = made
            .recursors
            .iter()
            .map(|recursor| self.recursor_line(recursor, &all, &made))
            .collect();
        self.write(json!({"inductive": {"ctors": cases, "recs": recursors, "types": types}}));
        for (data, made) in group.iter().zip(&made.matches) {
            let level = self.name(LEVEL_PARAMETER);
            let [ty, value] = [&made.ty, &made.value].map(|term| self.tree(term));
            self.define(&match_name(&data.name), &[level], ty, value);
        }
    }

    fn type_line(&mut self, data: &Data, all: &[u64], made: &Recursors) -> Value {
        let cases = data.cases.iter();
        let cases: Vec<u64> = cases.map(|case| self.name(&case.name)).collect();
        json!({
            "all": all, "ctors": cases, "isRec": made.is_recursive, "isReflexive": false, "isUnsafe": false,
            "levelParams": [], "name": self.name(&data.name), "numIndices": 0,
            "numNested": made.recursors.len() - all.len(), "numParams": made.parameters, "type": self.tree(&data.ty),
        })
    }

    fn case_lines(&mut self, data: &Data, recursor: &Recursor, parameters: usize) -> Vec<Value> {
        let cases = data.cases.iter().zip(&recursor.rules).enumerate();
        let line = |(number, (case, rule)): (usize, (&Case, &Rule))| {
            json!({
                "cidx": number, "induct": self.name(&data.name), "isUnsafe": false, "levelParams": [],
                "name": self.name(&case.name), "numFields": rule.fields, "numParams": parameters,
                "type": self.tree(&case.ty),
            })
        };
        cases.map(line).collect()
    }

    fn recursor_line(&mut self, recursor: &Recursor, all: &[u64], made: &Recursors) -> Value {
        let rule = |rule: &Rule| {
            let (case, value) = (self.name(&rule.case), self.tree(&rule.value));
            json!({"ctor": case, "nfields": rule.fields, "rhs": value})
        };
        let rules: Vec<Value> = recursor.rules.iter().map(rule).collect();
        let arms: usize = made.recursors.iter().map(|it| it.rules.len()).sum();
        json!({
            "all": all, "isUnsafe": false, "k": false, "levelParams": [self.name(LEVEL_PARAMETER)],
            "name": self.name(&recursor.name), "numIndices": 0, "numMinors": arms,
            "numMotives": made.recursors.len(), "numParams": made.parameters, "rules": rules,
            "type": self.tree(&recursor.ty),
        })
    }

    fn tree(&mut self, term: &recursor::Term) -> TermNumber {
        match term {
            recursor::Term::Bound(index) => self.term(json!({"bvar": index})),
            recursor::Term::Variable(..) => unreachable!("a variable is outside its binder"),
            recursor::Term::Sort(level) => {
                let level = self.level(*level);
                self.term(json!({"sort": level}))
            }
            recursor::Term::Constant(name, levels) => self.constant(name, levels),
            recursor::Term::Call(function, argument) => {
                let [function, argument] = [function, argument].map(|term| self.tree(term));
                self.term(json!({"app": {"fn": function, "arg": argument}}))
            }
            recursor::Term::Lambda(ty, body) => {
                let [ty, body] = [ty, body].map(|term| self.tree(term));
                self.bind("lam", ty, body)
            }
            recursor::Term::Pi(ty, body) => {
                let [ty, body] = [ty, body].map(|term| self.tree(term));
                self.bind("forallE", ty, body)
            }
        }
    }
}

//
// The export format, version 3.1: a line gives a name, a level or a term its number, or declares something by
// those numbers
//

type TermNumber = u64;

/// The kernel ignores the names of variables, so none is given one.
const ANONYMOUS: u64 = 0;

const LEVEL_PARAMETER: &str = "u";

struct Export {
    numbers: HashMap<String, u64>,
    next: HashMap<&'static str, u64>,
    height: u64,
    lines: String,
}

impl Export {
    fn after(lines: &str) -> Export {
        let mut export = Export {
            numbers: HashMap::new(),
            next: HashMap::new(),
            height: 0,
            lines: String::new(),
        };
        for line in lines.lines() {
            export.remember(serde_json::from_str(line).unwrap());
        }
        export
    }

    fn remember(&mut self, mut line: Value) {
        for table in [NAME, LEVEL, TERM] {
            if let Some(number) = line.as_object_mut().unwrap().remove(table) {
                let number = number.as_u64().unwrap();
                self.numbers.insert(line.to_string(), number);
                self.next.insert(table, number + 1);
            }
        }
        let height = line["def"]["hints"]["regular"].as_u64();
        self.height = self.height.max(height.unwrap_or(0));
    }

    /// Of two definitions, the kernel unfolds the higher first. One is always higher than those it uses.
    fn define(&mut self, name: &str, levels: &[u64], ty: TermNumber, value: TermNumber) {
        self.height += 1;
        let mut definition = self.declaration(name, levels, ty, value);
        definition["hints"] = json!({"regular": self.height});
        definition["safety"] = json!("safe");
        self.write(json!({"def": definition}));
    }

    fn prove(&mut self, name: &str, statement: TermNumber, proof: TermNumber) {
        let theorem = self.declaration(name, &[], statement, proof);
        self.write(json!({"thm": theorem}));
    }

    fn declaration(
        &mut self,
        name: &str,
        levels: &[u64],
        ty: TermNumber,
        value: TermNumber,
    ) -> Value {
        let name = self.name(name);
        json!({"all": [name], "levelParams": levels, "name": name, "type": ty, "value": value})
    }

    fn name(&mut self, name: &str) -> u64 {
        name.split('.').fold(0, |prefix, part| {
            let node = match part.parse::<u64>() {
                Ok(number) => json!({"num": {"i": number, "pre": prefix}}),
                Err(_) => json!({"str": {"pre": prefix, "str": part}}),
            };
            self.number(NAME, node)
        })
    }

    fn level(&mut self, level: Level) -> u64 {
        let node = match level {
            Level::One => json!({"succ": 0}),
            Level::Parameter => json!({"param": self.name(LEVEL_PARAMETER)}),
        };
        self.number(LEVEL, node)
    }

    /// A constant applied to arguments.
    fn apply(&mut self, name: &str, levels: &[Level], arguments: &[TermNumber]) -> TermNumber {
        let function = self.constant(name, levels);
        self.call(function, arguments)
    }

    fn call(&mut self, function: TermNumber, arguments: &[TermNumber]) -> TermNumber {
        arguments.iter().fold(function, |function, argument| {
            self.term(json!({"app": {"fn": function, "arg": argument}}))
        })
    }

    /// A declared name, at the universe levels it is used at.
    fn constant(&mut self, name: &str, levels: &[Level]) -> TermNumber {
        let levels: Vec<u64> = levels.iter().map(|level| self.level(*level)).collect();
        let name = self.name(name);
        self.term(json!({"const": {"name": name, "us": levels}}))
    }

    fn term(&mut self, node: Value) -> TermNumber {
        self.number(TERM, node)
    }

    /// nanoda ends the process when a node is written twice, so a node keeps the number it was first given.
    fn number(&mut self, table: &'static str, mut node: Value) -> u64 {
        if let Some(number) = self.numbers.get(&node.to_string()) {
            return *number;
        }
        let number = self.next[table];
        node[table] = json!(number);
        self.write(node.clone());
        self.remember(node);
        number
    }

    fn write(&mut self, line: Value) {
        self.lines += &format!("{line}\n");
    }
}

/// The key of a line that adds to each of the three tables.
const NAME: &str = "in";
const LEVEL: &str = "il";
const TERM: &str = "ie";
