use std::collections::HashSet;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread;

use serde_json::{Value, json};
use volute::core::{Builtin, Program, Term, What};
use volute::{elab, lean, modules};

/// `BLESS=1 cargo test` writes the transcripts instead of comparing them.
#[test]
fn every_program_has_the_transcript_beside_it() {
    let sources = programs(Path::new("tests/programs"));
    let threads = thread::available_parallelism().unwrap().get();
    let failures: Vec<String> = thread::scope(|scope| {
        let shares = (0..threads).map(|first| sources.iter().skip(first).step_by(threads));
        let running = shares
            .map(|share| scope.spawn(|| share.filter_map(|it| failure(it)).collect::<Vec<_>>()));
        let running: Vec<_> = running.collect();
        let found = running.into_iter().flat_map(|it| it.join().unwrap());
        found.collect()
    });
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}

/// A directory that has a `main.volute` is one program, and the other files there are its modules.
fn programs(directory: &Path) -> Vec<PathBuf> {
    let main = directory.join("main.volute");
    if main.exists() {
        return vec![main];
    }
    let entries = fs::read_dir(directory).unwrap();
    let paths = entries.map(|entry| entry.unwrap().path());
    paths
        .flat_map(|path| match path.is_dir() {
            true => programs(&path),
            false => vec![path],
        })
        .filter(|path| {
            path.extension()
                .is_some_and(|extension| extension == "volute")
        })
        .collect()
}

fn failure(source: &Path) -> Option<String> {
    let beside = source.with_extension("expected");
    let actual = transcript(source);
    if env::var_os("BLESS").is_some() {
        fs::write(&beside, &actual).unwrap();
    }
    let expected = fs::read_to_string(&beside).unwrap_or_default();
    let source = source.display();
    (expected != actual).then(|| format!("{source}\nexpected:\n{expected}\nactual:\n{actual}"))
}

/// What the compiler reports if it refuses the program, else what the program writes and its exit status, and a line
/// more where the kernel is not asked to confirm what `main` gave.
fn transcript(source: &Path) -> String {
    let package = Path::new(env!("CARGO_TARGET_TMPDIR")).join(source.with_extension(""));
    let mut compiler = Command::new(env!("CARGO_BIN_EXE_volute"));
    let built = compiler
        .arg("build")
        .arg(source)
        .arg(&package)
        .output()
        .unwrap();
    let (reported, status) = (text(&built.stderr), built.status.code().unwrap());
    assert_ne!(status, 2, "{}: {reported}", source.display());
    if status != 0 {
        return format!("{reported}build exit {status}\n");
    }
    assert_eq!(reported, "", "{}", source.display());
    let ran = Command::new("node")
        .arg(package.join("main.mjs"))
        .output()
        .unwrap();
    let (written, complaint) = (text(&ran.stdout), text(&ran.stderr));
    let has_ended = complaint.is_empty() || complaint.starts_with(NOT_A_STATUS);
    assert!(has_ended, "{}: {complaint}", source.display());
    let status = ran.status.code().unwrap();
    let export = fs::read_to_string(package.with_added_extension("ndjson")).unwrap();
    let ending = format!("{written}{complaint}exit {status}\n");
    let text = fs::read_to_string(source).unwrap();
    let program = elab::elaborate(&modules::read(source, &text).unwrap()).unwrap();
    let reason = reason_not_to_compare(&program, &export);
    let mut asked = lean::are_their_bodies(&program, &export);
    if reason.is_none() {
        let result = result_of_main(status, &complaint);
        asked += &lean::main_gives(&[&*export, &asked].concat(), result);
    }
    assert_accepted(source, &package, &(export + &asked));
    match reason {
        Some(reason) => format!("{ending}not compared: {reason}\n"),
        None => ending,
    }
}

/// nanoda is asked through the compiler, in another process, so that the program is named where that dies.
fn assert_accepted(source: &Path, package: &Path, asked: &str) {
    let export = package.with_added_extension("asked.ndjson");
    fs::write(&export, asked).unwrap();
    let mut kernel = Command::new(env!("CARGO_BIN_EXE_volute"));
    let checked = kernel.arg("check").arg(&export).output().unwrap();
    let refusal = text(&checked.stderr);
    assert!(checked.status.success(), "{}: {refusal}", source.display());
}

fn reason_not_to_compare(program: &Program, export: &str) -> Option<&'static str> {
    let What::Value {
        ty: Term::Fn(handlers, result),
        ..
    } = &program.definitions[program.main.0].what
    else {
        panic!("`main` is the host's")
    };
    if !handlers.is_empty() {
        return Some("main has a handler");
    }
    if **result == Term::Builtin(Builtin::Unit) {
        return Some("main gives no number");
    }
    main_reaches_an_opaque_constant(export).then_some("main reaches an opaque function")
}

/// A line of an export refers to earlier lines alone, so one reading finds every term and every definition that
/// mentions an opaque constant of the program's, itself or through others.
fn main_reaches_an_opaque_constant(export: &str) -> bool {
    let (mut names, mut terms) = (HashSet::new(), HashSet::new());
    let (mut given, mut main) = (Value::Null, None);
    for line in export.lines() {
        let line: Value = serde_json::from_str(line).unwrap();
        let mentions = |node: &Value| {
            let mut parts = ["fn", "arg", "type", "value", "body", "struct"].iter();
            names.contains(&node["name"]) || parts.any(|part| terms.contains(&node[*part]))
        };
        let mut nodes = ["const", "app", "lam", "forallE", "letE", "proj"].iter();
        if line["str"] == json!({"pre": 0, "str": modules::GIVEN}) {
            given = line["in"].clone();
        } else if line["str"] == json!({"pre": given, "str": "main"}) {
            main = Some(line["in"].clone());
        } else if line["opaque"].is_object() {
            names.insert(line["opaque"]["name"].clone());
        } else if line["def"].is_object() && mentions(&line["def"]) {
            names.insert(line["def"]["name"].clone());
        } else if nodes.any(|node| mentions(&line[*node])) {
            terms.insert(line["ie"].clone());
        }
    }
    names.contains(&main.unwrap())
}

/// What the runtime complains of where the program is wrong. Any other complaint is a leak, or Node's, of a program that
/// did not end: the compiler's mistake.
const NOT_A_STATUS: &str = "main returned ";

/// What `main` gave: the number that the runtime found was not an exit status, or else the status.
fn result_of_main(status: i32, complaint: &str) -> i32 {
    match complaint.strip_prefix(NOT_A_STATUS) {
        Some(rest) => rest.split(',').next().unwrap().parse().unwrap(),
        None => status,
    }
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8(bytes.to_vec()).unwrap()
}
