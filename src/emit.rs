use std::ops::Range;

use crate::counts::{BLOCK_ALIGN, COUNTING, Counting, Heap, counting, size_of_free};
use crate::ir::{self, Block, DataId, FunctionId, Local, Program, Statement, Type, Value};
use crate::layout::{Layouts, Leaf, ranges};
use crate::primitives::{Code, Helper};
use crate::wasm::{Export, Function, Import, Instr, Module, ValType, zero};

//
// Public API
//

/// The functions of every module come first, then those that count what a value holds, and then the program's.
pub fn emit(program: &Program, layouts: &Layouts) -> Module {
    let constants = program.constants.iter();
    let constants: Vec<Vec<ValType>> = constants.map(|id| result(program, layouts, *id)).collect();
    let mut globals = constants.concat();
    let top = globals.len();
    globals.extend([ValType::I64; 3]);
    let heap = Heap {
        free: program.data.len().next_multiple_of(8),
        top,
        live: top + 1,
        allocated: top + 2,
    };
    let emitter = Emitter {
        program,
        layouts,
        constants: ranges(constants.iter().map(Vec::len)),
        counted: counted(program, layouts),
    };
    let mut imports = Vec::new();
    let mut functions: Vec<Function> = HELPERS.map(helper).into();
    functions.extend(COUNTING.map(|function| counting(function, &heap)));
    functions.extend(emitter.counts());
    for function in &program.functions {
        functions.push(match &function.body {
            ir::Body::Block(block) => emitter.defined(function, block),
            ir::Body::Host { module, name } => {
                let [parameters, results] = emitter.signature(function);
                imports.push(Import {
                    module: module.clone(),
                    name: name.clone(),
                    parameters: at_the_host(&parameters),
                    results: results.clone(),
                });
                through(imports.len() - 1, parameters, results)
            }
        });
    }
    let mut data = program.data.clone();
    data.resize(emitter.end_of_free(&heap), 0);
    functions.push(emitter.start(&heap, data.len()));
    Module {
        imports,
        exports: vec![
            Export::Function("main", functions.len() - 1),
            Export::Memory("memory"),
            Export::Global("live", heap.live),
            Export::Global("allocated", heap.allocated),
        ],
        functions,
        globals,
        data,
    }
}

fn result(program: &Program, layouts: &Layouts, function: FunctionId) -> Vec<ValType> {
    layouts.locals(program.functions[function.0].result)
}

/// The structs and enums that may hold a box.
fn counted(program: &Program, layouts: &Layouts) -> Vec<DataId> {
    let types = (0..program.types.len()).map(DataId);
    types
        .filter(|id| layouts.is_counted(Type::Data(*id)))
        .collect()
}

/// What every function is written from.
struct Emitter<'p> {
    program: &'p Program,
    layouts: &'p Layouts,
    /// Which globals are the leaves of each constant.
    constants: Vec<Range<usize>>,
    /// Each has a function to retain a value and one to release it.
    counted: Vec<DataId>,
}

//
// The numbers of the functions
//

impl Emitter<'_> {
    fn call(&self, function: FunctionId) -> Instr {
        Instr::Call(self.number(function))
    }

    fn number(&self, function: FunctionId) -> usize {
        self.first_count() + self.program.arcs.len() + 2 * self.counted.len() + function.0
    }

    fn first_count(&self) -> usize {
        HELPERS.len() + COUNTING.len()
    }

    /// The function that takes the leaves of a value and retains what it holds.
    fn retain(&self, ty: Type) -> usize {
        match ty {
            Type::Arc(_) => number_of(Counting::Retain),
            ty => self.count_of_data(ty),
        }
    }

    fn release(&self, ty: Type) -> usize {
        match ty {
            Type::Arc(arc) => self.first_count() + arc.0,
            ty => self.count_of_data(ty) + 1,
        }
    }

    fn count_of_data(&self, ty: Type) -> usize {
        let mut counted = self.counted.iter();
        let place = counted.position(|id| Type::Data(*id) == ty).unwrap();
        self.first_count() + self.program.arcs.len() + 2 * place
    }
}

