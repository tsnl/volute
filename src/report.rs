use std::error::Error;
use std::fmt;
use std::path::PathBuf;

/// What the compiler has to say about a program. The id names the kind of mistake and never changes; the message
/// is for the reader.
#[derive(Debug)]
pub struct Diagnostic {
    pub id: &'static str,
    pub place: Place,
    pub message: String,
}

/// Lines and columns count from one, and columns count characters.
#[derive(Clone, Debug)]
pub struct Place {
    pub path: PathBuf,
    pub line: usize,
    pub column: usize,
}

impl Error for Diagnostic {}

impl fmt::Display for Diagnostic {
    fn fmt(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
        let Place { path, line, column } = &self.place;
        let (path, id, message) = (path.display(), self.id, &self.message);
        write!(formatter, "{path}:{line}:{column}: error[{id}]: {message}")
    }
}
