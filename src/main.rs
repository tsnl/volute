use std::env;
use std::fs;
use std::process::ExitCode;

use volute::syntax;

fn main() -> ExitCode {
    let arguments: Vec<String> = env::args().skip(1).collect();
    match run(&arguments) {
        Ok(output) => {
            println!("{output}");
            ExitCode::SUCCESS
        }
        Err(message) => {
            eprintln!("{message}");
            ExitCode::FAILURE
        }
    }
}

fn run(arguments: &[String]) -> Result<String, String> {
    match arguments {
        [command, path] if command == "parse" => parse(path),
        _ => Err("usage: volute parse FILE".to_string()),
    }
}

fn parse(path: &str) -> Result<String, String> {
    let source = fs::read_to_string(path).map_err(|error| format!("{path}: {error}"))?;
    let tree = syntax::parse(&source).map_err(|error| format!("{path}:{error}"))?;
    Ok(tree.root_node().to_sexp())
}
