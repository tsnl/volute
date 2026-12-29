//! The functions that are the same in every module.

use crate::wasm::{Function, Instr, PAGE, ValType};

//
// Public API
//

/// The functions, in their order.
#[derive(Clone, Copy)]
pub enum Helper {
    /// Division where no instruction gives an answer for every operand.
    Quotient,
    Remainder,
    /// Takes a size, a multiple of 16, and gives the address of a block that one holds.
    Allocate,
    Free,
    Retain,
    /// Gives 1 if no one holds the block any more. The caller frees it, once it has read what is there.
    Release,
}

pub const HELPERS: usize = 6;

/// `lists` is the address of the lists of free blocks. For each size there is the first free block of that size, and
/// each block has the address of the next one where its value was.
pub fn helpers(lists: usize) -> [Function; HELPERS] {
    let [allocate, free] = [allocate(lists), free(lists)];
    [quotient(), remainder(), allocate, free, retain(), release()]
}

pub const BLOCK_ALIGN: usize = 16;

/// How much of memory the lists take, where no block has more bytes than this.
pub fn size_of_lists(largest: usize) -> usize {
    largest / 2 + 8
}

/// A module's first globals are those that the functions use.
pub const GLOBALS: [ValType; 3] = [ValType::I64; 3];

/// The end of the last block.
pub const TOP: usize = 0;
/// How many blocks are held.
pub const LIVE: usize = 1;
/// How many were ever handed out.
pub const ALLOCATED: usize = 2;

//
// The allocator: it hands out a free block of the same size, or else the next bytes that were never handed out (Knuth,
// "The Art of Computer Programming", volume 1, section 2.5, has the allocators that do more). A block has 16 bytes in
// front of the address it is known by: its size, and its count, how many hold it. It is freed when no one does
//

const HEADER: i64 = 16;
const SIZE_BEFORE: i64 = 16;
const COUNT_BEFORE: i64 = 8;

fn allocate(lists: usize) -> Function {
    let [size, list, block] = [0, 1, 2].map(Instr::LocalGet);
    let [set_list, set_block] = [1, 2].map(Instr::LocalSet);
    let body = [
        list_of(lists, vec![size.clone()]),
        vec![set_list, list.clone(), Instr::I64Load(0), set_block.clone()],
        vec![block.clone(), Instr::I64Eqz, Instr::If],
        vec![
            Instr::GlobalGet(TOP),
            Instr::I64Const(HEADER),
            Instr::I64Add,
        ],
        vec![set_block, block.clone(), size.clone(), Instr::I64Add],
        vec![Instr::GlobalSet(TOP)],
        grow(),
        before(block.clone(), SIZE_BEFORE),
        vec![size, Instr::I64Store(0), Instr::Else],
        vec![list, block.clone(), Instr::I64Load(0), Instr::I64Store(0)],
        vec![Instr::End],
        before(block.clone(), COUNT_BEFORE),
        vec![Instr::I64Const(1), Instr::I64Store(0)],
        change(LIVE, Instr::I64Add),
        change(ALLOCATED, Instr::I64Add),
        vec![block],
    ];
    Function {
        parameters: vec![ValType::I64],
        results: vec![ValType::I64],
        locals: vec![ValType::I64; 2],
        body: body.concat(),
    }
}

fn free(lists: usize) -> Function {
    let [block, list] = [0, 1].map(Instr::LocalGet);
    let size = [before(block.clone(), SIZE_BEFORE), vec![Instr::I64Load(0)]];
    let body = [
        list_of(lists, size.concat()),
        vec![Instr::LocalSet(1)],
        vec![block.clone(), list.clone(), Instr::I64Load(0)],
        vec![Instr::I64Store(0), list, block, Instr::I64Store(0)],
        change(LIVE, Instr::I64Sub),
    ];
    Function {
        parameters: vec![ValType::I64],
        results: vec![],
        locals: vec![ValType::I64],
        body: body.concat(),
    }
}

