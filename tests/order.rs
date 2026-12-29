//! The order of pure calls, which no program can show until one of them can stop it.

use std::path::Path;

use volute::ir::{Body, Statement, Value};
use volute::{elab, specialize, syntax};

#[test]
fn a_comparison_computes_its_left_side_first() {
    for operator in ["<", "<=", ">", ">=", "==", "!="] {
        let called = calls_of_the_last_function(&format!(
            "main () i32 := 0; one () i32 := 1; two () i32 := 2;
            compared () bool := one() {operator} two();"
        ));
        let [one, two] = called[..] else {
            panic!("two functions are called")
        };
        assert!(one < two, "{operator}");
    }
}

/// The numbers of the functions called, in the order of the calls.
fn calls_of_the_last_function(program: &str) -> Vec<usize> {
    let source = syntax::parse(Path::new("main.volute"), program).unwrap();
    let program = specialize::specialize(&elab::elaborate(&source).unwrap());
    let Some(Body::Block(block)) = program.functions.last().map(|it| &it.body) else {
        panic!("the last function is the program's")
    };
    let calls = block.iter().filter_map(|statement| match statement {
        Statement::Let(_, Value::Call(function, _)) => Some(function.0),
        _ => None,
    });
    calls.collect()
}
