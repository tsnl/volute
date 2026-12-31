//! What happens when a count is wrong, which no program can show, and how many blocks of memory a program takes.

use std::path::{Path, PathBuf};
use std::process::Command;

use volute::ir::{Block, Body, Local, Program, Statement};
use volute::{elab, emit, layout, modules, package, perceus, specialize, wasm};

const LIST: &str = "import { arc }
    List := enum { Nil, Cons { head: i32, tail: Arc(List) } };
    upto (n: i32, list: List) List :=
      if (n == 0) list else upto(n - 1, List.Cons { head := n, tail := arc.new(list) });
    sum (list: List, total: i32) i32 := match (list) {
      List.Nil => total;
      List.Cons { head, tail } => sum(arc.get(tail), total + head);
    };";

/// The one left out is of `tail`, once `sum` has read what is in it.
#[test]
fn a_release_left_out_is_a_leak() {
    let main = "main () i32 := sum(upto(5, List.Nil), 0);";
    let is_of_tail = |it: &Statement| matches!(it, Statement::Release(Local(3)));
    let (complaint, status) = run("leak", &[LIST, main].concat(), is_of_tail);
    assert_eq!(complaint, "leak: blocks still held at the end: 5\n");
    assert_eq!(status, 2);
}

#[test]
fn a_retain_left_out_is_a_trap() {
    let twin = "import { arc }
        Pair := { left: Arc(i32), right: Arc(i32) };
        twin (box: Arc(i32)) Pair := { left := box, right := box };
        main () i32 := (pair := twin(arc.new(1)); 0);";
    let (complaint, status) = run("trap", twin, |it| matches!(it, Statement::Retain(_)));
    assert!(
        complaint.contains("RuntimeError: unreachable"),
        "{complaint}"
    );
    assert_eq!(status, 1);
}

#[test]
fn a_box_is_one_block() {
    let main = "Size := { width: i32, height: i32, name: Text };
        main () i32 := arc.get(arc.new(Size { width := 1, height := 2, name := \"\" })).width;";
    assert_eq!(
        memory_of("a_block", &[LIST, main].concat()),
        "1 blocks, 1 pages\n"
    );
}

/// A thousand blocks of 32 bytes are half a page.
#[test]
fn what_is_freed_is_handed_out_again() {
    let main = "again (n: i32, total: i32) i32 :=
          if (n == 0) total else again(n - 1, total + sum(upto(1000, List.Nil), 0));
        main () i32 := again(1000, 0);";
    assert_eq!(
        memory_of("again", &[LIST, main].concat()),
        "1000000 blocks, 1 pages\n"
    );
}

/// How many blocks a program was given, and how large its memory was at the end.
fn memory_of(name: &str, program: &str) -> String {
    let package = built(name, &counted(program));
    let script = "
        import { readFile } from 'node:fs/promises';
        const { instance } = await WebAssembly.instantiate(await readFile(process.argv[1]), {});
        instance.exports.main();
        const { allocated, memory } = instance.exports;
        console.log(`${allocated.value} blocks, ${memory.buffer.byteLength / 65536} pages`);";
    let mut node = Command::new("node");
    let node = node.args(["--input-type=module", "-e", script]);
    let ran = node.arg(package.join("program.wasm")).output().unwrap();
    assert!(
        ran.status.success(),
        "{}",
        String::from_utf8_lossy(&ran.stderr)
    );
    String::from_utf8(ran.stdout).unwrap()
}

/// What the program writes to standard error, and its status, with the one statement that is so left out.
fn run(name: &str, program: &str, is_left_out: impl Fn(&Statement) -> bool) -> (String, i32) {
    let mut program = counted(program);
    let blocks = program.functions.iter_mut();
    let blocks = blocks.filter_map(|function| match &mut function.body {
        Body::Block(block) => Some(leave_out(block, &is_left_out)),
        Body::Host { .. } => None,
    });
    assert_eq!(blocks.sum::<usize>(), 1);
    let main = built(name, &program).join("main.mjs");
    let ran = Command::new("node").arg(main).output().unwrap();
    let complaint = String::from_utf8(ran.stderr).unwrap();
    (complaint, ran.status.code().unwrap())
}

/// How many there were.
fn leave_out(block: &mut Block, is_left_out: &impl Fn(&Statement) -> bool) -> usize {
    let before = block.len();
    block.retain(|statement| !is_left_out(statement));
    let mut count = before - block.len();
    for statement in block {
        if let Statement::Switch(_, _, blocks) = statement {
            let inner = blocks.iter_mut().map(|block| leave_out(block, is_left_out));
            count += inner.sum::<usize>();
        }
    }
    count
}

fn counted(program: &str) -> Program {
    let modules = modules::read(Path::new("main.volute"), program).unwrap();
    let lowered = specialize::specialize(&elab::elaborate(&modules).unwrap()).unwrap();
    let layouts = layout::layouts(&lowered).unwrap();
    perceus::count(lowered, &layouts)
}

fn built(name: &str, program: &Program) -> PathBuf {
    let directory = Path::new(env!("CARGO_TARGET_TMPDIR")).join(name);
    let layouts = layout::layouts(program).unwrap();
    let module = wasm::encode(&emit::emit(program, &layouts));
    package::write(&directory, &module).unwrap();
    directory
}
