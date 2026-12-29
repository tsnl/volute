use tree_sitter::Node;

use crate::core::{Builtin, Definition, Id, Program, Term};
use crate::report::Diagnostic;
use crate::syntax::{Source, kind};

//
// Public API
//

pub fn elaborate(source: &Source) -> Result<Program, Diagnostic> {
    let file = source.tree.root_node();
    if let Some(import) = file.child_by_field_name("import") {
        return Err(not_yet(source, import));
    }
    let mut cursor = file.walk();
    let items: Vec<Node> = file.children_by_field_name("item", &mut cursor).collect();
    let Some(main) = items.iter().find(|item| is_main(source, **item)) else {
        return Err(source.report("missing-main", file, "no `main` is defined".to_string()));
    };
    if let Some(other) = items.iter().find(|item| *item != main) {
        return Err(not_yet(source, *other));
    }
    Ok(Program {
        definitions: vec![definition(source, *main)?],
        main: Id(0),
    })
}

//
// Definitions
//

fn is_main(source: &Source, item: Node) -> bool {
    item.kind() == kind::BINDING && source.text_of(field(item, "name")) == "main"
}

fn definition(source: &Source, binding: Node) -> Result<Definition, Diagnostic> {
    let function = field(binding, "value");
    if function.kind() != kind::FUNCTION {
        return Err(not_yet(source, function));
    }
    let parameter = field(function, "round").child_by_field_name("param");
    let handlers = function.child_by_field_name("handlers");
    let inferred = function.child_by_field_name("inferred");
    if let Some(unsupported) = parameter.or(handlers).or(inferred) {
        return Err(not_yet(source, unsupported));
    }
    let ty = type_named(source, field(function, "result"))?;
    let value = check(source, field(function, "body"), ty)?;
    Ok(Definition {
        name: source.text_of(field(binding, "name")).to_string(),
        ty: Term::Builtin(ty),
        value,
    })
}

//
// Types and values
//

fn type_named(source: &Source, node: Node) -> Result<Builtin, Diagnostic> {
    match (node.kind(), source.text_of(node)) {
        (kind::NAME, "i32") => Ok(Builtin::I32),
        _ => Err(not_yet(source, node)),
    }
}

fn check(source: &Source, node: Node, expected: Builtin) -> Result<Term, Diagnostic> {
    match node.kind() {
        kind::INT => literal(source, node, expected),
        kind::BOOL => Err(mismatch(source, node, expected)),
        _ => Err(not_yet(source, node)),
    }
}

fn literal(source: &Source, node: Node, ty: Builtin) -> Result<Term, Diagnostic> {
    match source.text_of(node).parse() {
        Ok(number) if number <= greatest(ty) => Ok(Term::Number(number, ty)),
        _ => Err(mismatch(source, node, ty)),
    }
}

fn greatest(ty: Builtin) -> u128 {
    match ty {
        Builtin::I32 => i32::MAX as u128,
    }
}

fn field<'t>(node: Node<'t>, name: &str) -> Node<'t> {
    node.child_by_field_name(name).unwrap()
}

//
// Diagnostics
//

fn mismatch(source: &Source, node: Node, expected: Builtin) -> Diagnostic {
    let expected = match expected {
        Builtin::I32 => "i32",
    };
    let message = format!("`{}` is not an `{expected}`", source.text_of(node));
    source.report("type-mismatch", node, message)
}

fn not_yet(source: &Source, node: Node) -> Diagnostic {
    let message = format!("the compiler does not handle this `{}` yet", node.kind());
    source.report("not-yet", node, message)
}
