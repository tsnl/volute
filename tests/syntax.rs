use tree_sitter::Query;
use volute::syntax::{self, SyntaxError};

#[test]
fn parses_a_program() {
    let tree = syntax::parse(
        r#"
main () {IO} = print(fmt("{}\n", area(Shape.Circle { radius = 2 })));

Shape = enum { Circle { radius: i32 }, Empty };

area (shape: Shape) i32 = match (shape) {
  Shape.Circle { radius } => 3 * radius * radius,
  Shape.Empty => 0,
};
"#,
    )
    .unwrap();
    assert_eq!(tree.root_node().named_child_count(), 3);
}

#[test]
fn locates_the_first_syntax_error() {
    let source = "main () {IO} = print(greeting);\n\ngreeting = (\"λ\" + $);\nother = );\n";
    let error = syntax::parse(source).unwrap_err();
    assert_eq!(
        error,
        SyntaxError {
            line: 3,
            column: 19
        }
    );
}

#[test]
fn zed_highlights_name_nodes_of_the_grammar() {
    let highlights = include_str!("../editors/zed/languages/volute/highlights.scm");
    Query::new(&syntax::language(), highlights).unwrap();
}
