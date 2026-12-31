//! What the compiler works out and proves by itself, against the kernel.

use std::path::Path;
use std::thread;

use volute::primitives::PRIMITIVES;
use volute::{elab, kernel, lean, modules};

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
    let operators = PRIMITIVES.iter();
    for (row, operator) in operators.filter_map(|row| Some((row, row.operator.as_ref()?))) {
        let is_unary = ["i32.neg", "i32.not", "bool.not"].contains(&row.name);
        let takes_bools = row.name.starts_with("bool");
        let gives_a_bool = takes_bools || ["i32.lt", "i32.le", "i32.eq"].contains(&row.name);
        let values = if takes_bools { &[0, 1][..] } else { &edges };
        let seconds = if is_unary { &values[..1] } else { values };
        let pairs = values.iter().flat_map(|a| seconds.iter().map(|b| (*a, *b)));
        let written = |value: i32, is_bool| match is_bool {
            true => (value != 0).to_string(),
            false => value.to_string(),
        };
        let proved = pairs.map(|(a, b)| {
            let operands = [a, b].map(|it| written(it, takes_bools));
            let operands = operands[..if is_unary { 1 } else { 2 }].join(", ");
            let given = written((operator.gives)(a, b), gives_a_bool);
            format!("so({}({operands}) == {given});", row.name.replace('.', "_"))
        });
        let proved: String = proved.collect();
        let program = format!("so (it: bool) {{_: it}} i32 := 0; main () i32 := ({proved} 0);");
        let checked = kernel::check(&export_of(&program).unwrap());
        assert_eq!(checked, Ok(()), "{}", row.name);
    }
}

const BELOW: &str = "below (i: i32, n: i32) {_: i < n} i32 := n - i;";

/// However alike the two are, the compiler says that nothing proves the second, and leaves the kernel nothing to refuse.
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

/// The kernel may lay `1 < 2` beside a test that has a variable in it. Left to count the first out, it would take
/// 2147483648 steps. So a comparison of two numbers is computed before it is compared with anything.
#[test]
fn a_test_that_has_a_value_may_lie_beside_one_that_has_none() {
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

/// Before the kernel finds that `Some(5 - 1)` is not `seek(x)`, or that two pairs differ, it lays their parts beside each
/// other, and those are any two terms at all.
#[test]
fn the_kernel_may_lay_any_two_numbers_beside_each_other() {
    let numbers = [
        ("5 - 1", "x"),
        ("x", "0 - 1"),
        ("30000 * 60000", "x"),
        ("x * 1000000", "x + 1000000"),
        ("x + 2000000000", "x - 2000000000"),
        ("x >> 1", "x / 2000000000"),
        ("if (1 < 2) 7 else x", "x & 2000000000"),
    ];
    for (one, other) in numbers {
        checks(&format!(
            "seek (n: i32) Option := if (n == 0) Option.None else seek(n - 1);
            last (o: Option, n: i32) i32 := match (o) {{
              Option.None => 0;
              Option.Some {{ value }} => match (seek(n)) {{ Option.None => 1; Option.Some {{ value }} => value; }};
            }};
            room (x: i32) i32 :=
              if (last(Option.Some {{ value := {one} }}, {other}) < 9)
                below(last(Option.Some {{ value := {one} }}, {other}), 9)
              else 0;"
        ));
        checks(&format!(
            "Pair := {{ a: i32, b: i32 }};
            walk (a: i32, b: i32) Pair := if (a == 0) Pair {{ a := a, b := b }} else walk(a - 1, b);
            step (x: i32) Pair := Pair {{ a := {one}, b := walk({other}, 1).b }};
            room (x: i32) i32 := if (step(x).b < 9) below(step(x).b, 9) else 0;"
        ));
    }
}

fn checks(room: &str) {
    let program = format!(
        "{BELOW} first (a: i32, b: i32) i32 := a;
        Option := enum {{ None, Some {{ value: i32 }} }};
        pick (o: Option, other: i32) i32 :=
          match (o) {{ Option.None => other; Option.Some {{ value }} => value; }};
        {room} main () i32 := 0;"
    );
    let checked = kernel::check(&export_of(&program).unwrap());
    assert_eq!(checked, Ok(()), "{room}");
}

/// Each of these is the most of its kind that the compiler works out, or of the names 1000: a value that is too long to
/// work out goes by its name. The kernel gets no value that the compiler has worked out once and used twice, only the
/// term for it in both places.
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
    let listed =
        |list: String| format!("{LISTS} main () i32 := below(sum({list}, 0), {GREATEST});");
    for next in [&|it| format!("x{it} + 1"), &|it| format!("x{it} + x{it}")] as [&dyn Fn(_) -> _; 2]
    {
        let program = format!("{} {BELOW}", locals(next, 1000));
        assert_eq!(kernel::check(&export_of(&program).unwrap()), Ok(()));
    }
    let kinds: [(&dyn Fn(usize) -> String, usize); 8] = [
        (
            &|count| functions("x + 1", &|it| format!("d{it}(x) + d{it}(x)"), count),
            8,
        ),
        (
            &|count| functions("x", &|it| format!("d{it}(x + 1) + 1"), count),
            526,
        ),
        (
            &|count| {
                functions(
                    "x",
                    &|it| format!("if (x < 0) d{it}(x) else d{it}(x + 1)"),
                    count,
                )
            },
            454,
        ),
        (
            &|count| functions("x", &|it| format!("d{it}(x + x)"), count),
            833,
        ),
        (&|count| nested("(", " + 1)", count), 1247),
        (&|count| nested("twice(", ")", count), 914),
        (
            &|count| {
                listed(format!(
                    "{}List.Nil{}",
                    "cons(1, ".repeat(count),
                    ")".repeat(count)
                ))
            },
            454,
        ),
        (
            &|count| {
                listed(format!(
                    "{}cons(1, List.Nil){}",
                    "twice(".repeat(count),
                    ")".repeat(count)
                ))
            },
            8,
        ),
    ];
    for (number, (program, count)) in kinds.into_iter().enumerate() {
        let export = |count| export_of(&format!("{} {BELOW}", program(count)));
        let most = export(count).unwrap();
        assert_eq!(kernel::check(&most), Ok(()), "{number}");
        assert_eq!(export(count + 1), Err("unproved-fact"), "{number}");
    }
}

