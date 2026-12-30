use std::collections::BTreeSet;
use std::error::Error;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, mpsc};
use std::time::Duration;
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
    check_within(LIMIT, program)
}

/// nanoda has no limit of its own, and a program may lead it into more than it can compute, though none that is known to
/// is an ordinary one. So it is given up on once it has worked for this long on what is left without an answer to any. A
/// large program has more to it, and gets a second more for each megabyte of its export. The threads go on until the
/// process ends.
pub fn check_within(limit: Duration, program: &str) -> Result<(), Refusal> {
    let export = [lean::BASE, program].concat();
    let checker = thread::Builder::new().stack_size(STACK_SIZE);
    let limit = limit + Duration::from_millis(export.len() as u64 / 1000);
    let checked = checker.spawn(move || check_each_declaration(limit, &export));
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
    /// Of the declaration that nanoda was given up on.
    NoAnswerOn(String),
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

const LIMIT: Duration = Duration::from_secs(10);

/// nanoda recurses as deep as a term is, and running out of stack cannot be caught. Only what is used of a stack takes
/// memory, so there is more than nanoda uses within the limit.
const STACK_SIZE: usize = 1 << 30;

/// Each declaration waits until nanoda accepts it. The first that is refused is named, or else the first that still waits.
fn check_each_declaration(limit: Duration, export: &str) -> Result<(), Refusal> {
    let configuration = serde_json::from_str(CONFIGURATION).unwrap();
    let (file, _) = parse_export_file(export.as_bytes(), configuration)
        .map_err(|error| Refusal::Export(error.to_string()))?;
    let file = Arc::new(file);
    let mut waiting: BTreeSet<usize> = (0..file.declars.len()).collect();
    let mut refused = BTreeSet::new();
    let answers = check_on_every_thread(&file);
    while let Ok((number, is_accepted)) = answers.recv_timeout(limit) {
        match is_accepted {
            true => waiting.remove(&number),
            false => refused.insert(number),
        };
    }
    match (refused.first(), waiting.first()) {
        (None, None) => Ok(()),
        (Some(number), _) => Err(Refusal::Declaration(name_of(&file, *number))),
        (None, Some(number)) => Err(Refusal::NoAnswerOn(name_of(&file, *number))),
    }
}

fn name_of(file: &ExportFile, number: usize) -> String {
    let (name, _) = file.declars.get_index(number).unwrap();
    file.with_ctx(|ctx| format!("{:?}", ctx.debug_print(*name)))
}

/// The number of a declaration, and whether nanoda accepts it.
type Answer = (usize, bool);

fn check_on_every_thread(file: &Arc<ExportFile<'static>>) -> mpsc::Receiver<Answer> {
    let next = Arc::new(AtomicUsize::new(0));
    let (answer, answers) = mpsc::channel();
    for _ in 0..thread::available_parallelism().unwrap().get() {
        let (file, next, answer) = (file.clone(), next.clone(), answer.clone());
        let checker = thread::Builder::new().stack_size(STACK_SIZE);
        let check = move || check_in_turn(&file, &next, &answer);
        checker.spawn(check).unwrap();
    }
    answers
}

/// Each declaration is checked by itself, so a thread takes the next that no other has, until nanoda refuses what it
/// took. All before that one were taken too, so the first of those refused is the first there is.
fn check_in_turn(file: &ExportFile, next: &AtomicUsize, answer: &mpsc::Sender<Answer>) {
    let taken = iter::repeat_with(|| next.fetch_add(1, Ordering::Relaxed));
    for number in taken.take_while(|number| *number < file.declars.len()) {
        let (_, declaration) = file.declars.get_index(number).unwrap();
        let checked = catch_unwind(AssertUnwindSafe(|| file.check_declar(declaration)));
        let is_heard = answer.send((number, checked.is_ok())).is_ok();
        if checked.is_err() || !is_heard {
            return;
        }
    }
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
            Refusal::NoAnswerOn(name) => write!(formatter, "the kernel gave no answer on `{name}`"),
            Refusal::NoAnswer => write!(formatter, "the kernel ended before it had an answer"),
        }
    }
}
