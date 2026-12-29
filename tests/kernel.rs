use std::iter::successors;
use std::path::Path;

use serde_json::{Value, json};
use volute::kernel::{self, Refusal};
use volute::{elab, lean, syntax};

#[test]
fn refuses_main_at_a_type_that_its_value_does_not_have() {
    let export = export_of("main () i32 := 42;");
    let stated = format!(r#""type":{}"#, term_of("Int32"));
    let tampered = export.replace(&stated, &format!(r#""type":{}"#, term_of("Nat")));
    assert_ne!(tampered, export);
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::check(&tampered), Err(refusal));
}

#[test]
fn agrees_only_with_the_number_that_main_gives() {
    let export = export_of("main () i32 := 42;");
    assert_eq!(kernel::agrees(&export, 42), Ok(()));
    let refusal = Refusal::Declaration("user.main.result".to_string());
    assert_eq!(kernel::agrees(&export, 43), Err(refusal));
}

#[test]
fn agrees_with_neither_arm_of_an_if_in_the_place_of_the_other() {
    let export = export_of("main () i32 := if (1 < 2) 3 else 4;");
    assert_eq!(kernel::agrees(&export, 3), Ok(()));
    let tampered = with_the_last_arguments_of_main_swapped(&export);
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::agrees(&tampered, 4), Err(refusal));
}

#[test]
fn agrees_only_with_the_order_of_a_calls_arguments() {
    let export =
        export_of("subtract (a: i32, b: i32) i32 := a - b; main () i32 := subtract(10, 3);");
    assert_eq!(kernel::agrees(&export, 7), Ok(()));
    let tampered = with_the_last_arguments_of_main_swapped(&export);
    assert_eq!(kernel::agrees(&tampered, -7), Ok(()));
    let refusal = Refusal::Declaration("user.main.result".to_string());
    assert_eq!(kernel::agrees(&tampered, 7), Err(refusal));
}

#[test]
fn agrees_only_with_the_comparison_that_main_makes() {
    let export = export_of("main () i32 := if (2 < 2) 3 else 4;");
    assert_eq!(kernel::agrees(&export, 4), Ok(()));
    let named = |name| format!(r#""name":{},"us""#, name_of(name));
    let tampered = export.replace(&named("Volute.i32.lt"), &named("Volute.i32.le"));
    assert_ne!(tampered, export);
    let refusal = Refusal::Declaration("user.main.result".to_string());
    assert_eq!(kernel::agrees(&tampered, 4), Err(refusal));
}

#[test]
fn the_base_stays_under_two_megabytes() {
    assert!(lean::BASE.len() < 2_000_000);
}

fn export_of(program: &str) -> String {
    let source = syntax::parse(Path::new("main.volute"), program).unwrap();
    lean::export(&elab::elaborate(&source).unwrap())
}

fn parsed(lines: &str) -> Vec<Value> {
    let lines = lines.lines();
    lines
        .map(|line| serde_json::from_str(line).unwrap())
        .collect()
}

fn with_the_last_arguments_of_main_swapped(export: &str) -> String {
    let mut lines = parsed(export);
    let [.., first, second] = calls_of_main(&lines)[..] else {
        panic!("`main` is a call of fewer than two arguments")
    };
    let argument = lines[first]["app"]["arg"].take();
    lines[first]["app"]["arg"] = lines[second]["app"]["arg"].take();
    lines[second]["app"]["arg"] = argument;
    lines.iter().map(|line| format!("{line}\n")).collect()
}

/// The lines of the calls that `main` is, one for each argument, the first argument's first.
fn calls_of_main(lines: &[Value]) -> Vec<usize> {
    let line_of = |term: &Value| lines.iter().position(|line| line["ie"] == *term);
    let main = &lines.last().unwrap()["def"]["value"];
    let called = |line: &usize| line_of(&lines[*line]["app"]["fn"]);
    let mut calls: Vec<usize> = successors(line_of(main), called)
        .take_while(|line| lines[*line]["app"].is_object())
        .collect();
    calls.reverse();
    calls
}

/// The number that the base gives this name.
fn name_of(name: &str) -> Value {
    let base = parsed(lean::BASE);
    let part = |prefix, part| json!({"pre": prefix, "str": part});
    name.split('.').fold(json!(0), |prefix, text| {
        let node = part(prefix, text);
        base.iter().find(|line| line["str"] == node).unwrap()["in"].clone()
    })
}

/// The number that the base gives the constant of this name.
fn term_of(name: &str) -> Value {
    let node = json!({"name": name_of(name), "us": []});
    let base = parsed(lean::BASE);
    base.iter().find(|line| line["const"] == node).unwrap()["ie"].clone()
}
