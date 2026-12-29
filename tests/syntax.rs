use std::path::Path;

use tree_sitter::Query;
use volute::report::Diagnostic;
use volute::syntax::{self, kind};

#[test]
fn parses_every_form() {
    assert!(parse(include_str!("syntax/every_form.volute")).is_ok());
}

#[test]
fn refuses_each_line_of_what_the_language_cut() {
    let cut = include_str!("syntax/cut.volute");
    let files = cut
        .lines()
        .filter(|line| !line.is_empty() && !line.starts_with('#'));
    for file in files {
        assert!(parse(file).is_err(), "parsed: {file}");
    }
}

#[test]
fn locates_the_first_syntax_error() {
    let source =
        "main () [io: IO] unit := put(greeting);\n\ngreeting := (\"λ\" + $);\nother := );\n";
    let error = parse(source).unwrap_err();
    assert_eq!((error.place.line, error.place.column), (3, 20));
}

#[test]
fn every_kind_the_compiler_names_is_in_the_grammar() {
    for kind in kind::ALL {
        let is_named = true;
        assert_ne!(
            syntax::language().id_for_node_kind(kind, is_named),
            0,
            "{kind}"
        );
    }
}

#[test]
fn zed_highlights_name_nodes_of_the_grammar() {
    let highlights = include_str!("../editors/zed/languages/volute/highlights.scm");
    Query::new(&syntax::language(), highlights).unwrap();
}

fn parse(text: &str) -> Result<(), Diagnostic> {
    syntax::parse("user", Path::new("test.volute"), text).map(|_| ())
}
