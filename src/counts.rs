//! What a running program needs to hold values in memory, the same in every module. A block has 16 bytes in front of the
//! address it is known by: its size, and its count, how many hold it. It is freed when no one does.

use crate::wasm::{Function, Instr, PAGE, ValType};

//
// Public API
//

/// Each is a function of a module, in this order.
#[derive(Clone, Copy)]
pub enum Counting {
    /// Takes a size, a multiple of 16, and gives the address of a block that one holds.
    Allocate,
    Free,
    Retain,
    /// Gives 1 if no one holds the block any more. The caller frees it, once it has read what is there.
    Release,
}

pub const COUNTING: [Counting; 4] = [
    Counting::Allocate,
    Counting::Free,
    Counting::Retain,
    Counting::Release,
];

/// Where a module has what the functions use: an address, and the numbers of three globals.
pub struct Heap {
    /// For each size, the first free block of that size. Each block has the address of the next one where its value was.
    pub free: usize,
    /// The end of the last block.
    pub top: usize,
    /// How many blocks are held.
    pub live: usize,
    /// How many were ever handed out.
    pub allocated: usize,
}

pub const BLOCK_ALIGN: usize = 16;

/// How much of memory `Heap::free` takes, where no block has more bytes than this.
pub fn size_of_free(largest: usize) -> usize {
    largest / 2 + 8
}

pub fn counting(function: Counting, heap: &Heap) -> Function {
    match function {
        Counting::Allocate => allocate(heap),
        Counting::Free => free(heap),
        Counting::Retain => retain(),
        Counting::Release => release(),
    }
}

//
// The allocator: it hands out a free block of the same size, or else the next bytes that were never handed out (Knuth,
// "The Art of Computer Programming", volume 1, section 2.5, has the allocators that do more)
//

const HEADER: i64 = 16;
const SIZE_BEFORE: i64 = 16;
const COUNT_BEFORE: i64 = 8;

fn allocate(heap: &Heap) -> Function {
    let [size, list, block] = [0, 1, 2].map(Instr::LocalGet);
    let [set_list, set_block] = [1, 2].map(Instr::LocalSet);
    let top = Instr::GlobalGet(heap.top);
    let body = [
        list_of(heap, vec![size.clone()]),
        vec![set_list, list.clone(), Instr::I64Load(0), set_block.clone()],
        vec![block.clone(), Instr::I64Eqz, Instr::If],
        vec![top.clone(), Instr::I64Const(HEADER), Instr::I64Add],
        vec![set_block, block.clone(), size.clone(), Instr::I64Add],
        vec![Instr::GlobalSet(heap.top)],
        grow_to(top),
        before(block.clone(), SIZE_BEFORE),
        vec![size, Instr::I64Store(0), Instr::Else],
        vec![list, block.clone(), Instr::I64Load(0), Instr::I64Store(0)],
        vec![Instr::End],
        before(block.clone(), COUNT_BEFORE),
        vec![Instr::I64Const(1), Instr::I64Store(0)],
        change(heap.live, Instr::I64Add),
        change(heap.allocated, Instr::I64Add),
        vec![block],
    ];
    Function {
        parameters: vec![ValType::I64],
        results: vec![ValType::I64],
        locals: vec![ValType::I64; 2],
        body: body.concat(),
    }
}

fn free(heap: &Heap) -> Function {
    let [block, list] = [0, 1].map(Instr::LocalGet);
    let size = [before(block.clone(), SIZE_BEFORE), vec![Instr::I64Load(0)]];
    let body = [
        list_of(heap, size.concat()),
        vec![Instr::LocalSet(1)],
        vec![block.clone(), list.clone(), Instr::I64Load(0)],
        vec![Instr::I64Store(0), list, block, Instr::I64Store(0)],
        change(heap.live, Instr::I64Sub),
    ];
    Function {
        parameters: vec![ValType::I64],
        results: vec![],
        locals: vec![ValType::I64],
        body: body.concat(),
    }
}

/// The address of the first free block of a size: there are 8 bytes for each multiple of 16.
fn list_of(heap: &Heap, size: Vec<Instr>) -> Vec<Instr> {
    let half = [Instr::I64Const(1), Instr::I64ShrU];
    let add = [Instr::I64Const(heap.free as i64), Instr::I64Add];
    [&size[..], &half, &add].concat()
}

/// Traps where there is no room for a memory that ends at `top`.
fn grow_to(top: Instr) -> Vec<Instr> {
    let page_bits = Instr::I64Const(PAGE.trailing_zeros().into());
    let end = [Instr::MemorySize, page_bits.clone(), Instr::I64Shl];
    let whole_page = [Instr::I64Const(PAGE as i64 - 1), Instr::I64Add];
    let is_refused = [Instr::I64Const(-1), Instr::I64Eq];
    let body = [
        vec![top.clone()],
        end.to_vec(),
        vec![Instr::I64GtU, Instr::If, top],
        end.to_vec(),
        vec![Instr::I64Sub],
        whole_page.to_vec(),
        vec![page_bits, Instr::I64ShrU, Instr::MemoryGrow],
        is_refused.to_vec(),
        vec![Instr::If, Instr::Unreachable, Instr::End, Instr::End],
    ];
    body.concat()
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
