use std::fmt;

use tree_sitter::{Language, Node, Parser, Tree, ffi::TSLanguage};

//
// Public API
//

pub fn parse(source: &str) -> Result<Tree, SyntaxError> {
    let mut parser = Parser::new();
    parser.set_language(&language()).unwrap();
    let tree = parser.parse(source, None).unwrap();
    match first_error(tree.root_node()) {
        Some(node) => Err(SyntaxError::at(node, source)),
        None => Ok(tree),
    }
}

pub fn language() -> Language {
    unsafe { Language::from_raw(tree_sitter_volute()) }
}

/// Lines and columns count from one, and columns count characters.
#[derive(Debug, PartialEq)]
pub struct SyntaxError {
    pub line: usize,
    pub column: usize,
}

//
// Errors
//

impl SyntaxError {
    fn at(node: Node, source: &str) -> Self {
        let start = node.start_position();
        let line_start = node.start_byte() - start.column;
        SyntaxError {
            line: start.row + 1,
            column: source[line_start..node.start_byte()].chars().count() + 1,
        }
    }
}

impl fmt::Display for SyntaxError {
    fn fmt(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
        write!(formatter, "{}:{}: syntax error", self.line, self.column)
    }
}

fn first_error(node: Node) -> Option<Node> {
    if !node.has_error() {
        return None;
    }
    let child_error = node.children(&mut node.walk()).find_map(first_error);
    child_error.or(Some(node))
}

//
// The generated parser
//

unsafe extern "C" {
    fn tree_sitter_volute() -> *const TSLanguage;
}