const GREATEST: i32 = i32::MAX;

const LISTS: &str = "import { arc }
    List (T: Type) Type := enum { Nil, Cons { head: T, tail: Arc(List(T)) } };
    cons (head: T, tail: List(T)) {T: Type} List(T) := List.Cons { head := head, tail := arc.new(tail) };
    sum (xs: List(i32), so_far: i32) i32 :=
      match (xs) { List.Nil => so_far; List.Cons { head, tail } => sum(arc.get(tail), so_far + head); };
    onto (xs: List(T), ys: List(T)) {T: Type} List(T) :=
      match (xs) { List.Nil => ys; List.Cons { head, tail } => onto(arc.get(tail), cons(head, ys)); };
    twice (xs: List(T)) {T: Type} List(T) := onto(xs, xs);";

/// Before the kernel finds that two terms differ, it lays their parts beside each other: as what `swap` is given, and
/// as the fields of a case beside the arguments of a call. Here a sum that is more than it can compute stands in both,
/// wherever a program may put one. It is behind a lock, so the kernel does not begin.
#[test]
fn the_kernel_runs_no_loop_by_itself() {
    let long = |list| nested("twice", 20, &format!("cons({list}, List.Nil)"));
    let waiting = |name, number| {
        let long = long("1");
        format!(
            "{name} (xs: List(i32)) i32 :=
              match (xs) {{ List.Nil => sum({long}, {number}); List.Cons {{ tail }} => 1 + {name}(arc.get(tail)); }};
            impl {name}_size: Size := {{ size (it) := sum({long}, {number}) }};"
        )
    };
    let waiting = [
        LISTS,
        BELOW,
        "One := enum { Only };
        only (o: One) List(i32) := match (o) { One.Only => List.Nil; };
        Size := { size: Fn (i32) i32 };
        sized (n: i32, by: Size) i32 := if (n == 0) by.size(0) else sized(n - 1, by);
        Pair := { left: i32, right: i32 };
        pair (n: i32, right: i32) Pair := if (n == 0) { left := sum(xs(), n), right := right } else pair(n - 1, right);
        none (T: Type) List(T) := List.Nil;
        length (xs: List(T), so_far: i32) {T: Type} i32 :=
          match (xs) { List.Nil => so_far; List.Cons { tail } => length(arc.get(tail), so_far + 1); };",
        &format!("xs () List(i32) := {};", long("1")),
        &format!(
            "sizes (T: Type, xs: List(i32)) i32 := match (xs) {{
              List.Nil => length({}, 0);
              List.Cons {{ tail }} => 1 + sizes(T, arc.get(tail));
            }};",
            long("none(T)")
        ),
        &waiting("f", 0),
        &waiting("g", 1),
    ];
    let ways = [
        ("f(ys)", "g(ys)"),
        ("f(only(o))", "g(only(o))"),
        ("sized(n, f_size)", "sized(n, g_size)"),
        ("sizes(i32, ys)", "sizes(bool, ys)"),
        ("pair(n, 1).left", "pair(n, 2).left"),
        ("sum(xs(), n)", "sum(xs(), n + 1)"),
    ];
    let rooms = [
        ("swap(cons(1, ys), A, B)", "swap(ys, B, A)"),
        ("turned(Two.Some { a := A, b := B })", "found(seek(B, A))"),
    ];
    for (one, other) in ways {
        for (told, asked) in rooms {
            let [told, asked] = [told, asked].map(|it| it.replace('A', one).replace('B', other));
            let program = format!(
                "{} Two := enum {{ None, Some {{ a: i32, b: i32 }} }};
                swap (xs: List(i32), a: i32, b: i32) i32 :=
                  match (xs) {{ List.Nil => a - b; List.Cons {{ tail }} => swap(arc.get(tail), b, a); }};
                seek (a: i32, b: i32) Two := if (a == 0) Two.None else seek(a - 1, b);
                found (it: Two) i32 := match (it) {{ Two.None => 0; Two.Some {{ a }} => a; }};
                turned (it: Two) i32 := match (it) {{ Two.None => 0; Two.Some {{ a, b }} => found(seek(b, a)); }};
                room (ys: List(i32), o: One, n: i32) i32 := if ({told} < 45) below({asked}, 45) else 0;
                main () i32 := 0;",
                waiting.concat()
            );
            let checked = kernel::check(&export_of(&program).unwrap());
            assert_eq!(checked, Ok(()), "{asked}");
        }
    }
}

