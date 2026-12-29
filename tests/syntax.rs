use tree_sitter::Query;
use volute::syntax::{self, SyntaxError};

#[test]
fn parses_every_form() {
    syntax::parse(include_str!("syntax/every_form.volute")).unwrap();
}

#[test]
fn refuses_each_line_of_what_the_language_cut() {
    let cut = include_str!("syntax/cut.volute");
    let files = cut
        .lines()
        .filter(|line| !line.is_empty() && !line.starts_with('#'));
    for file in files {
        assert!(syntax::parse(file).is_err(), "parsed: {file}");
    }
}

#[test]
fn locates_the_first_syntax_error() {
    let source =
        "main () [io: IO] unit := put(greeting);\n\ngreeting := (\"λ\" + $);\nother := );\n";
    let error = syntax::parse(source).unwrap_err();
    assert_eq!(
        error,
        SyntaxError {
            line: 3,
            column: 20
        }
    );
}

#[test]
fn zed_highlights_name_nodes_of_the_grammar() {
    let highlights = include_str!("../editors/zed/languages/volute/highlights.scm");
    Query::new(&syntax::language(), highlights).unwrap();
}
