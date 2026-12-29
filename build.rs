const PARSER_DIRECTORY: &str = "tree-sitter-volute/src";

fn main() {
    println!("cargo::rerun-if-changed={PARSER_DIRECTORY}");
    cc::Build::new()
        .include(PARSER_DIRECTORY)
        .file(format!("{PARSER_DIRECTORY}/parser.c"))
        .compile("tree-sitter-volute");
}
