//! Lean's export format, version 3.1: a line gives a name, a level or a term its number, or declares something by those
//! numbers.

use std::collections::HashMap;

use num_bigint::BigUint;
use serde_json::{Value, json};

//
// Public API
//

pub type TermNumber = u64;

/// The universe of a type. `Zero` is that of facts, `One` that of the types of values and `Two` that of what takes a type,
/// and a declaration has one parameter at most.
#[derive(Clone, Copy)]
pub enum Level {
    Zero,
    One,
    Two,
    Parameter,
}

/// Writes declarations as the lines that follow others.
pub struct Export {
    numbers: HashMap<String, u64>,
    names: HashMap<String, u64>,
    next: HashMap<&'static str, u64>,
    height: u64,
    pub lines: String,
}

impl Export {
    pub fn after(lines: &str) -> Export {
        let mut export = Export {
            numbers: HashMap::new(),
            names: HashMap::new(),
            next: HashMap::new(),
            height: 0,
            lines: String::new(),
        };
        for line in lines.lines() {
            export.remember(serde_json::from_str(line).unwrap());
        }
        export
    }

    /// Of two definitions, the kernel unfolds the higher first. One is always higher than those it uses.
    pub fn define(&mut self, name: &str, ty: TermNumber, value: TermNumber) {
        self.height += 1;
        let mut definition = self.declaration(name, ty, value);
        definition["hints"] = json!({"regular": self.height});
        definition["safety"] = json!("safe");
        self.write(json!({"def": definition}));
    }

    /// A constant of which the kernel knows the type and nothing more. The value is there to show that the type has one.
    pub fn hide(&mut self, name: &str, ty: TermNumber, value: TermNumber) {
        let mut opaque = self.declaration(name, ty, value);
        opaque["isUnsafe"] = json!(false);
        self.write(json!({"opaque": opaque}));
    }

    pub fn prove(&mut self, name: &str, statement: TermNumber, proof: TermNumber) {
        let theorem = self.declaration(name, statement, proof);
        self.write(json!({"thm": theorem}));
    }

    fn declaration(&mut self, name: &str, ty: TermNumber, value: TermNumber) -> Value {
        let name = self.name(name);
        json!({"all": [name], "levelParams": [], "name": name, "type": ty, "value": value})
    }
}

//
// Types
//

/// A type that holds itself, or several that hold each other, as functions of this many parameters.
pub struct Types {
    pub parameters: usize,
    pub types: Vec<Type>,
    /// One for each of the types, and then for each container at what it holds of them.
    pub recursors: Vec<Recursor>,
    /// Whether any case has a part.
    pub is_recursive: bool,
}

pub struct Type {
    pub name: String,
    pub ty: TermNumber,
    /// Each with its number of fields and its type.
    pub cases: Vec<(String, usize, TermNumber)>,
}

pub struct Recursor {
    pub name: String,
    pub ty: TermNumber,
    /// What it gives for a value of each case, as a function of all that it takes and then of this many fields.
    pub rules: Vec<(String, usize, TermNumber)>,
}

impl Export {
    pub fn types(&mut self, made: &Types) {
        let all: Vec<u64> = made.types.iter().map(|it| self.name(&it.name)).collect();
        let types = made.types.iter().map(|it| self.type_line(it, &all, made));
        let types: Vec<Value> = types.collect();
        let cases = made.types.iter().zip(&all);
        let cases = cases.flat_map(|(it, name)| self.case_lines(it, *name, made.parameters));
        let cases: Vec<Value> = cases.collect();
        let recursors = made.recursors.iter();
        let recursors = recursors.map(|it| self.recursor_line(it, &all, made));
        let recursors: Vec<Value> = recursors.collect();
        self.write(json!({"inductive": {"ctors": cases, "recs": recursors, "types": types}}));
    }

    fn type_line(&mut self, of: &Type, all: &[u64], made: &Types) -> Value {
        let cases = of.cases.iter();
        let cases: Vec<u64> = cases.map(|(name, ..)| self.name(name)).collect();
        json!({
            "all": all, "ctors": cases, "isRec": made.is_recursive, "isReflexive": false, "isUnsafe": false,
            "levelParams": [], "name": self.name(&of.name), "numIndices": 0,
            "numNested": made.recursors.len() - all.len(), "numParams": made.parameters, "type": of.ty,
        })
    }

    fn case_lines(&mut self, of: &Type, name: u64, parameters: usize) -> Vec<Value> {
        let line = |(number, (case, fields, ty)): (usize, &(String, usize, TermNumber))| {
            json!({
                "cidx": number, "induct": name, "isUnsafe": false, "levelParams": [],
                "name": self.name(case), "numFields": fields, "numParams": parameters, "type": ty,
            })
        };
        of.cases.iter().enumerate().map(line).collect()
    }

    fn recursor_line(&mut self, recursor: &Recursor, all: &[u64], made: &Types) -> Value {
        let rules = recursor.rules.iter().map(|(case, fields, value)| {
            json!({"ctor": self.name(case), "nfields": fields, "rhs": value})
        });
        let rules: Vec<Value> = rules.collect();
        let arms: usize = made.recursors.iter().map(|it| it.rules.len()).sum();
        json!({
            "all": all, "isUnsafe": false, "k": false, "levelParams": [self.name(LEVEL_PARAMETER)],
            "name": self.name(&recursor.name), "numIndices": 0, "numMinors": arms,
            "numMotives": made.recursors.len(), "numParams": made.parameters, "rules": rules,
            "type": recursor.ty,
        })
    }
}

