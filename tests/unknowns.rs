use std::path::Path;

use volute::{elab, kernel, lean, modules};

/// A function that counts down is opaque to the kernel, so what it gives is a number the kernel does not know. Asked
/// to compute with one, the kernel says no at once. Before the base's operators waited for their operands, it
/// counted a literal down by ones and ran out of stack, which nothing can catch.
#[test]
fn the_kernel_refuses_to_compute_with_a_number_it_does_not_know() {
    let binary = ["+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>"];
    for operator in binary {
        refuses(&format!("unknown(2) {operator} 3 < 5"));
        refuses(&format!("3 {operator} unknown(2) < 5"));
        refuses(&format!("unknown(2) {operator} unknown(3) < 5"));
    }
    for comparison in ["<", "<=", ">", ">=", "==", "!="] {
        refuses(&format!("unknown(2) {comparison} 5"));
        refuses(&format!("5 {comparison} unknown(2)"));
    }
    refuses("-unknown(2) < 5");
    refuses("~unknown(2) < 5");
}

fn refuses(test: &str) {
    let unknown = "unknown (n: i32) i32 := if (n == 0) 0 else unknown(n - 1);";
    let program = format!("{unknown} main () i32 := if ({test}) 1 else 0;");
    let modules = modules::read(Path::new("main.volute"), &program).unwrap();
    let export = lean::export(&elab::elaborate(&modules).unwrap());
    let asked = [&*export, &lean::main_gives(&export, 1)].concat();
    assert!(kernel::check(&asked).is_err(), "{test}");
}
