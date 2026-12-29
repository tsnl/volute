use std::env;
use std::error::Error;
use std::fs;
use std::path::Path;
use std::process::ExitCode;
use std::thread;

use volute::{elab, emit, kernel, layout, lean, package, specialize, syntax, wasm};

const USAGE: &str = "usage: volute parse FILE\n       volute build FILE DIRECTORY";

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
        _ => Err(USAGE.into()),
    }
}

fn parse(path: &Path) -> Result<(), Box<dyn Error>> {
    let text = read(path)?;
    let source = syntax::parse(path, &text)?;
    println!("{}", source.tree.root_node().to_sexp());
    Ok(())
}

fn build(path: &Path, directory: &Path) -> Result<(), Box<dyn Error>> {
    let text = read(path)?;
    let source = syntax::parse(path, &text)?;
    let program = elab::elaborate(&source)?;
    let export = lean::export(&program);
    package::write_export(directory, &export)?;
    kernel::check(&export)?;
    let lowered = specialize::specialize(&program)?;
    let layouts = layout::layouts(&lowered.types);
    let module = emit::emit(&lowered, &layouts);
    package::write(directory, &wasm::encode(&module))?;
    Ok(())
}

fn read(path: &Path) -> Result<String, String> {
    fs::read_to_string(path).map_err(|error| format!("{}: {error}", path.display()))
}
