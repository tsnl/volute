//! How many types are left at run time, which no program can show: one that is there twice only makes a module longer.

use std::path::Path;

use volute::{elab, specialize, syntax};

#[test]
fn a_type_is_there_once_for_each_choice_of_its_arguments() {
    let count = types_of(
        "Pair (A: Type, B: Type) Type := {first: A, second: B};
        Twice (T: Type) Type := Pair(T, T);
        Pixels := Pair(i32, i32);
        sum (one: Pixels, two: Twice(i32), three: Pair(i32, i32)) i32 := one.first;
        other (pair: Twice(bool)) bool := pair.first;
        main () i32 := 0;",
    );
    assert_eq!(count, 2);
}

fn types_of(program: &str) -> usize {
    let source = syntax::parse(Path::new("main.volute"), program).unwrap();
    let program = specialize::specialize(&elab::elaborate(&source).unwrap());
    program.types.len()
}
