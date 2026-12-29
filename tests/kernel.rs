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
    let tampered = with_two_arguments_of_main_swapped(&export, 2, 3);
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::agrees(&tampered, 4), Err(refusal));
}

#[test]
fn agrees_only_with_each_arm_of_a_match_at_its_case() {
    let export = export_of(
        "Side := enum { Left, Right, Neither };
        main () i32 := match (Side.Right) { Side.Left => 3; Side.Right => 4; Side.Neither => 5; };",
    );
    assert_eq!(kernel::agrees(&export, 4), Ok(()));
    // The first argument is the type of the result.
    let tampered = with_two_arguments_of_main_swapped(&export, 1, 2);
    assert_eq!(kernel::agrees(&tampered, 3), Ok(()));
    let refusal = Refusal::Declaration("user.main.result".to_string());
    assert_eq!(kernel::agrees(&tampered, 4), Err(refusal));
}

#[test]
fn agrees_only_with_the_order_of_a_calls_arguments() {
    let export =
        export_of("subtract (a: i32, b: i32) i32 := a - b; main () i32 := subtract(10, 3);");
    assert_eq!(kernel::agrees(&export, 7), Ok(()));
    let tampered = with_two_arguments_of_main_swapped(&export, 0, 1);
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

/// A construction binds each value before it makes the struct of the variables.
#[test]
fn agrees_only_with_the_fields_that_a_construction_gives() {
    let export = export_of("P := {x: i32, y: i32}; main () i32 := P {x := 7, y := 3}.x;");
    assert_eq!(kernel::agrees(&export, 7), Ok(()));
    let mut lines = parsed(&export);
    let is_bound = |line: &usize| lines[*line]["letE"].is_object();
    let bound: Vec<usize> = (0..lines.len()).filter(is_bound).collect();
    let [y, x] = bound[..] else {
        panic!("a value is bound for each field")
    };
    let value = lines[x]["letE"]["value"].take();
    lines[x]["letE"]["value"] = lines[y]["letE"]["value"].take();
    lines[y]["letE"]["value"] = value;
    let tampered = written(&lines);
    assert_eq!(kernel::agrees(&tampered, 3), Ok(()));
    let refusal = Refusal::Declaration("user.main.result".to_string());
    assert_eq!(kernel::agrees(&tampered, 7), Err(refusal));
}

const COUNT: &str = "count (n: i32) i32 := if (n == 0) 0 else 1 + count(n - 1);";
const IS_EVEN: &str = "is_even (n: i32) bool := if (n == 0) true else is_odd(n - 1);
    is_odd (n: i32) bool := if (n == 0) false else is_even(n - 1);";

#[test]
fn accepts_functions_that_reach_themselves() {
    let itself = export_of(&format!("{COUNT} main () i32 := count(2);"));
    assert_eq!(kernel::check(&itself), Ok(()));
    let main = "main () i32 := if (is_even(2)) 1 else 0;";
    let each_other = export_of(&format!("{IS_EVEN} {main}"));
    assert_eq!(kernel::check(&each_other), Ok(()));
}

/// Else a function that never returns could prove anything.
#[test]
fn does_not_know_what_a_function_that_reaches_itself_gives() {
    let export = export_of(&format!("{COUNT} main () i32 := count(0);"));
    let refusal = Refusal::Declaration("user.main.result".to_string());
    assert_eq!(kernel::agrees(&export, 0), Err(refusal));
}

#[test]
fn refuses_a_body_at_a_type_that_it_does_not_have() {
    let export = export_of(&format!("{IS_EVEN} {COUNT} main () i32 := 0;"));
    let mut lines = parsed(&export);
    let bodies: Vec<usize> = (0..lines.len())
        .filter(|line| lines[*line]["def"].is_object())
        .collect();
    let [is_even, _, count, _] = bodies[..] else {
        panic!("there are four definitions")
    };
    assert_ne!(lines[count]["def"]["type"], lines[is_even]["def"]["type"]);
    lines[count]["def"]["type"] = lines[is_even]["def"]["type"].clone();
    let refusal = Refusal::Declaration("user.count.1".to_string());
    assert_eq!(kernel::check(&written(&lines)), Err(refusal));
}

#[test]
fn refuses_what_one_step_gives_in_the_place_of_what_another_does() {
    let export = export_of(
        "count () [io: IO] i32 := 1; test () [io: IO] bool := true;
        main () [io: IO] i32 := (n := count(); is_wanted := test(); if (is_wanted) n else 0);",
    );
    assert_eq!(kernel::check(&export), Ok(()));
    let mut lines = parsed(&export);
    let [count, test] = ["count", "test"].map(|name| line_of_constant(&lines, name));
    let name = lines[count]["const"]["name"].take();
    lines[count]["const"]["name"] = lines[test]["const"]["name"].take();
    lines[test]["const"]["name"] = name;
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::check(&written(&lines)), Err(refusal));
}

