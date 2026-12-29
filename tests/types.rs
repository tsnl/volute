//! How many types and copies are left at run time, which no program can show: one that is there twice only makes a
//! module longer.

use std::path::Path;

use volute::ir::Program;
use volute::{elab, specialize, syntax};

#[test]
fn a_type_is_there_once_for_each_choice_of_its_arguments() {
    let program = specialized(
        "Pair (A: Type, B: Type) Type := {first: A, second: B};
        Twice (T: Type) Type := Pair(T, T);
        Pixels := Pair(i32, i32);
        sum (one: Pixels, two: Twice(i32), three: Pair(i32, i32)) i32 := one.first;
        other (pair: Twice(bool)) bool := pair.first;
        it: Pixels := {first := 1, second := 2};
        main () i32 := if (other({first := true, second := true})) sum(it, it, it) else 0;",
    );
    assert_eq!(program.types.len(), 2);
}

#[test]
fn one_copy_is_made_for_each_type() {
    let copies = |main: &str| {
        let identity = "identity (x: T) {T: Type} T := x; unused () i32 := 0;";
        let program = specialized(&format!("{identity} main () i32 := {main};"));
        program.functions.len() - 1
    };
    assert_eq!(copies("identity(1) + identity(2)"), 1);
    assert_eq!(copies("if (identity(true)) identity(1) else 0"), 2);
}

#[test]
fn an_operator_on_numbers_is_an_instruction_and_no_function() {
    let program = specialized("main () i32 := if (1 + 2 * 3 != 7) 1 else 0;");
    assert_eq!(program.functions.len(), 1);
}

fn specialized(program: &str) -> Program {
    let source = syntax::parse(Path::new("main.volute"), program).unwrap();
    specialize::specialize(&elab::elaborate(&source).unwrap()).unwrap()
}