fn number_of(function: Counting) -> usize {
    HELPERS.len() + function as usize
}

//
// The start: each constant has a global for each of its leaves, computed before `main` runs and held until it is done
//

impl Emitter<'_> {
    /// Leaves the result of `main` on the stack. Blocks begin where the memory that the module comes with ends.
    fn start(&self, heap: &Heap, end: usize) -> Function {
        let first = end.next_multiple_of(BLOCK_ALIGN);
        let constants = || self.program.constants.iter().zip(&self.constants);
        let compute = constants().flat_map(|(id, globals)| {
            let store = globals.clone().rev().map(Instr::GlobalSet);
            [self.call(*id)].into_iter().chain(store)
        });
        let types = constants().map(|(id, globals)| (self.program.functions[id.0].result, globals));
        let counted = types.filter(|(ty, _)| self.layouts.is_counted(*ty));
        let release = counted.flat_map(|(ty, globals)| {
            let release = Instr::Call(self.release(ty));
            globals.clone().map(Instr::GlobalGet).chain([release])
        });
        let begin = [Instr::I64Const(first as i64), Instr::GlobalSet(heap.top)];
        let run = compute.chain([self.call(self.program.main)]);
        Function {
            parameters: vec![],
            results: result(self.program, self.layouts, self.program.main),
            locals: vec![],
            body: begin.into_iter().chain(run).chain(release).collect(),
        }
    }

    /// The memory of a program without boxes is its texts.
    fn end_of_free(&self, heap: &Heap) -> usize {
        let sizes = self.program.arcs.iter().map(|held| self.size(*held));
        let end = sizes.max().map(|largest| heap.free + size_of_free(largest));
        end.unwrap_or(self.program.data.len())
    }

    /// How much a box of this has room for.
    fn size(&self, held: Type) -> usize {
        let size = self.layouts.memory(held).size;
        size.max(1).next_multiple_of(BLOCK_ALIGN)
    }
}

//
// Boxes, and what a value holds of them: which boxes those are follows from its type, and from its tag
//

