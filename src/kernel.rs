use std::error::Error;
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::time::Duration;
use std::{fmt, thread};

use nanoda_lib::parser::parse_export_file;

use crate::lean;

//
// Public API
//

/// Has nanoda check a program's declarations, and the base before them. A declaration that it refuses is a panic, whose
/// message goes to standard error, and so is an export that it cannot read. One that writes the same name, level or term
/// twice ends the process with status 2.
pub fn check(program: &str) -> Result<(), Refusal> {
    check_within(Duration::from_secs(10), program)
}

/// nanoda has no limit of its own, and a program may lead it into more than it can compute, though none that is known to
/// is an ordinary one. So it is given up on once it has worked for this long on one declaration.
pub fn check_within(limit: Duration, program: &str) -> Result<(), Refusal> {
    let export = [lean::BASE, program].concat();
    let (begin, begun) = mpsc::channel();
    let checker = thread::Builder::new().stack_size(STACK_SIZE);
    checker.spawn(move || check_each(&export, &begin)).unwrap();
    let mut name = "its export".to_string();
    loop {
        name = match begun.recv_timeout(limit) {
            Ok(Some(next)) => next,
            Ok(None) => return Ok(()),
            Err(RecvTimeoutError::Disconnected) => return Err(Refusal::Of(name)),
            Err(RecvTimeoutError::Timeout) => return Err(Refusal::NoAnswerOn(name)),
        }
    }
}

/// Always a mistake in the compiler, never in the program it compiles.
#[derive(Debug, PartialEq)]
pub enum Refusal {
    Of(String),
    NoAnswerOn(String),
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

/// nanoda recurses as deep as a term is, and running out of stack cannot be caught. Only what is used of a stack takes
/// memory, so there is more than nanoda uses within the limit.
const STACK_SIZE: usize = 1 << 30;

/// Says the name of each declaration before it is checked, and nothing once all are.
fn check_each(export: &str, begin: &Sender<Option<String>>) {
    let configuration = serde_json::from_str(CONFIGURATION).unwrap();
    let (file, _) = parse_export_file(export.as_bytes(), configuration).unwrap();
    for (name, declaration) in &file.declars {
        let name = file.with_ctx(|ctx| format!("{:?}", ctx.debug_print(*name)));
        let _ = begin.send(Some(name));
        file.check_declar(declaration);
    }
    let _ = begin.send(None);
}

//
// Refusals
//

impl Error for Refusal {}

impl fmt::Display for Refusal {
    fn fmt(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
        let (said, name) = match self {
            Refusal::Of(name) => ("refuses", name),
            Refusal::NoAnswerOn(name) => ("gave no answer on", name),
        };
        write!(
            formatter,
            "internal error of the compiler: the kernel {said} `{name}`"
        )
    }
}
