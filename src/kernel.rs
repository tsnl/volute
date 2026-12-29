use std::error::Error;
use std::fmt;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::thread;

use nanoda_lib::parser::parse_export_file;

use crate::lean;

//
// Public API
//

/// Checks a program's declarations, and the base before them. nanoda says no in three ways: an unreadable export is
/// an error, a declaration it refuses is a panic, whose message goes to standard error, and an export that writes
/// the same name, level or term twice ends the process with status 2.
pub fn check(program: &str) -> Result<(), Refusal> {
    let export = [lean::BASE, program].concat();
    let checker = thread::Builder::new().stack_size(STACK_SIZE);
    let checked = checker.spawn(move || check_each_declaration(&export));
    let died = |_| Err(Refusal::Export("nanoda panicked while reading".to_string()));
    checked.unwrap().join().unwrap_or_else(died)
}

/// Whether the kernel computes the result that running `main` gave.
pub fn agrees(program: &str, result: i32) -> Result<(), Refusal> {
    check(&[program, &lean::main_gives(program, result)].concat())
}

/// Always a mistake in the compiler, never in the program it compiles.
#[derive(Debug, PartialEq)]
pub enum Refusal {
    Export(String),
    Declaration(String),
}

//
// nanoda
//

const CONFIGURATION: &str = r#"{
    "permitted_axioms": ["propext", "Quot.sound", "Classical.choice"],
    "unpermitted_axiom_hard_error": true,
    "nat_extension": true,
    "string_extension": true
}"#;

/// nanoda recurses as deep as a term is, and running out of stack cannot be caught.
const STACK_SIZE: usize = 64 << 20;

fn check_each_declaration(export: &str) -> Result<(), Refusal> {
    let configuration = serde_json::from_str(CONFIGURATION).unwrap();
    let (file, _) = parse_export_file(export.as_bytes(), configuration)
        .map_err(|error| Refusal::Export(error.to_string()))?;
    file.declars.iter().try_for_each(|(name, declaration)| {
        catch_unwind(AssertUnwindSafe(|| file.check_declar(declaration))).map_err(|_| {
            Refusal::Declaration(file.with_ctx(|ctx| format!("{:?}", ctx.debug_print(*name))))
        })
    })
}

//
// Refusals
//

impl Error for Refusal {}

impl fmt::Display for Refusal {
    fn fmt(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
        write!(formatter, "internal error of the compiler: ")?;
        match self {
            Refusal::Export(reason) => {
                write!(formatter, "the kernel cannot read its export: {reason}")
            }
            Refusal::Declaration(name) => write!(formatter, "the kernel refuses `{name}`"),
        }
    }
}
