use std::fs;
use std::path::{Path, PathBuf};

use tree_sitter::Node;

use crate::report::Diagnostic;
use crate::syntax::{self, Source, fields, path};

//
// Public API
//

pub const PRELUDE: &str = "prelude";

/// The file that the compiler is given.
pub const GIVEN: &str = "user";

/// The prelude, the given file of this text, and every module that it reaches by imports. Each is there once and comes
/// after those that it imports, so the given file is last.
pub fn read(file: &Path, text: &str) -> Result<Vec<Source>, Diagnostic> {
    let prelude = include_str!("../prelude.volute");
    let mut reader = Reader {
        directory: file.parent().unwrap(),
        open: Vec::new(),
        read: vec![supplied(PRELUDE, "prelude.volute", prelude)?],
    };
    reader.add(syntax::parse(GIVEN, file, text)?)?;
    Ok(reader.read)
}

pub fn text_of_file(file: &Path) -> Result<String, String> {
    fs::read_to_string(file).map_err(|error| format!("{}: {error}", file.display()))
}

/// The path of each module that a file imports, and the module. With `/` between its names it is one name to the kernel.
pub fn imports(source: &Source) -> Vec<(Vec<Node<'_>>, String)> {
    let import = source.tree.root_node().child_by_field_name("import");
    let modules = import.map_or(vec![], |import| fields(import, "module"));
    let paths = modules.into_iter().map(path);
    let imports = paths.map(|path| {
        let module = [vec![GIVEN], source.texts_of(&path)].concat().join("/");
        (path, module)
    });
    imports.collect()
}

//
// What the compiler supplies
//

/// Each is found by its path where the program has no file of its own there.
const LIBRARY: [(&str, &str); 2] = [
    ("arc.volute", include_str!("../library/arc.volute")),
    ("laws.volute", include_str!("../library/laws.volute")),
];

fn supplied(module: &str, path: &str, text: &str) -> Result<Source, Diagnostic> {
    let source = syntax::parse(module, Path::new(path), text)?;
    Ok(Source {
        supplied: true,
        ..source
    })
}

//
// Reading: depth first, so that what a module imports is read before it
//

struct Reader<'p> {
    /// The given file's, where every import of every module starts.
    directory: &'p Path,
    /// The files of the modules being read, each of which imports the next.
    open: Vec<PathBuf>,
    read: Vec<Source>,
}

impl Reader<'_> {
    fn add(&mut self, source: Source) -> Result<(), Diagnostic> {
        self.open.push(source.path.clone());
        for (path, module) in imports(&source) {
            let named: PathBuf = source.texts_of(&path).iter().collect();
            let named = named.with_extension("volute");
            let file = self.directory.join(&named);
            if let Some(start) = self.open.iter().position(|it| *it == file) {
                let message = self.cycle(&self.open[start..]);
                return Err(source.report("import-cycle", path[0], message));
            }
            if self.read.iter().any(|it| it.module == module) {
                continue;
            }
            let is_there = |(path, _): &&(&str, &str)| !file.exists() && Path::new(path) == named;
            let imported = match LIBRARY.iter().find(is_there) {
                Some((path, text)) => supplied(&module, &format!("library/{path}"), text)?,
                None => {
                    let text = text_of_file(&file).map_err(|error| {
                        let message = format!("no module is read here: {error}");
                        source.report("unknown-module", path[0], message)
                    })?;
                    syntax::parse(&module, &file, &text)?
                }
            };
            self.add(imported)?;
        }
        self.open.pop();
        self.read.push(source);
        Ok(())
    }

    fn cycle(&self, files: &[PathBuf]) -> String {
        let named = |file: &PathBuf| {
            let file = file.strip_prefix(self.directory).unwrap();
            format!("`{}`", file.display())
        };
        let chain: Vec<String> = files.iter().chain(&files[..1]).map(named).collect();
        let (first, imported) = (&chain[0], chain[1..].join(", which imports "));
        format!("{first} imports {imported}")
    }
}