/// The address of the first free block of a size: there are 8 bytes for each multiple of 16.
fn list_of(lists: usize, size: Vec<Instr>) -> Vec<Instr> {
    let half = [Instr::I64Const(1), Instr::I64ShrU];
    let add = [Instr::I64Const(lists as i64), Instr::I64Add];
    [&size[..], &half, &add].concat()
}

/// Makes the memory as long as the blocks need, and traps where there is no room.
fn grow() -> Vec<Instr> {
    let round_up = [Instr::I64Const(PAGE as i64 - 1), Instr::I64Add];
    let in_pages = [
        Instr::I64Const(PAGE.trailing_zeros().into()),
        Instr::I64ShrU,
    ];
    let needed = [&[Instr::GlobalGet(TOP)][..], &round_up, &in_pages].concat();
    let is_short = [Instr::MemorySize, Instr::I64GtU, Instr::If];
    let grow = [Instr::MemorySize, Instr::I64Sub, Instr::MemoryGrow];
    let is_refused = [Instr::I64Const(-1), Instr::I64Eq, Instr::If];
    let trap = [Instr::Unreachable, Instr::End, Instr::End];
    [&needed[..], &is_short, &needed, &grow, &is_refused, &trap].concat()
}

fn before(block: Instr, bytes: i64) -> Vec<Instr> {
    vec![block, Instr::I64Const(bytes), Instr::I64Sub]
}

fn change(global: usize, by_one: Instr) -> Vec<Instr> {
    let (get, set) = (Instr::GlobalGet(global), Instr::GlobalSet(global));
    vec![get, Instr::I64Const(1), by_one, set]
}

//
// Counts, which threads may share. One that is below 1 is of a block that no one holds: a mistake of the compiler's
//

fn retain() -> Function {
    counted(Instr::I64AtomicRmwAdd, vec![], vec![])
}

fn release() -> Function {
    let was_the_last = [WAS, Instr::I64Const(1), Instr::I64Eq];
    counted(
        Instr::I64AtomicRmwSub,
        was_the_last.to_vec(),
        vec![ValType::I32],
    )
}

/// What the count was.
const WAS: Instr = Instr::LocalGet(1);

fn counted(by_one: Instr, answer: Vec<Instr>, results: Vec<ValType>) -> Function {
    let body = [
        before(Instr::LocalGet(0), COUNT_BEFORE),
        vec![Instr::I64Const(1), by_one, Instr::LocalSet(1)],
        vec![WAS, Instr::I64Const(1), Instr::I64LtS],
        vec![Instr::If, Instr::Unreachable, Instr::End],
        answer,
    ];
    Function {
        parameters: vec![ValType::I64],
        results,
        locals: vec![ValType::I64],
        body: body.concat(),
    }
}

//
// Division that never traps: `i32.div_s` does on a zero divisor, and on the least number over -1, whose quotient
// does not fit; `i32.rem_s` on a zero divisor alone
//

const DIVIDEND: Instr = Instr::LocalGet(0);
const DIVISOR: Instr = Instr::LocalGet(1);

fn quotient() -> Function {
    let least_over_minus_one = [Instr::I32Const(0), DIVIDEND, Instr::I32Sub];
    let body = [
        when_divisor_is(0, &[Instr::I32Const(0)]),
        when_divisor_is(-1, &least_over_minus_one),
        vec![DIVIDEND, DIVISOR, Instr::I32DivS],
    ];
    divided(body.concat())
}

fn remainder() -> Function {
    let by_zero = when_divisor_is(0, &[DIVIDEND]);
    divided([by_zero, vec![DIVIDEND, DIVISOR, Instr::I32RemS]].concat())
}

fn divided(body: Vec<Instr>) -> Function {
    Function {
        parameters: vec![ValType::I32, ValType::I32],
        results: vec![ValType::I32],
        locals: vec![],
        body,
    }
}

fn when_divisor_is(number: i32, answer: &[Instr]) -> Vec<Instr> {
    let test = [DIVISOR, Instr::I32Const(number), Instr::I32Eq, Instr::If];
    [&test, answer, &[Instr::Return, Instr::End]].concat()
}