impl Emitter<'_> {
    /// In the order of their numbers.
    fn counts(&self) -> Vec<Function> {
        let arcs = self.program.arcs.iter();
        let arcs = arcs.map(|held| self.release_of_box(*held));
        let data = self.counted.iter().flat_map(|id| {
            let retain = self.for_each_box(*id, |ty, _| Instr::Call(self.retain(ty)));
            let release = self.for_each_box(*id, |ty, is_last| match is_last {
                true => Instr::ReturnCall(self.release(ty)),
                false => Instr::Call(self.release(ty)),
            });
            [retain, release]
        });
        arcs.chain(data).collect()
    }

    /// The last to hold a box frees it, and then releases what was in it. That is a tail call, so however long a chain
    /// of boxes is, dropping it takes no stack.
    fn release_of_box(&self, held: Type) -> Function {
        let address = Instr::LocalGet(0);
        let is_last = vec![address.clone(), Instr::Call(number_of(Counting::Release))];
        let free = vec![address.clone(), Instr::Call(number_of(Counting::Free))];
        let freed = match self.layouts.is_counted(held) {
            true => {
                let release = vec![Instr::ReturnCall(self.release(held))];
                [self.read(&address, held), free, release].concat()
            }
            false => free,
        };
        let body = [is_last, vec![Instr::If], freed, vec![Instr::End]];
        Function {
            parameters: vec![ValType::I64],
            results: vec![],
            locals: vec![],
            body: body.concat(),
        }
    }

    /// Takes the leaves of a value, and calls what counts each of its fields that may hold a box.
    fn for_each_box(&self, id: DataId, call: impl Fn(Type, bool) -> Instr) -> Function {
        let leaves = self.layouts.locals(Type::Data(id));
        let gets: Vec<Instr> = (0..leaves.len()).map(Instr::LocalGet).collect();
        let cases = &self.program.types[id.0].cases;
        let of_a_case = |case: usize| {
            let fields = self.layouts.released(id, case);
            let counts = fields.iter().map(|number| {
                let call = call(cases[case][*number], Some(number) == fields.last());
                [self.field(&gets, id, case, *number), vec![call]].concat()
            });
            counts.collect::<Vec<_>>().concat()
        };
        let cases: Vec<Vec<Instr>> = (0..cases.len()).map(of_a_case).collect();
        let tag = &gets[..self.layouts.tag(id).len()];
        Function {
            body: match tag.is_empty() {
                true => cases.concat(),
                false => switch(tag, &(0..cases.len()).collect::<Vec<_>>(), cases),
            },
            parameters: leaves,
            results: vec![],
            locals: vec![],
        }
    }

    /// The field of a value whose leaves these instructions get.
    fn field(&self, gets: &[Instr], id: DataId, case: usize, number: usize) -> Vec<Instr> {
        let tag = self.layouts.tag(id).len();
        let own = self.layouts.own(id, case);
        let shared = self.layouts.leaves(Type::Data(id));
        let leaves = self.layouts.field(id, case, number);
        let read = leaves.flat_map(|index| {
            let get = gets[tag + index].clone();
            let convert = convert(shared[tag + index].local(), own[index].local());
            [vec![get], convert].concat()
        });
        read.collect()
    }

    /// The leaves of what lies at an address.
    fn read(&self, address: &Instr, held: Type) -> Vec<Instr> {
        let leaves = self.layouts.leaves(held).into_iter();
        let places = leaves.zip(self.layouts.memory(held).places);
        let read = places.flat_map(|(leaf, place)| [address.clone(), load(leaf, place)]);
        read.collect()
    }

    /// Puts what these instructions get, the leaves of a value, in a block of its own, whose address goes in a local.
    fn boxed(&self, held: Type, gets: Vec<Instr>, address: usize) -> Vec<Instr> {
        let size = Instr::I64Const(self.size(held) as i64);
        let allocate = Instr::Call(number_of(Counting::Allocate));
        let leaves = self.layouts.leaves(held).into_iter();
        let places = leaves.zip(self.layouts.memory(held).places).zip(gets);
        let write = places
            .flat_map(|((leaf, place), get)| [Instr::LocalGet(address), get, store(leaf, place)]);
        let allocated = [size, allocate, Instr::LocalSet(address)];
        allocated.into_iter().chain(write).collect()
    }
}

fn load(leaf: Leaf, place: usize) -> Instr {
    match leaf {
        Leaf::I8 => Instr::I32Load8U(place),
        Leaf::I32 => Instr::I32Load(place),
        Leaf::I64 => Instr::I64Load(place),
    }
}

fn store(leaf: Leaf, place: usize) -> Instr {
    match leaf {
        Leaf::I8 => Instr::I32Store8(place),
        Leaf::I32 => Instr::I32Store(place),
        Leaf::I64 => Instr::I64Store(place),
    }
}

/// Runs the block that `taken` has for the number that `get` leaves on the stack.
fn switch(get: &[Instr], taken: &[usize], blocks: Vec<Vec<Instr>>) -> Vec<Instr> {
    match taken[..] {
        [zero, one] => [
            get,
            &[Instr::If],
            &blocks[one],
            &[Instr::Else],
            &blocks[zero],
            &[Instr::End],
        ]
        .concat(),
        _ => table(get, taken, blocks),
    }
}

/// A branch to a `Block` goes on after its `End`. There is a `Block` for each block to run, which stands after the
/// `End`, the first one's innermost, and one around them all, which each then leaves.
fn table(get: &[Instr], taken: &[usize], blocks: Vec<Vec<Instr>>) -> Vec<Instr> {
    let count = blocks.len();
    let run = |(number, block): (usize, Vec<Instr>)| {
        let leave = Instr::Br(count - 1 - number);
        [vec![Instr::End], block, vec![leave]].concat()
    };
    [
        vec![Instr::Block; count + 1],
        get.to_vec(),
        vec![Instr::BrTable(taken.to_vec())],
        blocks.into_iter().enumerate().flat_map(run).collect(),
        vec![Instr::End],
    ]
    .concat()
}

//
// The program's functions
//

