use std::iter::successors;
use std::path::Path;
use std::time::Duration;

use serde_json::{Value, json};
use volute::kernel::{self, Refusal};
use volute::{elab, lean, modules};

#[test]
fn refuses_main_at_a_type_that_its_value_does_not_have() {
    let mut lines = parsed(&export_of("main () i32 := 42;"));
    let main = lines.last_mut().unwrap();
    assert_eq!(main["def"]["type"], term_of("Int32"));
    main["def"]["type"] = term_of("Nat");
    assert_eq!(kernel::check(&written(&lines)), refused("user.main"));
}

#[test]
fn names_the_first_of_the_declarations_that_it_refuses() {
    let functions = ('a'..='z').map(|name| format!("{name} () i32 := 1;"));
    let calls: Vec<String> = ('a'..='z').map(|name| format!("{name}()")).collect();
    let main = format!("main () i32 := {};", calls.join(" + "));
    let mut lines = parsed(&export_of(&functions.chain([main]).collect::<String>()));
    let [stated, wrong] = ["Int32", "Nat"].map(term_of);
    let lines_of_types = lines.iter_mut().map(|line| line.pointer_mut("/def/type"));
    for ty in lines_of_types.flatten().filter(|ty| **ty == stated) {
        *ty = wrong.clone();
    }
    assert_eq!(kernel::check(&written(&lines)), refused("user.a"));
}

/// To find what `main` gives takes 2^40 steps.
#[test]
fn names_the_declaration_that_it_has_no_answer_on() {
    let twice = (1..=40).map(|n| format!("f{n} (x: i32) i32 := f{0}(f{0}(x));", n - 1));
    let functions: String = twice.collect();
    let export = export_of(&format!(
        "f0 (x: i32) i32 := x * 3 + 1; {functions} main () i32 := f40(1);"
    ));
    let asked = [&*export, &lean::main_gives(&export, 1)].concat();
    let refusal = Refusal::NoAnswerOn("user.main.result".to_string());
    let second = Duration::from_secs(1);
    assert_eq!(kernel::check_within(second, &asked), Err(refusal));
}

#[test]
fn agrees_only_with_the_number_that_main_gives() {
    let export = export_of("main () i32 := 42;");
    assert_eq!(kernel::agrees(&export, 42), Ok(()));
    assert_eq!(kernel::agrees(&export, 43), refused("user.main.result"));
}

#[test]
fn agrees_with_neither_arm_of_an_if_in_the_place_of_the_other() {
    let export = export_of("main () i32 := if (1 < 2) 3 else 4;");
    assert_eq!(kernel::agrees(&export, 3), Ok(()));
    let tampered = with_two_arguments_of_main_swapped(&export, 2, 3);
    assert_eq!(kernel::agrees(&tampered, 4), refused("user.main"));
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
    assert_eq!(kernel::agrees(&tampered, 4), refused("user.main.result"));
}

#[test]
fn agrees_only_with_the_order_of_a_calls_arguments() {
    let export =
        export_of("subtract (a: i32, b: i32) i32 := a - b; main () i32 := subtract(10, 3);");
    assert_eq!(kernel::agrees(&export, 7), Ok(()));
    let tampered = with_two_arguments_of_main_swapped(&export, 0, 1);
    assert_eq!(kernel::agrees(&tampered, -7), Ok(()));
    assert_eq!(kernel::agrees(&tampered, 7), refused("user.main.result"));
}

/// A row of `primitives` is only a claim, so the wrong constant of the right type is found by what `main` gives.
#[test]
fn agrees_only_with_what_an_extern_of_the_compilers_is_in_the_base() {
    let export = export_of("main () i32 := if (2 < 2) 3 else 4;");
    assert_eq!(kernel::agrees(&export, 4), Ok(()));
    let tampered = with_two_values_swapped(&export, "prelude.i32_lt", "prelude.i32_le");
    assert_eq!(kernel::agrees(&tampered, 3), Ok(()));
    assert_eq!(kernel::agrees(&tampered, 4), refused("user.main.result"));
}

