use std::collections::HashMap;

use serde_json::{Value, json};

use crate::core;

//
// Public API
//

/// Lean's own declarations, which every export starts from.
pub const BASE: &str = include_str!("../base/base.ndjson");

/// The program's declarations in Lean's export format, as the lines that follow the base.
pub fn export(program: &core::Program) -> String {
    let mut export = Export::after(BASE);
    for definition in &program.definitions {
        let (ty, value) = (lower(&definition.ty), lower(&definition.value));
        export.define(&kernel_name(&definition.name), &ty, &value);
    }
    export.lines
}

/// The theorem that `main` gives `result`, as the lines that follow a program's. Its proof is that both sides
/// compute to the same number.
pub fn main_gives(program: &str, result: i32) -> String {
    let mut export = Export::after(&[BASE, program].concat());
    let int32 = || constant("Int32", &[]);
    let result = || int32_literal((result as u32).into());
    let main = constant(&kernel_name("main"), &[]);
    let statement = call(constant("Eq", &[1]), [int32(), main, result()]);
    let proof = call(constant("Eq.refl", &[1]), [int32(), result()]);
    export.prove(&kernel_name("main.result"), &statement, &proof);
    export.lines
}

//
// Core as kernel terms
//

/// Everything of a program is under `user`, which the base never uses.
fn kernel_name(name: &str) -> String {
    format!("user.{name}")
}

fn lower(term: &core::Term) -> Term {
    match term {
        core::Term::Builtin(core::Builtin::I32) => constant("Int32", &[]),
        core::Term::Number(number, core::Builtin::I32) => int32_literal(*number),
    }
}

fn int32_literal(number: u128) -> Term {
    call(constant("Int32.ofNat", &[]), [Term::Nat(number)])
}

//
// Kernel terms
//

enum Term {
    /// A declared name, and the universe levels it is used at.
    Constant(String, Vec<u32>),
    Call(Box<Term>, Box<Term>),
    Nat(u128),
}

fn constant(name: &str, levels: &[u32]) -> Term {
    Term::Constant(name.to_string(), levels.to_vec())
}

fn call<const N: usize>(function: Term, arguments: [Term; N]) -> Term {
    arguments.into_iter().fold(function, |function, argument| {
        Term::Call(Box::new(function), Box::new(argument))
    })
}

//
// The export format, version 3.1: a line gives a name, a level or a term its number, or declares something by
// those numbers
//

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
    fn define(&mut self, name: &str, ty: &Term, value: &Term) {
        self.height += 1;
        let mut definition = self.declaration(name, ty, value);
        definition["hints"] = json!({"regular": self.height});
        definition["safety"] = json!("safe");
        self.write(json!({"def": definition}));
    }

    fn prove(&mut self, name: &str, statement: &Term, proof: &Term) {
        let theorem = self.declaration(name, statement, proof);
        self.write(json!({"thm": theorem}));
    }

    fn declaration(&mut self, name: &str, ty: &Term, value: &Term) -> Value {
        let name = self.name(name);
        let (ty, value) = (self.term(ty), self.term(value));
        json!({"all": [name], "levelParams": [], "name": name, "type": ty, "value": value})
    }

    fn name(&mut self, name: &str) -> u64 {
        name.split('.').fold(0, |prefix, part| {
            let node = json!({"str": {"pre": prefix, "str": part}});
            self.number(NAME, node)
        })
    }

    fn level(&mut self, level: u32) -> u64 {
        (0..level).fold(0, |below, _| {
            let node = json!({"succ": below});
            self.number(LEVEL, node)
        })
    }

    fn term(&mut self, term: &Term) -> u64 {
        let node = match term {
            Term::Constant(name, levels) => {
                let levels: Vec<u64> = levels.iter().map(|level| self.level(*level)).collect();
                json!({"const": {"name": self.name(name), "us": levels}})
            }
            Term::Call(function, argument) => {
                json!({"app": {"fn": self.term(function), "arg": self.term(argument)}})
            }
            Term::Nat(number) => json!({"natVal": number.to_string()}),
        };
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