impl Emitter<'_> {
    /// The leaves of the parameters and of the result.
    fn signature(&self, function: &ir::Function) -> [Vec<ValType>; 2] {
        let parameters = function.locals[..function.parameters].iter();
        let parameters = parameters.flat_map(|ty| self.layouts.locals(*ty)).collect();
        [parameters, self.layouts.locals(function.result)]
    }

    /// Parameters are the first locals here too. Every path through the body returns, which WebAssembly's validator
    /// does not see where the paths are the arms of an `if`: the last instruction tells it.
    fn defined(&self, function: &ir::Function, block: &Block) -> Function {
        let locals = function.locals.iter();
        let locals: Vec<Vec<ValType>> = locals.map(|ty| self.layouts.locals(*ty)).collect();
        let body = Body {
            emitter: self,
            types: &function.locals,
            leaves: ranges(locals.iter().map(Vec::len)),
        };
        let [parameters, results] = self.signature(function);
        Function {
            parameters,
            results,
            locals: locals[function.parameters..].concat(),
            body: [body.block(block), vec![Instr::Unreachable]].concat(),
        }
    }
}

/// A value on the stack is its leaves, the first deepest. So one is stored last leaf first.
struct Body<'p> {
    emitter: &'p Emitter<'p>,
    types: &'p [Type],
    /// Which of WebAssembly's locals are the leaves of each local.
    leaves: Vec<Range<usize>>,
}

impl Body<'_> {
    fn block(&self, statements: &[Statement]) -> Vec<Instr> {
        let statements = statements.iter();
        statements.flat_map(|it| self.statement(it)).collect()
    }

    fn statement(&self, statement: &Statement) -> Vec<Instr> {
        match statement {
            Statement::Let(local, Value::Operate(row, held)) if matches!(row.code, Code::Box) => {
                let (held, gets) = (self.types[held[0].0], self.get_all(held));
                self.emitter.boxed(held, gets, self.leaves[local.0].start)
            }
            Statement::Let(local, value) => {
                let store = self.leaves[local.0].clone().rev().map(Instr::LocalSet);
                self.compute(value, self.types[local.0])
                    .into_iter()
                    .chain(store)
                    .collect()
            }
            Statement::Switch(local, taken, blocks) => {
                let blocks = blocks.iter().map(|block| self.block(block)).collect();
                switch(&self.get(local), taken, blocks)
            }
            Statement::Return(local) => [self.get(local), vec![Instr::Return]].concat(),
            Statement::Tail(function, arguments) => {
                let call = Instr::ReturnCall(self.emitter.number(*function));
                [self.get_all(arguments), vec![call]].concat()
            }
            Statement::Retain(local) => {
                let retain = self.emitter.retain(self.types[local.0]);
                [self.get(local), vec![Instr::Call(retain)]].concat()
            }
            Statement::Release(local) => {
                let release = self.emitter.release(self.types[local.0]);
                [self.get(local), vec![Instr::Call(release)]].concat()
            }
        }
    }

    fn compute(&self, value: &Value, ty: Type) -> Vec<Instr> {
        match value {
            Value::Number(bits) => vec![Instr::I32Const(*bits as i32)],
            Value::Text(bytes) => [bytes.start, bytes.len(), 0]
                .map(|number| Instr::I64Const(number as i64))
                .to_vec(),
            Value::Unit => vec![],
            Value::Copy(local) => self.get(local),
            Value::Operate(primitive, operands) => {
                let operands = self.get_all(operands);
                match primitive.code {
                    Code::Inline(instructions) => [&operands, instructions].concat(),
                    Code::Call(helper) => [operands, vec![Instr::Call(helper as usize)]].concat(),
                    Code::Box => unreachable!("a block is written where its address is bound"),
                    Code::Unbox => self.emitter.read(&operands[0], ty),
                }
            }
            Value::Call(function, arguments) => {
                [self.get_all(arguments), vec![self.emitter.call(*function)]].concat()
            }
            Value::Constant(constant) => {
                let globals = self.emitter.constants[constant.0].clone();
                globals.map(Instr::GlobalGet).collect()
            }
            Value::Make(case, fields) => self.make(ty, *case, fields),
            Value::Field(subject, case, number) => {
                let (id, gets) = (self.data(subject), self.get(subject));
                self.emitter.field(&gets, id, *case, *number)
            }
            Value::Tag(subject) => {
                let tag = self.emitter.layouts.tag(self.data(subject));
                self.get(subject)[..tag.len()].to_vec()
            }
        }
    }

    /// The leaves that only longer cases have are 0.
    fn make(&self, ty: Type, case: usize, fields: &[Local]) -> Vec<Instr> {
        let Type::Data(id) = ty else {
            unreachable!("only a struct and an enum are made")
        };
        let layouts = self.emitter.layouts;
        let (tag, own) = (layouts.tag(id).len(), layouts.own(id, case));
        let (fields, shared) = (self.get_all(fields), layouts.locals(ty));
        let shared = shared.into_iter().skip(tag);
        let payload = shared.enumerate().flat_map(|(index, leaf)| {
            let given = own.get(index).zip(fields.get(index));
            given.map_or(vec![zero(leaf)], |(own, get)| {
                [vec![get.clone()], convert(own.local(), leaf)].concat()
            })
        });
        vec![Instr::I32Const(case as i32); tag]
            .into_iter()
            .chain(payload)
            .collect()
    }

    fn data(&self, local: &Local) -> DataId {
        match self.types[local.0] {
            Type::Data(id) => id,
            _ => unreachable!("only a struct and an enum have cases"),
        }
    }

    fn get_all(&self, locals: &[Local]) -> Vec<Instr> {
        locals.iter().flat_map(|local| self.get(local)).collect()
    }

    fn get(&self, local: &Local) -> Vec<Instr> {
        let leaves = self.leaves[local.0].clone();
        leaves.map(Instr::LocalGet).collect()
    }
}

