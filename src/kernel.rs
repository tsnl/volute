use std::error::Error;

use nanoda_lib::parser::parse_export_file;

/// Checks declarations written in Lean's export format. nanoda says no in
/// three ways: an unreadable export is an error, a declaration it refuses is a
/// panic, and an export it does not support, such as one that writes the same
/// name, level or term twice, ends the process with status 2.
pub fn check(export: &str) -> Result<(), Box<dyn Error>> {
    let no_axioms = serde_json::from_str("{}")?;
    let (declarations, _) = parse_export_file(export.as_bytes(), no_axioms)?;
    declarations.check_all_declars();
    Ok(())
}
