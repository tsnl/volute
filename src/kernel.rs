use std::error::Error;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::{fmt, iter, thread};

use nanoda_lib::parser::parse_export_file;
use nanoda_lib::util::ExportFile;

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
    NoAnswer,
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
    first_refused(&file).map_or(Ok(()), |number| {
        let (name, _) = file.declars.get_index(number).unwrap();
        let name = file.with_ctx(|ctx| format!("{:?}", ctx.debug_print(*name)));
        Err(Refusal::Declaration(name))
    })
}

/// Each declaration is checked by itself, so every thread of the machine takes the next one, until nanoda refuses what
/// it took. All before that one were taken too, so the first of those refused is the first there is.
fn first_refused(file: &ExportFile) -> Option<usize> {
    let next = AtomicUsize::new(0);
    let is_refused = |number: &usize| {
        let (_, declaration) = file.declars.get_index(*number).unwrap();
        catch_unwind(AssertUnwindSafe(|| file.check_declar(declaration))).is_err()
    };
    let check = || {
        iter::repeat_with(|| next.fetch_add(1, Ordering::Relaxed))
            .take_while(|number| *number < file.declars.len())
            .find(is_refused)
    };
    thread::scope(|scope| {
        let threads = 0..thread::available_parallelism().unwrap().get();
        let checkers = threads.map(|_| {
            let checker = thread::Builder::new().stack_size(STACK_SIZE);
            checker.spawn_scoped(scope, check).unwrap()
        });
        let checkers: Vec<_> = checkers.collect();
        let refused = checkers.into_iter().filter_map(|it| it.join().unwrap());
        refused.min()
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
            Refusal::NoAnswer => write!(formatter, "the kernel ended before it had an answer"),
        }
    }
}