//
// Leaves of two widths, and the host's: a JavaScript number is an `f64`, which holds every address
//

/// What makes a leaf of the first type one of the second.
fn convert(from: ValType, to: ValType) -> Vec<Instr> {
    match (from, to) {
        (ValType::I32, ValType::I64) => vec![Instr::I64ExtendI32U],
        (ValType::I64, ValType::I32) => vec![Instr::I32WrapI64],
        (ValType::I64, ValType::F64) => vec![Instr::F64ConvertI64U],
        _ => vec![],
    }
}

fn at_the_host(leaves: &[ValType]) -> Vec<ValType> {
    let crossed = |leaf: &ValType| match leaf {
        ValType::I64 => ValType::F64,
        leaf => *leaf,
    };
    leaves.iter().map(crossed).collect()
}

/// A function that calls an import.
fn through(import: usize, parameters: Vec<ValType>, results: Vec<ValType>) -> Function {
    let crossed = at_the_host(&parameters);
    let pass = parameters.iter().zip(crossed).enumerate();
    let pass = pass.flat_map(|(index, (from, to))| {
        [vec![Instr::LocalGet(index)], convert(*from, to)].concat()
    });
    Function {
        body: pass.chain([Instr::CallImport(import)]).collect(),
        parameters,
        results,
        locals: vec![],
    }
}

//
// Division that never traps: `i32.div_s` does on a zero divisor, and on the least number over -1, whose quotient
// does not fit; `i32.rem_s` on a zero divisor alone
//

/// In the order that `Helper` counts them.
const HELPERS: [Helper; 2] = [Helper::Quotient, Helper::Remainder];

const DIVIDEND: Instr = Instr::LocalGet(0);
const DIVISOR: Instr = Instr::LocalGet(1);

fn helper(helper: Helper) -> Function {
    let body = match helper {
        Helper::Quotient => [
            when_divisor_is(0, &[Instr::I32Const(0)]),
            when_divisor_is(-1, &[Instr::I32Const(0), DIVIDEND, Instr::I32Sub]),
            vec![DIVIDEND, DIVISOR, Instr::I32DivS],
        ]
        .concat(),
        Helper::Remainder => [
            when_divisor_is(0, &[DIVIDEND]),
            vec![DIVIDEND, DIVISOR, Instr::I32RemS],
        ]
        .concat(),
    };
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
