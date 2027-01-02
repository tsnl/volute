use std::fs;
use std::path::{Path, PathBuf};

/// The npm package that runs a program is the program and these.
const RUNTIME: [(&str, &str); 4] = [
    ("package.json", include_str!("../runtime/package.json")),
    ("main.mjs", include_str!("../runtime/main.mjs")),
    (
        "runtime/program.mjs",
        include_str!("../runtime/program.mjs"),
    ),
    ("runtime/node.mjs", include_str!("../runtime/node.mjs")),
];

/// Files of the same names are replaced, and others are left alone.
pub fn write(directory: &Path, program: &[u8]) -> Result<(), String> {
    write_file(&directory.join("program.wasm"), program)?;
    RUNTIME
        .iter()
        .try_for_each(|(path, text)| write_file(&directory.join(path), text.as_bytes()))
}

/// Writes what the kernel is asked to check beside the package, where a refusal leaves it to be looked at.
pub fn write_export(directory: &Path, export: &str) -> Result<PathBuf, String> {
    let path = directory.with_added_extension("ndjson");
    write_file(&path, export.as_bytes())?;
    Ok(path)
}

fn write_file(path: &Path, bytes: &[u8]) -> Result<(), String> {
    fs::create_dir_all(path.parent().unwrap())
        .and_then(|()| fs::write(path, bytes))
        .map_err(|error| format!("{}: {error}", path.display()))
}
