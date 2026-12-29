use std::fs;
use std::path::{Path, PathBuf};

use serde_json::json;

//
// Public API
//

/// Writes an npm package that runs the program. Files of the same names are replaced, and others are left alone.
pub fn write(directory: &Path, program: &[u8]) -> Result<(), String> {
    let manifest = json!({
        "name": name(directory)?,
        "private": true,
        "type": "module",
        "bin": "main.mjs",
        "engines": {"node": ">=24"},
        "dependencies": {},
    });
    write_file(
        &directory.join("package.json"),
        format!("{manifest:#}\n").as_bytes(),
    )?;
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

//
// Files
//

const RUNTIME: [(&str, &str); 3] = [
    ("main.mjs", include_str!("../runtime/main.mjs")),
    (
        "runtime/program.mjs",
        include_str!("../runtime/program.mjs"),
    ),
    ("runtime/node.mjs", include_str!("../runtime/node.mjs")),
];

fn name(directory: &Path) -> Result<&str, String> {
    let name = directory.file_name().and_then(|name| name.to_str());
    name.ok_or_else(|| {
        format!(
            "{}: a package needs a directory with a name",
            directory.display()
        )
    })
}

fn write_file(path: &Path, bytes: &[u8]) -> Result<(), String> {
    fs::create_dir_all(path.parent().unwrap())
        .and_then(|()| fs::write(path, bytes))
        .map_err(|error| format!("{}: {error}", path.display()))
}