/// The words of this statement are more than `STEPS`, and what it comes to is `x < n`.
#[test]
fn what_is_long_to_say_may_come_to_little() {
    let program = format!(
        "{BELOW} once (i: i32) i32 := i;
        room (x: i32, n: i32) i32 := if (x < n) below({}, n) else 0;
        main () i32 := 0;",
        nested("once", 2000, "x")
    );
    assert_eq!(kernel::check(&export_of(&program).unwrap()), Ok(()));
}

/// Of these lists the end is not known, or what lies between the first hundred elements and the last.
#[test]
fn a_long_list_may_be_known_but_for_a_part() {
    let in_front = |count, list: &str| {
        let [open, close] = ["cons(1, ", ")"].map(|it| it.repeat(count));
        format!("{open}{list}{close}")
    };
    let hundred = in_front(100, "List.Nil");
    let known_and_asked = [
        (
            "sum(xs, 200)".to_string(),
            format!("sum({}, 0)", in_front(200, "xs")),
        ),
        (
            format!("total(append({hundred}, append(xs, {hundred})))"),
            format!(
                "total({})",
                in_front(100, &format!("append(xs, {hundred})"))
            ),
        ),
    ];
    for (known, asked) in known_and_asked {
        let program = format!(
            "{LISTS} {BELOW}
            append (xs: List(i32), ys: List(i32)) List(i32) :=
              match (xs) {{ List.Nil => ys; List.Cons {{ head, tail }} => cons(head, append(arc.get(tail), ys)); }};
            total (xs: List(i32)) i32 := match (xs) {{ List.Nil => 0; List.Cons {{ head, tail }} => head + total(arc.get(tail)); }};
            room (xs: List(i32), n: i32) i32 := if ({known} < n) below({asked}, n) else 0;
            main () i32 := 0;"
        );
        assert_eq!(kernel::check(&export_of(&program).unwrap()), Ok(()));
    }
}

/// Neither the compiler nor the kernel can sum this list, and neither has to, to find that these are the same.
#[test]
fn what_is_too_long_to_compute_is_known_in_other_words() {
    let long = nested("twice", 20, "cons(1, List.Nil)");
    let functions = format!(
        "long (xs: List(i32), n: i32) i32 :=
          match (xs) {{ List.Nil => sum({long}, n); List.Cons {{ tail }} => long(arc.get(tail), n); }};
        size (n: i32) i32 := long(List.Nil, n);"
    );
    let exported = |told| {
        let main = format!("main () i32 := if ({told} < 45) below(long(List.Nil, 0), 45) else 0;");
        export_of(&[LISTS, BELOW, &functions, &main].concat())
    };
    let told = [
        "size(0)",
        "(match (List.Cons { head := 1, tail := arc.new(List.Nil) }) { List.Nil => 0; _ => long(List.Nil, 0); })",
        "(if (true) long(List.Nil, 0) else 0)",
    ];
    for told in told {
        assert_eq!(kernel::check(&exported(told).unwrap()), Ok(()), "{told}");
    }
    assert_eq!(exported("size(1)"), Err("unproved-fact"));
}

fn nested(function: &str, times: usize, argument: &str) -> String {
    format!(
        "{}{argument}{}",
        format!("{function}(").repeat(times),
        ")".repeat(times)
    )
}

/// The export, or the id of what the compiler reports. It recurses as deep as a term is.
fn export_of(program: &str) -> Result<String, &'static str> {
    let program = program.to_string();
    let compiler = thread::Builder::new().stack_size(1 << 30);
    let exported = compiler.spawn(move || {
        let modules = modules::read(Path::new("main.volute"), &program).unwrap();
        let elaborated = elab::elaborate(&modules);
        elaborated.map(|it| lean::export(&it)).map_err(|it| it.id)
    });
    exported.unwrap().join().unwrap()
}
