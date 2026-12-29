use std::path::Path;

use serde_json::{Value, json};
use volute::kernel::{self, Refusal};
use volute::{elab, lean, syntax};

#[test]
fn refuses_main_at_a_type_that_its_value_does_not_have() {
    let export = export_of_main();
    let stated = format!(r#""type":{}"#, term_of("Int32"));
    let tampered = export.replace(&stated, &format!(r#""type":{}"#, term_of("Nat")));
    assert_ne!(tampered, export);
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::check(&tampered), Err(refusal));
}

#[test]
fn agrees_only_with_the_number_that_main_gives() {
    let export = export_of_main();
    assert_eq!(kernel::agrees(&export, 42), Ok(()));
    let refusal = Refusal::Declaration("user.main.result".to_string());
    assert_eq!(kernel::agrees(&export, 43), Err(refusal));
}

#[test]
fn the_base_stays_under_two_megabytes() {
    assert!(lean::BASE.len() < 2_000_000);
}

fn export_of_main() -> String {
    let source = syntax::parse(Path::new("main.volute"), "main () i32 := 42;").unwrap();
    lean::export(&elab::elaborate(&source).unwrap())
}

/// The number that the base gives the constant of this name.
fn term_of(name: &str) -> Value {
    let lines = lean::BASE.lines();
    let nodes: Vec<Value> = lines
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    let find = |key: &str, node: Value| nodes.iter().find(|line| line[key] == node).unwrap();
    let name = &find("str", json!({"pre": 0, "str": name}))["in"];
    find("const", json!({"name": name, "us": []}))["ie"].clone()
}