//
// Terms
//

/// What binds a variable of a type, without what it is bound in.
pub enum Binder {
    Takes(Kind, TermNumber),
    /// The variable is this value.
    Let(TermNumber, TermNumber),
}

/// `lam` or `forallE`.
pub type Kind = &'static str;

/// The kernel ignores the names of variables, so none is given one.
const ANONYMOUS: u64 = 0;

impl Export {
    /// The variable of the binder that is this many further out than the innermost.
    pub fn variable(&mut self, index: usize) -> TermNumber {
        self.number(TERM, format!(r#"{{"bvar":{index}}}"#))
    }

    /// The field of this number, of a value of the struct of this name.
    pub fn field(&mut self, ty: &str, number: usize, subject: TermNumber) -> TermNumber {
        let ty = self.name(ty);
        self.term(json!({"proj": {"idx": number, "struct": subject, "typeName": ty}}))
    }

    /// A constant applied to arguments.
    pub fn apply(&mut self, name: &str, levels: &[Level], arguments: &[TermNumber]) -> TermNumber {
        let function = self.constant(name, levels);
        self.call(function, arguments)
    }

    pub fn call(&mut self, function: TermNumber, arguments: &[TermNumber]) -> TermNumber {
        arguments.iter().fold(function, |function, argument| {
            let node = format!(r#"{{"app":{{"arg":{argument},"fn":{function}}}}}"#);
            self.number(TERM, node)
        })
    }

    /// A declared name, at the universe levels it is used at.
    pub fn constant(&mut self, name: &str, levels: &[Level]) -> TermNumber {
        let levels: Vec<u64> = levels.iter().map(|level| self.level(*level)).collect();
        let name = self.name(name);
        // The nodes that there are most of are written without `json`.
        let levels = json!(levels);
        let node = format!(r#"{{"const":{{"name":{name},"us":{levels}}}}}"#);
        self.number(TERM, node)
    }

    pub fn bind(&mut self, binder: Binder, body: TermNumber) -> TermNumber {
        match binder {
            Binder::Takes(kind, ty) => self.term(json!({kind: {
                "binderInfo": "default", "body": body, "name": ANONYMOUS, "type": ty,
            }})),
            Binder::Let(ty, value) => self.term(json!({"letE": {
                "body": body, "name": ANONYMOUS, "nondep": false, "type": ty, "value": value,
            }})),
        }
    }

    pub fn sort(&mut self, level: Level) -> TermNumber {
        let level = self.level(level);
        self.term(json!({"sort": level}))
    }

    /// The type of the proofs that `test` came out as `outcome`.
    pub fn fact(&mut self, test: TermNumber, outcome: bool) -> TermNumber {
        let (bool, outcome) = (self.constant("Bool", &[]), self.bool(outcome));
        self.apply("Eq", &[Level::One], &[bool, test, outcome])
    }

    pub fn bool(&mut self, value: bool) -> TermNumber {
        self.constant(if value { "Bool.true" } else { "Bool.false" }, &[])
    }

    pub fn int32(&mut self, number: i32) -> TermNumber {
        let bits = self.natural(&(number as u32).into());
        self.apply("Int32.ofNat", &[], &[bits])
    }

    /// Its bytes are the digits of one number, so that a long text is no deeper a term than a short one.
    pub fn text(&mut self, text: &str) -> TermNumber {
        let length = self.natural(&text.len().into());
        let length = self.apply("UInt64.ofNat", &[], &[length]);
        let digits = self.natural(&BigUint::from_bytes_le(text.as_bytes()));
        let bytes = self.apply("Volute.Span.bytes", &[], &[length, digits]);
        self.apply("Volute.Text.mk", &[], &[bytes])
    }

    pub fn natural(&mut self, number: &BigUint) -> TermNumber {
        self.term(json!({"natVal": number.to_string()}))
    }
}

//
// Lines
//

const LEVEL_PARAMETER: &str = "u";

/// The key of a line that adds to each of the three tables.
const NAME: &str = "in";
const LEVEL: &str = "il";
const TERM: &str = "ie";

impl Export {
    fn name(&mut self, name: &str) -> u64 {
        if let Some(number) = self.names.get(name) {
            return *number;
        }
        let number = name.split('.').fold(0, |prefix, part| {
            let node = match part.parse::<u64>() {
                Ok(number) => json!({"num": {"i": number, "pre": prefix}}),
                Err(_) => json!({"str": {"pre": prefix, "str": part}}),
            };
            self.number(NAME, node.to_string())
        });
        self.names.insert(name.to_string(), number);
        number
    }

    fn level(&mut self, level: Level) -> u64 {
        let node = match level {
            Level::Zero => return 0,
            Level::One => json!({"succ": 0}),
            Level::Two => json!({"succ": self.level(Level::One)}),
            Level::Parameter => json!({"param": self.name(LEVEL_PARAMETER)}),
        };
        self.number(LEVEL, node.to_string())
    }

    fn term(&mut self, node: Value) -> TermNumber {
        self.number(TERM, node.to_string())
    }

    /// nanoda ends the process when a node is written twice, so a node keeps the number it was first given.
    fn number(&mut self, table: &'static str, node: String) -> u64 {
        if let Some(number) = self.numbers.get(&node) {
            return *number;
        }
        let number = self.next[table];
        self.lines += &format!("{{\"{table}\":{number},{}\n", &node[1..]);
        self.numbers.insert(node, number);
        self.next.insert(table, number + 1);
        number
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

    fn write(&mut self, line: Value) {
        self.lines += &format!("{line}\n");
    }
}
