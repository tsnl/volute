use std::path::{Path, PathBuf};

use tree_sitter::{Language, Node, Parser, Tree, ffi::TSLanguage};

use crate::report::{Diagnostic, Place};

//
// Public API
//

pub struct Source {
    /// What the kernel calls the module that this is.
    pub module: String,
    pub path: PathBuf,
    pub text: String,
    pub tree: Tree,
    /// Whether the text is the compiler's own.
    pub supplied: bool,
}

pub fn parse(module: &str, path: &Path, text: &str) -> Result<Source, Diagnostic> {
    let mut parser = Parser::new();
    parser.set_language(&language()).unwrap();
    let tree = parser.parse(text, None).unwrap();
    let source = Source {
        module: module.to_string(),
        path: path.to_path_buf(),
        text: text.to_string(),
        tree,
        supplied: false,
    };
    match first_error(source.tree.root_node()) {
        Some(node) => Err(source.report("syntax-error", node, "this does not parse".to_string())),
        None => Ok(source),
    }
}

impl Source {
    pub fn text_of(&self, node: Node) -> &str {
        &self.text[node.byte_range()]
    }

    pub fn texts_of(&self, path: &[Node]) -> Vec<&str> {
        path.iter().map(|name| self.text_of(*name)).collect()
    }

    /// The text that a literal says, which stands between its quotes.
    pub fn text_in(&self, literal: Node) -> Result<String, Diagnostic> {
        let written = self.text_of(literal);
        let mut rest = &written[1..written.len() - 1];
        let mut text = String::new();
        while let Some((plain, escaped)) = rest.split_once('\\') {
            let Some((character, length)) = escape(escaped) else {
                let character = escaped.chars().next().unwrap();
                let message = format!("`\\{character}` is not an escape here");
                return Err(self.report("unknown-escape", literal, message));
            };
            text += plain;
            text.push(character);
            rest = &escaped[length..];
        }
        Ok(text + rest)
    }

    pub fn report(&self, id: &'static str, node: Node, message: String) -> Diagnostic {
        let place = self.place(node);
        Diagnostic { id, place, message }
    }

    pub fn not_yet(&self, node: Node) -> Diagnostic {
        let message = format!("the compiler does not handle this `{}` yet", node.kind());
        self.report("not-yet", node, message)
    }

    pub fn duplicate(&self, name: Node) -> Diagnostic {
        let message = format!("`{}` is already defined", self.text_of(name));
        self.report("duplicate-name", name, message)
    }

    pub fn place(&self, node: Node) -> Place {
        let start = node.start_position();
        let line_start = node.start_byte() - start.column;
        Place {
            path: self.path.clone(),
            line: start.row + 1,
            column: self.text[line_start..node.start_byte()].chars().count() + 1,
        }
    }
}

pub fn field<'t>(node: Node<'t>, name: &str) -> Node<'t> {
    node.child_by_field_name(name).unwrap()
}

pub fn fields<'t>(node: Node<'t>, name: &str) -> Vec<Node<'t>> {
    node.children_by_field_name(name, &mut node.walk())
        .collect()
}

/// The names of `shapes.Shape.Circle`, or none if this is anything but names.
pub fn path(node: Node) -> Vec<Node> {
    match node.kind() {
        kind::NAME => vec![node],
        kind::FIELD => match path(field(node, "receiver")) {
            path if path.is_empty() => path,
            path => [path, vec![field(node, "member")]].concat(),
        },
        // A comment is a named child too.
        kind::PATH | kind::MODULE_PATH => {
            let mut parts = node.walk();
            let names = node.named_children(&mut parts);
            names.filter(|child| !child.is_extra()).collect()
        }
        _ => vec![],
    }
}

/// What stands in these parentheses, if they hold an expression and bind nothing.
pub fn unparenthesised(node: Node) -> Node {
    match node.child_by_field_name("result") {
        Some(result) if node.kind() == kind::BLOCK && fields(node, "statement").is_empty() => {
            unparenthesised(result)
        }
        _ => node,
    }
}

pub fn language() -> Language {
    unsafe { Language::from_raw(tree_sitter_volute()) }
}

//
// The kinds of node that the compiler asks for by name
//

macro_rules! kinds {
    ($($name:ident = $kind:literal,)*) => {
        pub mod kind {
            $(pub const $name: &str = $kind;)*
            pub const ALL: &[&str] = &[$($name),*];
        }
    };
}

kinds! {
    BINDING = "binding",
    IMPL = "impl_binding",
    FUNCTION = "function_definition",
    EXTERN = "extern_expr",
    FN = "fn_expr",
    FIELD_FUNCTION = "field_function",
    STRUCT = "struct_expr",
    ENUM = "enum_expr",
    NAME = "name_expr",
    INT = "int_expr",
    BOOL = "bool_expr",
    TEXT = "string_expr",
    UNARY = "unary_expr",
    BINARY = "binary_expr",
    IF = "if_expr",
    MATCH = "match_expr",
    PATH = "path",
    MODULE_PATH = "module_path",
    REST = "hole",
    BLOCK = "block_expr",
    CALL = "call_expr",
    CONSTRUCTION = "construction_expr",
    RECORD = "record_expr",
    FIELD = "field_expr",
    LOCAL = "local_binding",
    DISCARD = "discard",
}

//
// Escapes
//

/// The character that the escape after a backslash says, and how many bytes the escape is.
fn escape(escaped: &str) -> Option<(char, usize)> {
    let character = match escaped.as_bytes()[0] {
        b'n' => '\n',
        b'r' => '\r',
        b't' => '\t',
        b'0' => '\0',
        b'\\' => '\\',
        b'"' => '"',
        b'u' => {
            let (digits, _) = escaped.strip_prefix("u{")?.split_once('}')?;
            let is_number = digits.bytes().all(|digit| digit.is_ascii_hexdigit());
            let number = u32::from_str_radix(digits, 16).ok().filter(|_| is_number)?;
            return Some((char::from_u32(number)?, digits.len() + "u{}".len()));
        }
        _ => return None,
    };
    Some((character, 1))
}

//
// The first error of a tree
//

fn first_error(root: Node) -> Option<Node> {
    let mut node = root.has_error().then_some(root)?;
    while let Some(child) = first_erring_child(node) {
        node = child;
    }
    Some(node)
}

fn first_erring_child(node: Node) -> Option<Node> {
    node.children(&mut node.walk()).find(Node::has_error)
}

//
// The generated parser
//

unsafe extern "C" {
    fn tree_sitter_volute() -> *const TSLanguage;
}