#[test]
fn refuses_an_extern_of_the_compilers_at_another_type_than_the_bases() {
    let export = export_of("main () i32 := 0;");
    let tampered = with_two_values_swapped(&export, "prelude.i32_lt", "prelude.i32_add");
    assert_eq!(kernel::check(&tampered), refused("prelude.i32_add"));
}

/// Search is not trusted, but another instance of the same class has the right type.
#[test]
fn agrees_only_with_the_instance_that_a_call_is_given() {
    let export = export_of(
        "Size (T: Type) Type := {size: Fn (T) i32};
        impl one: Size(i32) := {size (it) := it + 1};
        impl two: Size(i32) := {size (it) := it + 2};
        size (it: T, by: Size(T)) {T: Type} i32 := by.size(it);
        main () i32 := size(0, one) * 10 + size(0, two);",
    );
    assert_eq!(kernel::agrees(&export, 12), Ok(()));
    let tampered = with_two_constants_swapped(&export, "user.one", "user.two");
    assert_eq!(kernel::agrees(&tampered, 21), Ok(()));
    assert_eq!(kernel::agrees(&tampered, 12), refused("user.main.result"));
}

/// A construction binds each value before it makes the struct of the variables.
#[test]
fn agrees_only_with_the_fields_that_a_construction_gives() {
    let export = export_of("P := {x: i32, y: i32}; main () i32 := P {x := 7, y := 3}.x;");
    assert_eq!(kernel::agrees(&export, 7), Ok(()));
    let mut lines = parsed(&export);
    let is_bound = |line: &usize| lines[*line]["letE"].is_object();
    let bound: Vec<usize> = (0..lines.len()).filter(is_bound).collect();
    let [y, x, _] = bound[..] else {
        panic!("a value is bound for each field, and then the struct that one is read of")
    };
    let value = lines[x]["letE"]["value"].take();
    lines[x]["letE"]["value"] = lines[y]["letE"]["value"].take();
    lines[y]["letE"]["value"] = value;
    let tampered = written(&lines);
    assert_eq!(kernel::agrees(&tampered, 3), Ok(()));
    assert_eq!(kernel::agrees(&tampered, 7), refused("user.main.result"));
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
fn does_not_know_what_a_function_that_may_not_end_gives() {
    let export = export_of(&format!("{COUNT} main () i32 := count(0);"));
    assert_eq!(kernel::agrees(&export, 0), refused("user.main.result"));
}

const CHAIN: &str = "import { arc } Chain := enum { End, Link {n: i32, rest: Arc(Chain)} };
    link (n: i32, rest: Chain) Chain := Chain.Link {n := n, rest := arc.new(rest)};
    sum (it: Chain) i32 :=
      match (it) { Chain.End => 0; Chain.Link {n, rest} => n + sum(arc.get(rest)); };
    difference (it: Chain) i32 :=
      match (it) { Chain.End => 0; Chain.Link {n, rest} => n - difference(arc.get(rest)); };";

#[test]
fn agrees_only_with_what_a_function_that_calls_itself_on_a_part_gives() {
    let main = "main () i32 := difference(link(7, link(3, Chain.End)));";
    let export = export_of(&format!("{CHAIN} {main}"));
    assert_eq!(kernel::agrees(&export, 4), Ok(()));
    assert_eq!(kernel::agrees(&export, 10), refused("user.main.result"));
}

/// Such a function is put together anew for the kernel, so the tests ask it whether each is its body. This one has the value
/// of another.
#[test]
fn refuses_a_function_that_calls_itself_on_a_part_and_is_not_its_body() {
    let program = format!("{CHAIN} main () i32 := 0;");
    let modules = modules::read(Path::new("main.volute"), &program).unwrap();
    let program = elab::elaborate(&modules).unwrap();
    let export = lean::export(&program);
    let bodies = lean::are_their_bodies(&program, &export);
    assert_eq!(kernel::check(&[&*export, &bodies].concat()), Ok(()));
    let mut lines = parsed(&export);
    let [sum, difference] = ["user.sum", "user.difference"].map(|name| {
        let name = name_in(&lines, name);
        let is_its = |line: &Value| line["def"]["name"] == name;
        lines.iter().position(is_its).unwrap()
    });
    let mut wrong = lines[difference].clone();
    wrong["def"]["name"] = lines[sum]["def"]["name"].clone();
    wrong["def"]["all"] = lines[sum]["def"]["all"].clone();
    lines.push(wrong);
    lines.remove(sum);
    let tampered = [written(&lines), bodies].concat();
    assert_eq!(kernel::check(&tampered), refused("user.sum.1.1"));
}

#[test]
fn refuses_a_body_at_a_type_that_it_does_not_have() {
    let export = export_of(&format!("{IS_EVEN} {COUNT} main () i32 := 0;"));
    let mut lines = parsed(&export);
    let bodies: Vec<usize> = (0..lines.len())
        .filter(|line| lines[*line]["def"].is_object())
        .collect();
    let [.., is_even, _, count, _] = bodies[..] else {
        panic!("the program has four definitions")
    };
    assert_ne!(lines[count]["def"]["type"], lines[is_even]["def"]["type"]);
    lines[count]["def"]["type"] = lines[is_even]["def"]["type"].clone();
    assert_eq!(kernel::check(&written(&lines)), refused("user.count.1"));
}

#[test]
fn refuses_what_one_step_gives_in_the_place_of_what_another_does() {
    let export = export_of(
        "count () [io: IO] i32 := 1; test () [io: IO] bool := true;
        main () [io: IO] i32 := (n := count(); is_wanted := test(); if (is_wanted) n else 0);",
    );
    assert_eq!(kernel::check(&export), Ok(()));
    let tampered = with_two_constants_swapped(&export, "user.count", "user.test");
    assert_eq!(kernel::check(&tampered), refused("user.main"));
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
    let at_int32 = json!({"fn": none, "arg": term_of("Int32")});
    let is_at_int32 = |line: &Value| line["app"] == at_int32;
    let case = lines.iter().position(is_at_int32).unwrap();
    lines[case]["app"]["arg"] = term_of("Bool");
    assert_eq!(kernel::check(&written(&lines)), refused("user.main"));
}

#[test]
fn refuses_a_call_at_another_type_than_its_argument_has() {
    let export = export_of("identity (x: T) {T: Type} T := x; main () i32 := identity(42);");
    assert_eq!(kernel::agrees(&export, 42), Ok(()));
    let mut lines = parsed(&export);
    let at_a_type = calls_of_main(&lines)[0];
    assert_eq!(lines[at_a_type]["app"]["arg"], term_of("Int32"));
    lines[at_a_type]["app"]["arg"] = term_of("Bool");
    assert_eq!(kernel::check(&written(&lines)), refused("user.main"));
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
    assert_eq!(kernel::check(&written(&lines)), refused("user.main"));
}

const BELOW: &str = "below (i: i32, n: i32) {_: i < n} i32 := n - i;";

/// Search is not trusted: these are the mistakes that it could make.
#[test]
fn refuses_the_proof_of_one_fact_as_that_of_another() {
    let export = export_of(&format!(
        "{BELOW} room (a: i32, b: i32, c: i32) i32 :=
          if (a < b) (if (b < c) below(a, b) + below(b, c) else 0) else 0;
        main () i32 := room(1, 2, 3);"
    ));
    assert_eq!(kernel::check(&export), Ok(()));
    let lines = parsed(&export);
    let [one, two] = calls_of(&lines, "Volute.as_evaluated", 3)[..] else {
        panic!("the program has two proofs")
    };
    let whole = with_argument_for_another(&lines, &lines[one]["ie"], &lines[two]["ie"]);
    assert_eq!(kernel::check(&whole), refused("user.room"));
    let mut hypothesis = lines.clone();
    hypothesis[two]["app"]["arg"] = lines[one]["app"]["arg"].clone();
    assert_eq!(kernel::check(&written(&hypothesis)), refused("user.room"));
}

#[test]
fn refuses_a_lemma_at_another_statement_than_its_proofs() {
    let export = export_of(
        "import { laws }
        strict (i: i32, n: i32) {_: i < n} (i < n) := ();
        at_most (i: i32, n: i32) {_: i < n} (i <= n) := laws.lt_le(i, n);
        main () i32 := 0;",
    );
    assert_eq!(kernel::check(&export), Ok(()));
    let tampered = with_the_statement_of(&export, "user.strict", "user.at_most");
    assert_eq!(kernel::check(&tampered), refused("user.at_most"));
}

#[test]
fn refuses_a_law_at_another_statement_than_the_bases() {
    let export = export_of("import { laws } main () i32 := 0;");
    let tampered = with_the_statement_of(&export, "user/laws.le_le_le", "user/laws.lt_le_lt");
    assert_eq!(kernel::check(&tampered), refused("user/laws.lt_le_lt"));
}

/// The compiler finds that each of these is `true`. Were that all that the kernel is told, it would believe a compiler that
/// adds wrong, or reads the wrong field.
#[test]
fn works_out_what_a_program_states_by_itself() {
    let sum = "sum: (1234 + 1 == 1235) := (); main () i32 := 0;";
    let step = "main () i32 := (sum: (1234 + 1 == 1235) := (); 0);";
    let field = "Pair := {x: i32, y: i32};
        main () i32 := (y: (Pair {x := 1, y := 2}.y == 2) := (); 0);";
    let (number, other) = ("\"1235\"", "\"1236\"");
    for (program, said, tampered, name) in [
        (sum, number, other, "user.sum"),
        (step, number, other, "user.main"),
        (field, "\"idx\":1", "\"idx\":0", "user.main"),
    ] {
        let export = export_of(program);
        assert_eq!(kernel::check(&export), Ok(()));
        let tampered = export.replace(said, tampered);
        assert_eq!(kernel::check(&tampered), refused(name));
    }
}

#[test]
fn refuses_each_lemma_of_comparisons_in_the_place_of_the_other() {
    let export = export_of(&format!(
        "{BELOW} up_to (i: i32, n: i32) {{_: i <= n}} i32 := n - i;
        room (i: i32, n: i32) i32 := if (n <= i) 0 else below(i, n);
        other (i: i32, n: i32) i32 := if (n < i) 0 else up_to(i, n);
        main () i32 := room(1, 2) + other(1, 2);"
    ));
    assert_eq!(kernel::check(&export), Ok(()));
    let [one, other] = ["Volute.i32.lt_of_not_le", "Volute.i32.le_of_not_lt"];
    let tampered = with_two_constants_swapped(&export, one, other);
    assert_eq!(kernel::check(&tampered), refused("user.room"));
}

#[test]
fn refuses_a_proof_by_evaluation_of_what_is_false_or_not_known() {
    let export = export_of(&format!("{BELOW} main () i32 := below(3, 45);"));
    assert_eq!(kernel::check(&export), Ok(()));
    let tampered = with_two_arguments_of_main_swapped(&export, 0, 1);
    assert_eq!(kernel::check(&tampered), refused("user.main"));
    let export = export_of(&format!(
        "{BELOW} main () i32 := below(3, 45) + room(3, 45);
        room (i: i32, n: i32) i32 := below(3, 45) + (if (i < n) below(i, n) else 0);"
    ));
    assert_eq!(kernel::check(&export), Ok(()));
    let lines = parsed(&export);
    let evaluated = &lines[calls_of(&lines, "Volute.by_evaluation", 1)[0]]["ie"];
    let found = &lines[calls_of(&lines, "Volute.as_evaluated", 3)[0]]["ie"];
    let tampered = with_argument_for_another(&lines, evaluated, found);
    assert_eq!(kernel::check(&tampered), refused("user.room"));
}

/// `Volute.IO` is opaque, so nothing but what `main` is handed is an `IO`.
#[test]
fn refuses_the_value_of_unit_as_an_io() {
    let export = export_of("main () [io: IO] unit := put(\"\");");
    assert_eq!(kernel::check(&export), Ok(()));
    let mut lines = parsed(&export);
    let call = lines.iter().rposition(|line| line["app"].is_object());
    lines[call.unwrap()]["app"]["arg"] = term_of("Unit.unit");
    assert_eq!(kernel::check(&written(&lines)), refused("user.main"));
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

fn refused(name: &str) -> Result<(), Refusal> {
    Err(Refusal::Declaration(name.to_string()))
}

/// The lines of the calls of a constant with this many arguments.
fn calls_of(lines: &[Value], name: &str, count: usize) -> Vec<usize> {
    let all = [parsed(lean::BASE), lines.to_vec()].concat();
    let name = name_in(&all, name);
    let line_of = |term: &Value| all.iter().find(|line| line["ie"] == *term);
    let is_call = |line: &Value| {
        let function = |line: &&Value| line_of(line.get("app")?.get("fn")?);
        let spine: Vec<&Value> = successors(Some(line), function).collect();
        spine.len() == count + 1 && spine[count]["const"]["name"] == name
    };
    (0..lines.len())
        .filter(|line| is_call(&lines[*line]))
        .collect()
}

/// The first call that is given `other` is given this argument.
fn with_argument_for_another(lines: &[Value], argument: &Value, other: &Value) -> String {
    let mut lines = lines.to_vec();
    let given = lines.iter_mut().find(|line| line["app"]["arg"] == *other);
    given.unwrap()["app"]["arg"] = argument.clone();
    written(&lines)
}

fn export_of(program: &str) -> String {
    let modules = modules::read(Path::new("main.volute"), program).unwrap();
    lean::export(&elab::elaborate(&modules).unwrap())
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

/// The later of the two theorems says what the earlier one does.
fn with_the_statement_of(export: &str, earlier: &str, later: &str) -> String {
    let mut lines = parsed(export);
    let [earlier, later] = [earlier, later].map(|name| {
        let name = name_in(&lines, name);
        let is_its = |line: &Value| line["thm"]["name"] == name;
        lines.iter().position(is_its).unwrap()
    });
    lines[later]["thm"]["type"] = lines[earlier]["thm"]["type"].clone();
    written(&lines)
}

/// Each of the two definitions has the value of the other.
fn with_two_values_swapped(export: &str, one: &str, other: &str) -> String {
    let mut lines = parsed(export);
    let [one, other] = [one, other].map(|name| {
        let name = name_in(&lines, name);
        let is_its = |line: &Value| line["def"]["name"] == name;
        lines.iter().position(is_its).unwrap()
    });
    let value = lines[one]["def"]["value"].take();
    lines[one]["def"]["value"] = lines[other]["def"]["value"].take();
    lines[other]["def"]["value"] = value;
    written(&lines)
}

/// Each of the two constants stands where the other did.
fn with_two_constants_swapped(export: &str, one: &str, other: &str) -> String {
    let mut lines = parsed(export);
    let all = parsed(&[lean::BASE, export].concat());
    let [one, other] = [one, other].map(|name| name_in(&all, name));
    for constant in lines.iter_mut().filter_map(|line| line.get_mut("const")) {
        if constant["name"] == one {
            constant["name"] = other.clone();
        } else if constant["name"] == other {
            constant["name"] = one.clone();
        }
    }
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

/// The number that these lines give the name.
fn name_in(lines: &[Value], name: &str) -> Value {
    name.split('.').fold(json!(0), |prefix, part| {
        let node = json!({"pre": prefix, "str": part});
        let named = lines.iter().find(|line| line["str"] == node);
        named.unwrap()["in"].clone()
    })
}

/// The number that the base gives the constant of this name.
fn term_of(name: &str) -> Value {
    let base = parsed(lean::BASE);
    let node = json!({"name": name_in(&base, name), "us": []});
    base.iter().find(|line| line["const"] == node).unwrap()["ie"].clone()
}
