//! What is left of types and copies at run time, which no program can show: one that is there twice only makes a module
//! longer, and a struct that were a reference would only be slower.

use std::path::Path;

use volute::ir::Program;
use volute::layout::layouts;
use volute::wasm::ValType;
use volute::{elab, modules, specialize};

#[test]
fn a_type_is_there_once_for_each_choice_of_its_arguments() {
    let program = specialized(
        "Pair (A: Type, B: Type) Type := { first: A, second: B };
        Twice (T: Type) Type := Pair(T, T);
        Pixels := Pair(i32, i32);
        sum (one: Pixels, two: Twice(i32), three: Pair(i32, i32)) i32 := one.first;
        other (pair: Twice(bool)) bool := pair.first;
        it: Pixels := { first := 1, second := 2 };
        main () i32 := if (other({ first := true, second := true })) sum(it, it, it) else 0;",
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
        "Size (T: Type) Type := { size: Fn (T) i32 };
        impl size_i32 {_: 1 < 2} Size(i32) := { size (it) := it };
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

const LIST: &str = "List (T: Type) Type := enum { Nil, Cons { head: T, tail: List(T) } };";

#[test]
fn a_type_that_holds_itself_is_entered_once() {
    let main = "main () i32 := match (List.Nil) { List.Nil => 0; List.Cons { head } => head; };";
    let program = specialized(&[LIST, main].concat());
    assert_eq!(program.types.len(), 1);
}

/// Each of the functions but `main` takes one of the types.
#[test]
fn a_struct_is_its_fields_and_an_enum_is_one_reference() {
    let types = "Point := { x: i32, y: i32 };
        Line := { start: Point, end: Point, name: Text, nothing: unit };
        Color := enum { Red, Green };
        Loop := { next: Loop };
        Option := enum { None, Some { line: Line, color: Color, lines: List(Line), loop: Loop } };
        of_line (it: Line) i32 := 0;
        of_color (it: Color) i32 := 0;
        of_list (it: List(Line)) i32 := 0;
        of_loop (it: Loop) i32 := 0;
        main () i32 := match (Option.None)
          { Option.None => 0;
            Option.Some { line, color, lines, loop } =>
              of_line(line) + of_color(color) + of_list(lines) + of_loop(loop); };";
    let program = specialized(&[LIST, types].concat());
    let layouts = layouts(&program.types);
    let functions = program.functions[1..].iter();
    let taken: Vec<Vec<ValType>> = functions.map(|it| layouts.leaves(it.locals[0])).collect();
    assert_eq!(taken[0].len(), 5);
    assert!(matches!(taken[1][..], [ValType::I32]));
    assert!(matches!(taken[2][..], [ValType::Ref(_)]));
    assert!(matches!(taken[3][..], [ValType::Ref(_)]));
}

fn specialized(program: &str) -> Program {
    let modules = modules::read(Path::new("main.volute"), program).unwrap();
    specialize::specialize(&elab::elaborate(&modules).unwrap()).unwrap()
}
