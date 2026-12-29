use std::collections::HashMap;

use serde_json::{Value, json};

use crate::core::{self, What};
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
    for group in &program.groups {
        let structs = structs(program, group);
        match structs.is_empty() {
            true => export.values(program, group),
            false => export.types(&structs, &[]),
        }
    }
    export.lines
}

/// The declaration of a group of types, as the lines that follow a program's.
pub fn types(program: &str, group: &[Data], containers: &[Data]) -> String {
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
    let main = export.constant(&kernel_name("main"), &[]);
    let statement = export.apply("Eq", &[Level::One], &[int32, main, result]);
    let proof = export.apply("Eq.refl", &[Level::One], &[int32, result]);
    export.prove(&kernel_name("main.result"), statement, proof);
    export.lines
}

//
// Core as kernel terms. A binder of core is one binder there, so an index stays as it is
//

/// Everything of a program is under `user`, which the base never uses.
fn kernel_name(name: &str) -> String {
    format!("user.{name}")
}

// What the compiler adds to a binding is under a number, since no name in a source is one.

/// The body of a function that reaches itself is a declaration apart.
fn body_name(name: &str) -> String {
    format!("{}.1", kernel_name(name))
}

/// The one case of a struct, whose arguments are its fields.
fn constructor_name(name: &str) -> String {
    format!("{}.0", kernel_name(name))
}

/// The kernel's name of a type that has no parameters.
fn type_name(program: &core::Program, ty: &core::Term) -> String {
    match ty {
        core::Term::Builtin(core::Builtin::I32) => "Int32".to_string(),
        core::Term::Builtin(core::Builtin::Bool) => "Bool".to_string(),
        core::Term::Global(id) => kernel_name(&program.definitions[id.0].name),
        _ => unreachable!("this is not a type"),
    }
}

/// The structs of a group, where it is not one of values.
fn structs(program: &core::Program, group: &core::Group) -> Vec<Data> {
    let members = group.members.iter().map(|id| &program.definitions[id.0]);
    let structs = members.filter_map(|definition| match &definition.what {
        What::Struct { fields, .. } => Some(structure(program, &definition.name, fields)),
        What::Value { .. } => None,
    });
    structs.collect()
}

fn structure(program: &core::Program, name: &str, fields: &[core::Field]) -> Data {
    let ty = recursor::constant(&kernel_name(name));
    let types = fields.iter().map(|field| type_name(program, &field.ty));
    let types: Vec<recursor::Term> = types.map(|name| recursor::constant(&name)).collect();
    Data {
        name: kernel_name(name),
        ty: recursor::Term::Sort(Level::One),
        cases: vec![Case {
            name: constructor_name(name),
            ty: recursor::function(&types, ty),
        }],
    }
}

/// A value of the type, which shows that there is one. A struct that holds itself has none, and `layout` refuses it.
fn witness(program: &core::Program, ty: &core::Term) -> core::Term {
    match ty {
        core::Term::Builtin(core::Builtin::I32) => core::Term::Number(0, core::Builtin::I32),
        core::Term::Builtin(core::Builtin::Bool) => core::Term::Bool(false),
        core::Term::Global(id) => {
            let What::Struct { fields, .. } = &program.definitions[id.0].what else {
                unreachable!("a type is a struct or a builtin")
            };
            let fields = fields.iter().map(|field| witness(program, &field.ty));
            core::Term::Make(*id, fields.collect())
        }
        _ => unreachable!("no function gives this"),
    }
}

impl Export {
    fn values(&mut self, program: &core::Program, group: &core::Group) {
        let members = group.members.iter().map(|id| &program.definitions[id.0]);
        let values = members.filter_map(|definition| match &definition.what {
            What::Value { ty, value } => Some((definition.name.as_str(), ty, value)),
            What::Struct { .. } => None,
        });
        if group.reaches_itself {
            let types = values.clone();
            types.for_each(|(name, ty, _)| self.hide(program, name, ty));
        }
        for (name, ty, value) in values {
            let name = match group.reaches_itself {
                true => body_name(name),
                false => kernel_name(name),
            };
            let [ty, value] = [ty, value].map(|term| self.lower(program, term));
            self.define(&name, ty, value);
        }
    }

    /// Declares a function that reaches itself as a constant of which the kernel knows the type and nothing more.
    fn hide(&mut self, program: &core::Program, name: &str, ty: &core::Term) {
        let core::Term::Fn(parameters, result) = ty else {
            unreachable!("a constant does not reach itself")
        };
        let ty = self.lower(program, ty);
        let value = self.under(program, "lam", parameters, &witness(program, result));
        let mut opaque = self.declaration(&kernel_name(name), ty, value);
        opaque["isUnsafe"] = json!(false);
        self.write(json!({"opaque": opaque}));
    }

