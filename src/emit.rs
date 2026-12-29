use std::ops::Range;

use crate::helpers::{self, BLOCK_ALIGN, HELPERS, Helper, helpers, size_of_lists};
use crate::ir::{self, Block, DataId, FunctionId, Local, Program, Statement, Type, Value};
use crate::layout::{Layouts, Leaf, ranges};
use crate::primitives::Code;
use crate::wasm::{Export, Function, Import, Instr, Module, ValType, zero};

//
// Public API
//

/// The functions of every module come first, then those that count what a value holds, and then the program's.
pub fn emit(program: &Program, layouts: &Layouts) -> Module {
    let constants = program.constants.iter();
    let constants: Vec<Vec<ValType>> = constants.map(|id| result(program, layouts, *id)).collect();
    let globals = [vec![helpers::GLOBALS.to_vec()], constants].concat();
    let emitter = Emitter {
        program,
        layouts,
        constants: ranges(globals.iter().map(Vec::len)).split_off(1),
        counted: counted(program, layouts),
        lists: program.data.len().next_multiple_of(8),
    };
    let mut imports = Vec::new();
    let mut functions: Vec<Function> = helpers(emitter.lists).into();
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
    data.resize(emitter.end_of_lists(), 0);
    functions.push(emitter.start(data.len()));
    Module {
        imports,
        exports: vec![
            Export::Function("main", functions.len() - 1),
            Export::Memory("memory"),
            Export::Global("live", helpers::LIVE),
            Export::Global("allocated", helpers::ALLOCATED),
        ],
        functions,
        globals: globals.concat(),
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
    /// Where the lists of free blocks are, after the texts.
    lists: usize,
}

//
// The numbers of the functions
//

impl Emitter<'_> {
    fn call(&self, function: FunctionId) -> Instr {
        Instr::Call(self.number(function))
    }

    fn number(&self, function: FunctionId) -> usize {
        HELPERS + self.program.arcs.len() + 2 * self.counted.len() + function.0
    }

    /// The function that takes the leaves of a value and retains what it holds.
    fn retain(&self, ty: Type) -> usize {
        match ty {
            Type::Arc(_) => Helper::Retain as usize,
            ty => self.count_of_data(ty),
        }
    }

    fn release(&self, ty: Type) -> usize {
        match ty {
            Type::Arc(arc) => HELPERS + arc.0,
            ty => self.count_of_data(ty) + 1,
        }
    }

    fn count_of_data(&self, ty: Type) -> usize {
        let mut counted = self.counted.iter();
        let place = counted.position(|id| Type::Data(*id) == ty).unwrap();
        HELPERS + self.program.arcs.len() + 2 * place
    }
}

//
// The start: each constant has a global for each of its leaves, computed before `main` runs and held until it is done
//

