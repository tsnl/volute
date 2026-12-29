use std::path::Path;

use tree_sitter::{Language, Node, Parser, Tree, ffi::TSLanguage};

use crate::report::{Diagnostic, Place};

//
// Public API
//

pub struct Source<'s> {
    pub path: &'s Path,
    pub text: &'s str,
    pub tree: Tree,
}

pub fn parse<'s>(path: &'s Path, text: &'s str) -> Result<Source<'s>, Diagnostic> {
    let mut parser = Parser::new();
    parser.set_language(&language()).unwrap();
    let tree = parser.parse(text, None).unwrap();
    let source = Source { path, text, tree };
    match first_error(source.tree.root_node()) {
        Some(node) => Err(source.report("syntax-error", node, "this does not parse".to_string())),
        None => Ok(source),
    }
}

impl<'s> Source<'s> {
    pub fn text_of(&self, node: Node) -> &'s str {
        &self.text[node.byte_range()]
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
            path: self.path.to_path_buf(),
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
    FUNCTION = "function_definition",
    STRUCT = "struct_expr",
    ENUM = "enum_expr",
    NAME = "name_expr",
    INT = "int_expr",
    BOOL = "bool_expr",
    UNARY = "unary_expr",
    BINARY = "binary_expr",
    IF = "if_expr",
    MATCH = "match_expr",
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
