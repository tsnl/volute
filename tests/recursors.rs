//! What the kernel makes of types that hold themselves and each other. It works out their recursors too, and compares.

use std::path::{Path, PathBuf};

use serde_json::Value;
use volute::core::{Case, Definition, Field, Id, Program, Term, What};
use volute::kernel::{self, Refusal};
use volute::report::Place;
use volute::{elab, lean, modules};

const CONTAINERS: &str = "List (T: Type) Type := enum { Nil, Cons { head: T, tail: List(T) } };
    Option (T: Type) Type := enum { None, Some { value: T } };
    Pair (A: Type, B: Type) Type := { first: A, second: B };
    Even (T: Type) Type := enum { Nil, Cons { head: T, tail: Odd(T) } };
    Odd (T: Type) Type := enum { Cons { head: T, tail: Even(T) } };";

#[test]
fn accepts_types_that_hold_themselves_inside_containers() {
    let types = [
        "Tree := { children: List(Tree) };",
        "Tree (T: Type) Type := { value: T, children: List(Tree(T)) };",
        "Tree := { children: List(Option(Tree)), parent: Option(Tree) };",
        // A container is a member once, also where two fields hold it, and only where it holds the type.
        "Tree := enum { Leaf, Node { sizes: List(i32), some: List(Tree), others: List(Tree) } };",
        // All that a container's own group has are members.
        "Tree := { children: Even(Tree) };",
        "Tree (A: Type, B: Type) Type := enum { Leaf { it: Pair(B, A) }, Node { all: List(Pair(A, Tree(A, B))) } };",
        "One := { others: List(Two) }; Two := enum { None, Some { one: One, all: Pair(Two, Odd(One)) } };",
    ];
    for types in types {
        let export = export_of(types);
        assert_eq!(kernel::check(&export), Ok(()), "{types}");
    }
}

#[test]
fn refuses_a_recursor_whose_arms_are_in_each_others_place() {
    let export = export_of("Side := enum { Left { x: i32 }, Right { x: i32 } };");
    let swapped = with_two_rules_swapped(&export, "user.Side.0.Left");
    let refusal = Refusal::Of("user.Side".to_string());
    assert_eq!(kernel::check(&swapped), Err(refusal));
}

/// So the elaborator must never send one. `Grow (T: Type) Type := { next: Grow(i32) };`
#[test]
fn refuses_a_type_at_other_than_its_own_parameters() {
    let grow = |of| Term::Data(Id(0), [of].into());
    let next = Field {
        name: "next".to_string(),
        ty: grow(Term::Builtin(volute::core::Builtin::I32)),
    };
    let case = Case {
        name: "Grow".to_string(),
        fields: vec![next],
    };
    let place = Place {
        path: PathBuf::new(),
        line: 1,
        column: 1,
    };
    let definition = Definition {
        module: "user".to_string(),
        name: "Grow".to_string(),
        place,
        what: What::Data {
            parameters: vec![Term::Type],
            cases: vec![case],
        },
    };
    let program = Program {
        definitions: vec![definition],
        groups: vec![vec![Id(0)]],
        main: Id(0),
    };
    let refusal = Refusal::Of("user.Grow".to_string());
    assert_eq!(kernel::check(&lean::export(&program)), Err(refusal));
}

fn export_of(types: &str) -> String {
    let program = format!("{CONTAINERS} {types} main () i32 := 0;");
    let modules = modules::read(Path::new("main.volute"), &program).unwrap();
    lean::export(&elab::elaborate(&modules).unwrap())
}

/// In the declaration of the type that has this case.
fn with_two_rules_swapped(export: &str, case: &str) -> String {
    let lines = export
        .lines()
        .map(|line| serde_json::from_str(line).unwrap());
    let mut lines: Vec<Value> = lines.collect();
    let last = case.rsplit('.').next().unwrap();
    let is_it = |line: &&Value| line["str"]["str"] == last;
    let name = lines.iter().find(is_it).unwrap()["in"].clone();
    let rules = lines.iter_mut().find_map(|line| {
        let rules = line.pointer_mut("/inductive/recs/0/rules")?;
        (rules[0]["ctor"] == name).then_some(rules)
    });
    let rules = rules.unwrap();
    let first = rules[0]["rhs"].take();
    rules[0]["rhs"] = rules[1]["rhs"].take();
    rules[1]["rhs"] = first;
    let lines = lines.iter().map(|line| format!("{line}\n"));
    lines.collect()
}