#[test]
fn refuses_a_case_at_another_argument_than_its_types() {
    let export = export_of(
        "Option (T: Type) Type := enum { None, Some {value: T} };
        main () i32 := (option: Option(i32) := Option.None; 42);",
    );
    assert_eq!(kernel::check(&export), Ok(()));
    let mut lines = parsed(&export);
    let none = lines[line_of_constant(&lines, "None")]["ie"].clone();
    let is_at_int32 = |line: &Value| line["app"] == json!({"fn": none, "arg": term_of("Int32")});
    let case = lines.iter().position(is_at_int32).unwrap();
    lines[case]["app"]["arg"] = term_of("Bool");
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::check(&written(&lines)), Err(refusal));
}

#[test]
fn refuses_a_call_at_another_type_than_its_argument_has() {
    let export = export_of("identity (x: T) {T: Type} T := x; main () i32 := identity(42);");
    assert_eq!(kernel::agrees(&export, 42), Ok(()));
    let mut lines = parsed(&export);
    let at_a_type = calls_of_main(&lines)[0];
    assert_eq!(lines[at_a_type]["app"]["arg"], term_of("Int32"));
    lines[at_a_type]["app"]["arg"] = term_of("Bool");
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::check(&written(&lines)), Err(refusal));
}

/// Else a pure function could give what a run gives, which may differ from one run to the next.
#[test]
fn refuses_a_step_as_the_value_of_a_pure_definition() {
    let export = export_of("count () [io: IO] i32 := 1; main () [io: IO] i32 := count();");
    assert_eq!(kernel::check(&export), Ok(()));
    let mut lines = parsed(&export);
    let mut main = lines.pop().unwrap();
    let is_its_type = |line: &&Value| line["ie"] == main["def"]["type"];
    let mut ty = lines.iter().find(is_its_type).unwrap().clone();
    ty["forallE"]["body"] = term_of("Int32");
    let terms = lines.iter().filter_map(|line| line["ie"].as_u64());
    ty["ie"] = json!(terms.max().unwrap() + 1);
    main["def"]["type"] = ty["ie"].clone();
    lines.extend([ty, main]);
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::check(&written(&lines)), Err(refusal));
}

/// `Volute.IO` is opaque, so nothing but what `main` is handed is an `IO`.
#[test]
fn refuses_the_value_of_unit_as_an_io() {
    let export = export_of("main () [io: IO] unit := put(\"\");");
    assert_eq!(kernel::check(&export), Ok(()));
    let mut lines = parsed(&export);
    let call = lines.iter().rposition(|line| line["app"].is_object());
    lines[call.unwrap()]["app"]["arg"] = term_of("Unit.unit");
    let refusal = Refusal::Declaration("user.main".to_string());
    assert_eq!(kernel::check(&written(&lines)), Err(refusal));
}

/// No program can look into a text yet, so none shows what the kernel is told of its bytes.
#[test]
fn a_text_is_its_length_and_its_bytes_with_the_first_lowest() {
    let zeros = "\\0".repeat(998);
    let export = export_of(&format!("text := \"ab{zeros}\"; main () i32 := 0;"));
    let numbers: Vec<Value> = parsed(&export)
        .iter()
        .map(|line| line["natVal"].clone())
        .collect();
    for number in [1000, 0x6261] {
        assert!(numbers.contains(&json!(number.to_string())), "{number}");
    }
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

/// The line of the constant whose name ends in this.
fn line_of_constant(lines: &[Value], name: &str) -> usize {
    let is_named = |line: &&Value| line["str"]["str"] == name;
    let number = &lines.iter().find(is_named).unwrap()["in"];
    let is_constant = |line: &Value| line["const"]["name"] == *number;
    lines.iter().position(is_constant).unwrap()
}

fn with_two_arguments_of_main_swapped(export: &str, first: usize, second: usize) -> String {
    let mut lines = parsed(export);
    let calls = calls_of_main(&lines);
    let [first, second] = [calls[first], calls[second]];
    let argument = lines[first]["app"]["arg"].take();
    lines[first]["app"]["arg"] = lines[second]["app"]["arg"].take();
    lines[second]["app"]["arg"] = argument;
    written(&lines)
}

fn written(lines: &[Value]) -> String {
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
