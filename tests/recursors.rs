//! The types that no program can write yet: the kernel makes their recursors too, and compares.

use serde_json::Value;
use volute::kernel::{self, Refusal};
use volute::lean;
use volute::recursor::{Case, Data, Level, Term, call, constant, function};

#[test]
fn accepts_an_enum() {
    let shape = constant("user.Shape");
    let shape = plain(
        "Shape",
        vec![
            ("Empty", shape.clone()),
            ("Circle", function(&[int32()], shape.clone())),
            ("Rect", function(&[int32(), int32()], shape)),
        ],
    );
    assert_eq!(kernel::check(&lean::types("", &[shape], &[])), Ok(()));
}

#[test]
fn accepts_a_type_with_a_field_of_itself() {
    let list = constant("user.List");
    let cases = vec![
        ("Nil", list.clone()),
        ("Cons", function(&[int32(), list.clone()], list)),
    ];
    let list = plain("List", cases);
    assert_eq!(kernel::check(&lean::types("", &[list], &[])), Ok(()));
}

#[test]
fn accepts_types_that_hold_each_other() {
    let (tree, forest) = (constant("user.Tree"), constant("user.Forest"));
    let node = function(&[int32(), forest.clone()], tree.clone());
    let more = function(&[tree, forest.clone()], forest.clone());
    let group = [
        plain("Tree", vec![("Node", node)]),
        plain("Forest", vec![("Empty", forest), ("More", more)]),
    ];
    assert_eq!(kernel::check(&lean::types("", &group, &[])), Ok(()));
}

#[test]
fn accepts_a_type_with_a_parameter() {
    assert_eq!(kernel::check(&lean::types("", &[chain()], &[])), Ok(()));
}

#[test]
fn accepts_a_type_inside_a_container() {
    let container = lean::types("", &[span()], &[]);
    let children = call(&constant("user.Span"), &[constant("user.Tree")]);
    let node = function(&[int32(), children], constant("user.Tree"));
    let tree = plain("Tree", vec![("Node", node)]);
    let nested = lean::types(&container, &[tree], &[span()]);
    assert_eq!(kernel::check(&[container, nested].concat()), Ok(()));
}

/// A container is a member once, also where two fields hold it, and only where it holds the type.
#[test]
fn accepts_a_type_inside_containers_of_containers() {
    let spans = lean::types("", &[span()], &[]);
    let chains = lean::types(&spans, &[chain()], &[]);
    let containers = [spans, chains].concat();
    let of = |container: &str, held: Term| call(&constant(container), &[held]);
    let children = of("user.Span", of("user.Chain", constant("user.Tree")));
    let sizes = of("user.Span", int32());
    let fields = [sizes, children.clone(), children];
    let tree = plain(
        "Tree",
        vec![("Node", function(&fields, constant("user.Tree")))],
    );
    let nested = lean::types(&containers, &[tree], &[span(), chain()]);
    assert_eq!(kernel::check(&[containers, nested].concat()), Ok(()));
}

#[test]
fn refuses_a_recursor_whose_arms_are_in_each_others_place() {
    let side = constant("user.Side");
    let one = function(&[int32()], side);
    let side = plain("Side", vec![("Left", one.clone()), ("Right", one)]);
    let export = lean::types("", &[side], &[]);
    assert_eq!(kernel::check(&export), Ok(()));
    let refusal = Refusal::Declaration("user.Side".to_string());
    assert_eq!(
        kernel::check(&with_two_rules_swapped(&export)),
        Err(refusal)
    );
}

//
// Types with a parameter
//

/// `Chain (T: Type) Type := enum { Nil, Cons {head: T, tail: Chain(T)} };`
fn chain() -> Data {
    let chain = |parameter| call(&constant("user.Chain"), &[Term::Bound(parameter)]);
    let nil = function(&[a_type()], chain(0));
    let cons = function(&[a_type(), Term::Bound(0), chain(1)], chain(2));
    Data {
        ty: function(&[a_type()], a_type()),
        ..plain("Chain", vec![("Nil", nil), ("Cons", cons)])
    }
}

/// A length and a function to the elements, as spans will be: `Span (T: Type) Type := {len: i32, get: Fn (i32) T};`
fn span() -> Data {
    let get = function(&[int32()], Term::Bound(2));
    let of = call(&constant("user.Span"), &[Term::Bound(2)]);
    Data {
        ty: function(&[a_type()], a_type()),
        ..plain(
            "Span",
            vec![("Of", function(&[a_type(), int32(), get], of))],
        )
    }
}

//
// Helpers
//

fn plain(name: &str, cases: Vec<(&str, Term)>) -> Data {
    let case = |(case, ty): (&str, Term)| Case {
        name: format!("user.{name}.0.{case}"),
        ty,
    };
    Data {
        name: format!("user.{name}"),
        ty: a_type(),
        cases: cases.into_iter().map(case).collect(),
    }
}

fn int32() -> Term {
    constant("Int32")
}

fn a_type() -> Term {
    Term::Sort(Level::One)
}

fn with_two_rules_swapped(export: &str) -> String {
    let swapped = export.lines().map(|line| {
        let mut line: Value = serde_json::from_str(line).unwrap();
        if let Some(rules) = line.pointer_mut("/inductive/recs/0/rules") {
            let first = rules[0]["rhs"].take();
            rules[0]["rhs"] = rules[1]["rhs"].take();
            rules[1]["rhs"] = first;
        }
        format!("{line}\n")
    });
    swapped.collect()
}
