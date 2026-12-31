//! What is left of types and copies at run time, which no program can show: one that is there twice only makes a module
//! longer, and one that lies elsewhere in memory is read back all the same.

use std::path::Path;

use volute::ir::{DataId, Program, Type};
use volute::layout::layouts;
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

const LIST: &str = "List (T: Type) Type := enum { Nil, Cons { head: T, tail: Arc(List(T)) } };";

#[test]
fn a_type_that_holds_itself_is_entered_once() {
    let main = "main () i32 := match (List.Nil) { List.Nil => 0; List.Cons { head } => head; };";
    let program = specialized(&[LIST, main].concat());
    assert_eq!((program.types.len(), program.arcs.len()), (1, 1));
}

/// But for the tag, C has no enum with fields. It is here a struct of the tag and the leaves that the cases share.
#[test]
fn a_value_lies_in_memory_as_c_lays_it_out() {
    let types = "Tree := enum { Leaf, Node { left: Arc(Tree), value: i32, right: Arc(Tree) } };
        Token := enum { End, Word { text: Text }, Mark { line: i32, column: i32, bold: bool } };
        Narrow := enum { None, Flag { on: bool }, Both { on: bool, count: i32 } };
        Inner := { wide: i32, narrow: bool };
        Outer := { first: bool, inner: Inner, last: bool, only: Only };
        Only := enum { Only { on: bool, nothing: unit } };
        All := { list: List(i32), tree: Tree, token: Token, narrow: Narrow, outer: Outer };
        main () i32 := all(Option.None);
        Option := enum { None, Some { value: All } };
        all (option: Option) i32 := 0;";
    let program = specialized(&[LIST, types].concat());
    let layouts = layouts(&program).unwrap();
    let memory = |name: &str| {
        let number = program.types.iter().position(|data| data.name == name);
        let memory = layouts.memory(Type::Data(DataId(number.unwrap())));
        let places = memory.places.iter().map(|(_, place)| *place);
        (memory.size, memory.align, places.collect())
    };
    let expected = |size, align, places: &[usize]| (size, align, places.to_vec());
    assert_eq!(memory("List(i32)"), expected(16, 8, &[0, 4, 8]));
    assert_eq!(memory("Tree"), expected(32, 8, &[0, 8, 16, 24]));
    assert_eq!(memory("Token"), expected(32, 8, &[0, 8, 16, 24]));
    assert_eq!(memory("Narrow"), expected(12, 4, &[0, 4, 8]));
    assert_eq!(memory("Inner"), expected(8, 4, &[0, 4]));
    assert_eq!(memory("Outer"), expected(16, 4, &[0, 4, 8, 12, 13]));
}

fn specialized(program: &str) -> Program {
    let modules = modules::read(Path::new("main.volute"), program).unwrap();
    specialize::specialize(&elab::elaborate(&modules).unwrap()).unwrap()
}
