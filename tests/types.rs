//! How many types and copies are left at run time, which no program can show: one that is there twice only makes a
//! module longer.

use std::path::Path;

use volute::ir::Program;
use volute::{elab, modules, specialize};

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
fn a_proof_is_no_parameter_and_makes_no_copy() {
    let program = specialized(
        "Size (T: Type) Type := {size: Fn (T) i32};
        impl size_i32 {_: 1 < 2} Size(i32) := {size (it) := it};
        below (i: T, n: i32) {T: Type, by: Size(T), _: by.size(i) < n} i32 := n;
        room (i: i32) i32 := if (i < 9) below(i, 9) else if (!(i >= 10)) below(i, 10) else below(3, 4);
        main () i32 := room(1);",
    );
    let taken = program.functions.iter().map(|function| function.parameters);
    let mut taken: Vec<usize> = taken.collect();
    taken.sort();
    assert_eq!(taken, [0, 1, 2]);
}

#[test]
fn an_operator_on_numbers_is_an_instruction_and_no_function() {
    let program = specialized("main () i32 := if (1 + 2 * 3 != 7) 1 else 0;");
    assert_eq!(program.functions.len(), 1);
}

fn specialized(program: &str) -> Program {
    let modules = modules::read(Path::new("main.volute"), program).unwrap();
    specialize::specialize(&elab::elaborate(&modules).unwrap()).unwrap()
}
