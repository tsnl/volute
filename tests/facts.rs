//! What the compiler works out and proves by itself, against the kernel.

use std::path::Path;
use std::thread;

use volute::primitives::PRIMITIVES;
use volute::{elab, kernel, lean, syntax};

/// Where a row gives something else than the constant of the base, the compiler proves what the kernel refuses.
#[test]
fn each_primitive_gives_what_it_is_in_the_base() {
    let edges = [
        i32::MIN,
        i32::MIN + 1,
        -65536,
        -33,
        -32,
        -31,
        -2,
        -1,
        0,
        1,
        2,
        3,
        31,
        32,
        33,
        65535,
        i32::MAX - 1,
        i32::MAX,
    ];
    for row in PRIMITIVES {
        let is_unary = ["i32.neg", "i32.not", "bool.not"].contains(&row.name);
        let values = match row.name.starts_with("bool") {
            true => &[0, 1][..],
            false => &edges,
        };
        let seconds = if is_unary { &values[..1] } else { values };
        let pairs = values.iter().flat_map(|a| seconds.iter().map(|b| (*a, *b)));
        let proved = pairs.map(|(a, b)| {
            let written = |value| match row.name.starts_with("bool") {
                true => (value != 0).to_string(),
                false => format!("{value}"),
            };
            let operands = match is_unary {
                true => written(a),
                false => format!("{}, {}", written(a), written(b)),
            };
            let called = format!("{}({operands})", row.name.replace('.', "_"));
            let given = (row.gives)(a, b);
            match (
                ["i32.lt", "i32.le", "i32.eq", "bool.eq", "bool.not"].contains(&row.name),
                given,
            ) {
                (true, 0) => format!("so(!{called});"),
                (true, _) => format!("so({called});"),
                (false, given) => format!("so({called} == {given});"),
            }
        });
        let proved: Vec<String> = proved.collect();
        let program = format!(
            "so (it: bool) {{_: it}} i32 := 0; main () i32 := ({} 0);",
            proved.join(" ")
        );
        assert_eq!(
            kernel::check(&export_of(&program).unwrap()),
            Ok(()),
            "{}",
            row.name
        );
    }
}

const BELOW: &str = "below (i: i32, n: i32) {_: i < n} i32 := n - i;";

/// The kernel would count a literal down by ones if it were asked whether the first of these is the second.
#[test]
fn what_another_statement_would_have_to_prove_is_not_asked_of_the_kernel() {
    let statements = [
        ("x < 6", "x, 5"),
        ("y < x", "x, y"),
        ("x < y", "x, 0 + y"),
        ("x < y", "x + 0, y"),
        ("x < y", "x * 1, y"),
        ("0 < y", "x * 0, y"),
        ("x <= y", "x, y"),
        ("x + 1 < y", "1 + x, y"),
        ("x + 2000000000 < y", "x * 2000000000, y"),
        ("x - 2000000000 < y", "x + 2000000000, y"),
        ("count(x) < y", "count(y), y"),
        ("count(x) + 2147483647 < 5", "count(x) - 2147483647, 5"),
        ("x == y", "x, y + 1"),
        ("true", "x, x + 1"),
    ];
    for (known, asked) in statements {
        let program = format!(
            "{BELOW} count (n: i32) i32 := if (n == 0) 0 else count(n - 1);
            room (x: i32, y: i32) i32 := if ({known}) below({asked}) else 0; main () i32 := room(1, 2);"
        );
        let refused = export_of(&program).unwrap_err();
        assert_eq!(refused, "unproved-fact", "{known}, below({asked})");
    }
}

/// What differs here is what a function ignores, which the kernel would compare first if it were given the two as they
/// are written.
#[test]
fn the_kernel_compares_a_statement_only_with_what_it_evaluates_to() {
    let program = format!(
        "{BELOW} first (a: i32, b: i32) i32 := a;
        room (x: i32, y: i32) i32 :=
          if (first(x, x + 2000000000) < y) below(first(x, x * 2000000000), y) else 0;
        turned (x: i32, y: i32) i32 :=
          if (first(y, x + 2000000000) <= x) 0 else below(first(x, x * 2000000000), y);
        both (x: i32, y: i32) i32 :=
          if (first(x, x + 2000000000) < y and first(y, x - 2000000000) < 9)
            below(first(x, x * 2000000000), y) + below(first(y, x * 2000000000), 9)
          else 0;
        main () i32 := room(1, 2);"
    );
    assert_eq!(kernel::check(&export_of(&program).unwrap()), Ok(()));
}

