//! The order of pure calls, which no program can show until one of them can stop it.

use std::path::Path;

use volute::ir::{Body, FunctionId, Statement, Value};
use volute::{elab, modules, specialize};

#[test]
fn a_comparison_computes_its_left_side_first() {
    for operator in ["<", "<=", ">", ">=", "==", "!="] {
        let called = calls_of_main(&format!(
            "one () i32 := 1; two () i32 := 2;
            main () i32 := if (one() {operator} two()) 0 else 0;"
        ));
        assert_eq!(called, [1, 2], "{operator}");
    }
}

/// The number that each function called gives, in the order of the calls.
fn calls_of_main(program: &str) -> Vec<u64> {
    let modules = modules::read(Path::new("main.volute"), program).unwrap();
    let program = specialize::specialize(&elab::elaborate(&modules).unwrap()).unwrap();
    let block = |function: FunctionId| match &program.functions[function.0].body {
        Body::Block(block) => block,
        Body::Host { .. } => panic!("the function is the program's"),
    };
    let calls = block(program.main).iter();
    let calls = calls.filter_map(|statement| match statement {
        Statement::Let(_, Value::Call(function, _)) => Some(block(*function)),
        _ => None,
    });
    let given = calls.map(|called| match called[0] {
        Statement::Let(_, Value::Number(number)) => number,
        _ => panic!("the function gives a number"),
    });
    given.collect()
}