impl Emitter<'_> {
    /// Leaves the result of `main` on the stack. Blocks begin where the memory that the module comes with ends.
    fn start(&self, end: usize) -> Function {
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
        let begin = [
            Instr::I64Const(first as i64),
            Instr::GlobalSet(helpers::TOP),
        ];
        let run = compute.chain([self.call(self.program.main)]);
        Function {
            parameters: vec![],
            results: result(self.program, self.layouts, self.program.main),
            locals: vec![],
            body: begin.into_iter().chain(run).chain(release).collect(),
        }
    }

    /// The memory of a program without boxes is its texts.
    fn end_of_lists(&self) -> usize {
        let sizes = self.program.arcs.iter().map(|held| self.size(*held));
        let end = sizes
            .max()
            .map(|largest| self.lists + size_of_lists(largest));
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
        let is_last = vec![address.clone(), Instr::Call(Helper::Release as usize)];
        let free = vec![address.clone(), Instr::Call(Helper::Free as usize)];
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
        let tag = &gets[..self.layouts.tag(id)];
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
        let leaves = self.layouts.field(id, case, number);
        let shared = &self.layouts.locals(Type::Data(id))[leaves.clone()];
        let own = self
            .layouts
            .locals(self.program.types[id.0].cases[case][number]);
        converted(&gets[leaves], shared, &own)
    }

    /// The leaves of what lies at an address.
    fn read(&self, address: &Instr, held: Type) -> Vec<Instr> {
        let places = self.layouts.memory(held).places.into_iter();
        let read = places.flat_map(|(leaf, place)| [address.clone(), load(leaf, place)]);
        read.collect()
    }

    /// Puts what these instructions get, the leaves of a value, in a block of its own. Its address is kept in a local.
    fn boxed(&self, held: Type, gets: Vec<Instr>, address: usize) -> Vec<Instr> {
        let size = Instr::I64Const(self.size(held) as i64);
        let allocate = Instr::Call(Helper::Allocate as usize);
        let places = self.layouts.memory(held).places.into_iter().zip(gets);
        let write = places
            .flat_map(|((leaf, place), get)| [Instr::LocalGet(address), get, store(leaf, place)]);
        let allocated = [size, allocate, Instr::LocalSet(address)];
        let written = allocated.into_iter().chain(write);
        written.chain([Instr::LocalGet(address)]).collect()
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
            Statement::Let(local, value) => {
                let store = self.leaves[local.0].clone().rev().map(Instr::LocalSet);
                let value = self.compute(value, local).into_iter();
                value.chain(store).collect()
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

    /// The value that a local is to hold.
    fn compute(&self, value: &Value, local: &Local) -> Vec<Instr> {
        match value {
            Value::Number(bits) => vec![Instr::I32Const(*bits as i32)],
            Value::Text(bytes) => [bytes.start, bytes.len(), 0]
                .map(|number| Instr::I64Const(number as i64))
                .to_vec(),
            Value::Unit => vec![],
            Value::Copy(from) => self.get(from),
            Value::Operate(primitive, locals) => {
                let operands = self.get_all(locals);
                match primitive.code {
                    Code::Inline(instructions) => [&operands, instructions].concat(),
                    Code::Call(helper) => [operands, vec![Instr::Call(helper as usize)]].concat(),
                    Code::Box => {
                        let (held, address) = (self.types[locals[0].0], self.leaves[local.0].start);
                        self.emitter.boxed(held, operands, address)
                    }
                    Code::Unbox => self.emitter.read(&operands[0], self.types[local.0]),
                }
            }
            Value::Call(function, arguments) => {
                [self.get_all(arguments), vec![self.emitter.call(*function)]].concat()
            }
            Value::Constant(constant) => {
                let globals = self.emitter.constants[constant.0].clone();
                globals.map(Instr::GlobalGet).collect()
            }
            Value::Make(case, fields) => self.make(self.data(local), *case, fields),
            Value::Field(subject, case, number) => {
                let (id, gets) = (self.data(subject), self.get(subject));
                self.emitter.field(&gets, id, *case, *number)
            }
            Value::Tag(subject) => {
                let tag = self.emitter.layouts.tag(self.data(subject));
                self.get(subject)[..tag].to_vec()
            }
        }
    }

    /// The leaves that only longer cases have are 0.
    fn make(&self, id: DataId, case: usize, fields: &[Local]) -> Vec<Instr> {
        let layouts = self.emitter.layouts;
        let own = fields.iter().map(|field| self.types[field.0]);
        let own: Vec<ValType> = own.flat_map(|ty| layouts.locals(ty)).collect();
        let tag = vec![Instr::I32Const(case as i32); layouts.tag(id)];
        let shared = layouts.locals(Type::Data(id)).split_off(tag.len());
        let (used, unused) = shared.split_at(own.len());
        let fields = converted(&self.get_all(fields), &own, used);
        let unused = unused.iter().map(|leaf| zero(*leaf));
        [tag, fields, unused.collect()].concat()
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

/// What these instructions get, leaves of the first types, as leaves of the second.
fn converted(gets: &[Instr], from: &[ValType], to: &[ValType]) -> Vec<Instr> {
    let leaves = gets.iter().zip(from.iter().zip(to));
    let converted = leaves.flat_map(|(get, types)| {
        let convert = match types {
            (ValType::I32, ValType::I64) => Some(Instr::I64ExtendI32U),
            (ValType::I64, ValType::I32) => Some(Instr::I32WrapI64),
            (ValType::I64, ValType::F64) => Some(Instr::F64ConvertI64U),
            _ => None,
        };
        [Some(get.clone()), convert].into_iter().flatten()
    });
    converted.collect()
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
    let gets: Vec<Instr> = (0..parameters.len()).map(Instr::LocalGet).collect();
    let crossed = converted(&gets, &parameters, &at_the_host(&parameters));
    Function {
        body: [crossed, vec![Instr::CallImport(import)]].concat(),
        parameters,
        results,
        locals: vec![],
    }
}
