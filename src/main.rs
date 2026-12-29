use std::error::Error;
use std::path::Path;
use std::process::{Command, ExitCode, exit};
use std::{env, fs, thread};

use volute::{
    elab, emit, kernel, layout, lean, modules, package, perceus, specialize, syntax, wasm,
};

const USAGE: &str =
    "usage: volute parse FILE\n       volute build FILE DIRECTORY\n       volute check EXPORT";

/// Status 1 is a mistake in what was given; 2 is a mistake in the compiler, which is also the status that nanoda
/// ends the process with.
fn main() -> ExitCode {
    let compiler = thread::Builder::new().stack_size(STACK_SIZE);
    let ended = compiler.spawn(compile).unwrap().join();
    ended.unwrap_or(ExitCode::from(2))
}

/// The compiler recurses as deep as a term is. Only what is used of a stack takes memory.
const STACK_SIZE: usize = 1 << 30;

fn compile() -> ExitCode {
    let arguments: Vec<String> = env::args().skip(1).collect();
    match run(&arguments) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::from(if error.is::<kernel::Refusal>() { 2 } else { 1 })
        }
    }
}

fn run(arguments: &[String]) -> Result<(), Box<dyn Error>> {
    let arguments: Vec<&str> = arguments.iter().map(String::as_str).collect();
    match arguments[..] {
        ["parse", file] => parse(Path::new(file)),
        ["build", file, directory] => build(Path::new(file), Path::new(directory)),
        ["check", export] => Ok(kernel::check(&fs::read_to_string(export)?)?),
        _ => Err(USAGE.into()),
    }
}

fn parse(path: &Path) -> Result<(), Box<dyn Error>> {
    let text = modules::text_of_file(path)?;
    let source = syntax::parse(modules::GIVEN, path, &text)?;
    println!("{}", source.tree.root_node().to_sexp());
    Ok(())
}

fn build(path: &Path, directory: &Path) -> Result<(), Box<dyn Error>> {
    let text = modules::text_of_file(path)?;
    let modules = modules::read(path, &text)?;
    let program = elab::elaborate(&modules)?;
    let export = package::write_export(directory, &lean::export(&program))?;
    check_apart(&export)?;
    let lowered = specialize::specialize(&program)?;
    let layouts = layout::layouts(&lowered)?;
    let counted = perceus::count(lowered, &layouts);
    let module = emit::emit(&counted, &layouts);
    package::write(directory, &wasm::encode(&module))?;
    Ok(())
}

/// Where nanoda runs out of stack, its process ends. So it has one of its own, which says itself what it refuses.
fn check_apart(export: &Path) -> Result<(), Box<dyn Error>> {
    let mut checker = Command::new(env::current_exe()?);
    let checked = checker.arg("check").arg(export).status()?;
    match checked.code() {
        Some(0) => Ok(()),
        Some(status) => exit(status),
        None => Err(kernel::Refusal::NoAnswer.into()),
    }
}