    fn lower(&mut self, program: &core::Program, term: &core::Term) -> TermNumber {
        match term {
            core::Term::Local(index) => self.term(json!({"bvar": index})),
            core::Term::Global(id) => {
                self.constant(&kernel_name(&program.definitions[id.0].name), &[])
            }
            core::Term::Builtin(_) => self.constant(&type_name(program, term), &[]),
            core::Term::Number(number, _) => self.int32(*number as i32),
            core::Term::Bool(value) => self.bool(*value),
            core::Term::Operate(operator, operands) => {
                let operands: Vec<TermNumber> = operands
                    .iter()
                    .map(|operand| self.lower(program, operand))
                    .collect();
                self.apply(PRIMITIVES[operator.0].kernel, &[], &operands)
            }
            core::Term::Fn(parameters, result) => {
                self.under(program, "forallE", parameters, result)
            }
            core::Term::Lambda(parameters, body) => self.under(program, "lam", parameters, body),
            core::Term::Call(id, arguments) => {
                let arguments: Vec<TermNumber> = arguments
                    .iter()
                    .map(|argument| self.lower(program, argument))
                    .collect();
                let function = kernel_name(&program.definitions[id.0].name);
                self.apply(&function, &[], &arguments)
            }
            core::Term::Let { ty, value, body } => {
                let [ty, value, body] = [ty, value, body].map(|term| self.lower(program, term));
                self.term(json!({"letE": {
                    "body": body, "name": ANONYMOUS, "nondep": false, "type": ty, "value": value,
                }}))
            }
            core::Term::Match {
                subject,
                arms,
                result,
            } => {
                let [result, subject] = [result, subject].map(|term| self.lower(program, term));
                let [no, yes] = [false, true].map(|outcome| {
                    let arm = self.lower(program, &arms[outcome as usize]);
                    self.given(subject, outcome, arm)
                });
                self.apply("Volute.ite", &[Level::One], &[result, subject, yes, no])
            }
            core::Term::Make(id, fields) => {
                let fields: Vec<TermNumber> = fields
                    .iter()
                    .map(|field| self.lower(program, field))
                    .collect();
                let constructor = constructor_name(&program.definitions[id.0].name);
                self.apply(&constructor, &[], &fields)
            }
            core::Term::Field(id, subject, number) => {
                let subject = self.lower(program, subject);
                let ty = self.name(&kernel_name(&program.definitions[id.0].name));
                self.term(json!({"proj": {"idx": number, "struct": subject, "typeName": ty}}))
            }
        }
    }

    /// The kernel's functions take one argument, so there is a binder for each parameter, the last innermost.
    fn under(
        &mut self,
        program: &core::Program,
        binder: &str,
        parameters: &[core::Term],
        body: &core::Term,
    ) -> TermNumber {
        let body = self.lower(program, body);
        parameters.iter().rev().fold(body, |body, ty| {
            let ty = self.lower(program, ty);
            self.bind(binder, ty, body)
        })
    }

    /// A function of the fact that `test` came out as `outcome`.
    fn given(&mut self, test: TermNumber, outcome: bool, body: TermNumber) -> TermNumber {
        let (bool, outcome) = (self.constant("Bool", &[]), self.bool(outcome));
        let fact = self.apply("Eq", &[Level::One], &[bool, test, outcome]);
        self.bind("lam", fact, body)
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
        let bits = self.term(json!({"natVal": (number as u32).to_string()}));
        self.apply("Int32.ofNat", &[], &[bits])
    }
}

//
// Types: a declaration is the types of a group, their cases, and their recursors, which the kernel makes too and
// compares
//

impl Export {
    fn types(&mut self, group: &[Data], containers: &[Data]) {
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
    fn define(&mut self, name: &str, ty: TermNumber, value: TermNumber) {
        self.height += 1;
        let mut definition = self.declaration(name, ty, value);
        definition["hints"] = json!({"regular": self.height});
        definition["safety"] = json!("safe");
        self.write(json!({"def": definition}));
    }

    fn prove(&mut self, name: &str, statement: TermNumber, proof: TermNumber) {
        let theorem = self.declaration(name, statement, proof);
        self.write(json!({"thm": theorem}));
    }

    fn declaration(&mut self, name: &str, ty: TermNumber, value: TermNumber) -> Value {
        let name = self.name(name);
        json!({"all": [name], "levelParams": [], "name": name, "type": ty, "value": value})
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