/// The kernel computes with numbers only where neither side of a comparison has a variable in it. Laid beside a test that
/// has one, `1 < 2` would be counted out, for 2147483648 steps. So `Volute.ite` is an abbreviation, which is never laid
/// beside another. Of two matches the kernel compares the subjects first, and one that has a value is unlike one that has
/// none at once.
#[test]
fn the_kernel_does_not_lay_a_test_that_has_a_value_beside_one_that_has_none() {
    let settled = [
        ("1 < 2", "x < 5"),
        ("1 < 2", "5 < x"),
        ("1 == 1", "x == 5"),
        ("1 < 2000000000", "x + 2000000000 < 5"),
        ("first(1, x * 2000000000) < 2", "x + 2000000000 < 5"),
        ("true or x * 2000000000 < 5", "y == 1 or x + 2000000000 < 5"),
    ];
    for (settled, open) in settled {
        let value = format!("(if ({settled}) (if ({open}) x else y) else 0)");
        checks(&format!(
            "room (x: i32, y: i32) i32 := if ({value} < 9) below({value}, 9) else 0;"
        ));
        let value = format!("pick(if ({settled}) o else Option.None, 1)");
        checks(&format!(
            "room (o: Option, x: i32, y: i32) i32 := if ({value} < 9) below(pick(o, 1), 9) else 0;"
        ));
    }
}

/// The same of an operator whose operands have values, though there is a variable in them.
#[test]
fn the_kernel_computes_with_a_value_that_has_a_variable_in_it() {
    let operators = ["+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>"];
    let binary = operators.map(|operator| format!("first(-6, x) {operator} first(4, y)"));
    let unary = ["-", "~"].map(|operator| format!("{operator}first(6, x)"));
    for value in binary.iter().chain(&unary) {
        checks(&format!(
            "room (x: i32, y: i32) i32 := below({value}, 2000000000);"
        ));
        for comparison in ["<", "<=", "==", "!=", ">", ">="] {
            let test = format!("{value} {comparison} first(7, x)");
            checks(&format!(
                "room (x: i32, y: i32) i32 := below(if ({test}) 1 else 2, 45);"
            ));
        }
    }
}

fn checks(room: &str) {
    let program = format!(
        "{BELOW} first (a: i32, b: i32) i32 := a;
        Option := enum {{ None, Some {{value: i32}} }};
        pick (o: Option, other: i32) i32 :=
          match (o) {{ Option.None => other; Option.Some {{value}} => value; }};
        {room} main () i32 := 0;"
    );
    assert_eq!(
        kernel::check(&export_of(&program).unwrap()),
        Ok(()),
        "{room}"
    );
}

/// Each of these is the most of its kind that the compiler works out. The kernel gets no value that the compiler has
/// worked out once and used twice, only the term for it in both places.
#[test]
fn the_kernel_works_out_all_that_the_compiler_does() {
    let functions = |first: &str, next: &dyn Fn(usize) -> String, count| {
        let next = |it| format!("d{} (x: i32) i32 := {};", it + 1, next(it));
        let all: String = (0..count).map(next).collect();
        format!("d0 (x: i32) i32 := {first}; {all} main () i32 := below(d{count}(0), {GREATEST});")
    };
    let locals = |next: &dyn Fn(usize) -> String, count| {
        let next = |it| format!("x{} := {};", it + 1, next(it));
        let all: String = (0..count).map(next).collect();
        format!("main () i32 := (x0 := 1; {all} below(x{count}, {GREATEST}));")
    };
    let nested = |open: &str, close: &str, count| {
        let argument = [&open.repeat(count), "1", &close.repeat(count)].concat();
        let twice = "twice (x: i32) i32 := x + x;";
        format!("{twice} main () i32 := below({argument}, {GREATEST});")
    };
    let kinds: [(&dyn Fn(usize) -> String, usize); 8] = [
        (
            &|count| functions("x + 1", &|it| format!("d{it}(x) + d{it}(x)"), count),
            8,
        ),
        (
            &|count| functions("x", &|it| format!("d{it}(x + 1) + 1"), count),
            525,
        ),
        (
            &|count| {
                functions(
                    "x",
                    &|it| format!("if (x < 0) d{it}(x) else d{it}(x + 1)"),
                    count,
                )
            },
            453,
        ),
        (
            &|count| functions("x", &|it| format!("d{it}(x + x)"), count),
            831,
        ),
        (&|count| locals(&|it| format!("x{it} + 1"), count), 998),
        (&|count| locals(&|it| format!("x{it} + x{it}"), count), 907),
        (&|count| nested("(", " + 1)", count), 1248),
        (&|count| nested("twice(", ")", count), 832),
    ];
    for (number, (program, count)) in kinds.into_iter().enumerate() {
        let export = |count| export_of(&format!("{BELOW} {}", program(count)));
        let most = export(count).unwrap();
        assert_eq!(kernel::check(&most), Ok(()), "{number}");
        assert_eq!(export(count + 1), Err("unproved-fact"), "{number}");
    }
}

const GREATEST: i32 = i32::MAX;

/// The export, or the id of what the compiler reports. It recurses as deep as a term is.
fn export_of(program: &str) -> Result<String, &'static str> {
    let program = program.to_string();
    let compiler = thread::Builder::new().stack_size(1 << 30);
    let exported = compiler.spawn(move || {
        let source = syntax::parse(Path::new("main.volute"), &program).unwrap();
        let elaborated = elab::elaborate(&source);
        elaborated.map(|it| lean::export(&it)).map_err(|it| it.id)
    });
    exported.unwrap().join().unwrap()
}
