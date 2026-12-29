use std::collections::HashMap;

use serde_json::{Value, json};

use crate::core;
use crate::primitives::PRIMITIVES;

//
// Public API
//

/// What every export starts from: Lean's own declarations, and ours of `base/Volute.lean`.
pub const BASE: &str = include_str!("../base/base.ndjson");

/// The program's declarations in Lean's export format, as the lines that follow the base.
pub fn export(program: &core::Program) -> String {
    let mut export = Export::after(BASE);
    for group in &program.groups {
        let members = || group.members.iter().map(|id| &program.definitions[id.0]);
        if group.reaches_itself {
            members().for_each(|function| export.hide(program, function));
        }
        for definition in members() {
            let name = match group.reaches_itself {
                true => body_name(&definition.name),
                false => kernel_name(&definition.name),
            };
            let ty = export.lower(program, &definition.ty);
            let value = export.lower(program, &definition.value);
            export.define(&name, ty, value);
        }
    }
    export.lines
}

/// The theorem that `main` gives `result`, as the lines that follow a program's. Its proof is that both sides
/// compute to the same number.
pub fn main_gives(program: &str, result: i32) -> String {
    let mut export = Export::after(&[BASE, program].concat());
    let int32 = export.constant("Int32", &[]);
    let result = export.int32(result);
    let main = export.constant(&kernel_name("main"), &[]);
    let statement = export.apply("Eq", &[1], &[int32, main, result]);
    let proof = export.apply("Eq.refl", &[1], &[int32, result]);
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

/// The body of a function that reaches itself is a declaration apart. No name in a source is a number.
fn body_name(name: &str) -> String {
    format!("{}.1", kernel_name(name))
}

/// A value of the type, which shows that there is one.
fn witness(ty: &core::Term) -> core::Term {
    match ty {
        core::Term::Builtin(core::Builtin::I32) => core::Term::Number(0, core::Builtin::I32),
        core::Term::Builtin(core::Builtin::Bool) => core::Term::Bool(false),
        _ => unreachable!("no function gives this"),
    }
}

impl Export {
    /// Declares a function that reaches itself as a constant of which the kernel knows the type and nothing more.
    fn hide(&mut self, program: &core::Program, function: &core::Definition) {
        let core::Term::Fn(parameters, result) = &function.ty else {
            unreachable!("a constant does not reach itself")
        };
        let ty = self.lower(program, &function.ty);
        let value = self.under(program, "lam", parameters, &witness(result));
        let mut opaque = self.declaration(&kernel_name(&function.name), ty, value);
        opaque["isUnsafe"] = json!(false);
        self.write(json!({"opaque": opaque}));
    }

    fn lower(&mut self, program: &core::Program, term: &core::Term) -> TermNumber {
        match term {
            core::Term::Local(index) => self.term(json!({"bvar": index})),
            core::Term::Global(id) => {
                self.constant(&kernel_name(&program.definitions[id.0].name), &[])
            }
            core::Term::Builtin(core::Builtin::I32) => self.constant("Int32", &[]),
            core::Term::Builtin(core::Builtin::Bool) => self.constant("Bool", &[]),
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
                self.apply("Volute.ite", &[1], &[result, subject, yes, no])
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
        let fact = self.apply("Eq", &[1], &[bool, test, outcome]);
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
// The export format, version 3.1: a line gives a name, a level or a term its number, or declares something by
// those numbers
//

type TermNumber = u64;

/// The kernel ignores the names of variables, so none is given one.
const ANONYMOUS: u64 = 0;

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

    fn level(&mut self, level: u32) -> u64 {
        (0..level).fold(0, |below, _| {
            let node = json!({"succ": below});
            self.number(LEVEL, node)
        })
    }

    /// A constant applied to arguments.
    fn apply(&mut self, name: &str, levels: &[u32], arguments: &[TermNumber]) -> TermNumber {
        let function = self.constant(name, levels);
        arguments.iter().fold(function, |function, argument| {
            self.term(json!({"app": {"fn": function, "arg": argument}}))
        })
    }

    /// A declared name, at the universe levels it is used at.
    fn constant(&mut self, name: &str, levels: &[u32]) -> TermNumber {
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
