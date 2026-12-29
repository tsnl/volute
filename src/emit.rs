use std::ops::Range;

use crate::ir::{self, Block, DataId, FunctionId, Local, Statement, Type, Value};
use crate::layout::{Layouts, ranges};
use crate::primitives::{Code, Helper};
use crate::wasm::{Export, Function, Import, Instr, Module, ValType, zero};

//
// Public API
//

/// The helpers come first, so that the number of each is known, and then the program's functions.
pub fn emit(program: &ir::Program, layouts: &Layouts) -> Module {
    let constants = program.constants.iter();
    let constants: Vec<Vec<ValType>> = constants.map(|id| result(program, layouts, *id)).collect();
    let globals = ranges(constants.iter().map(Vec::len));
    let mut imports = Vec::new();
    let mut functions: Vec<Function> = HELPERS.map(helper).into();
    for function in &program.functions {
        functions.push(match &function.body {
            ir::Body::Block(block) => defined(function, block, layouts, &globals),
            ir::Body::Host { module, name } => {
                let [parameters, results] = signature(function, layouts);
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
    functions.push(start(program, layouts, &globals));
    Module {
        imports,
        exports: vec![
            Export::Function("main", functions.len() - 1),
            Export::Memory("memory"),
        ],
        functions,
        globals: constants.concat(),
        data: program.data.clone(),
    }
}

/// The leaves of the parameters and of the result.
fn signature(function: &ir::Function, layouts: &Layouts) -> [Vec<ValType>; 2] {
    let parameters = function.locals[..function.parameters].iter();
    let parameters = parameters.flat_map(|ty| layouts.leaves(*ty)).collect();
    [parameters, layouts.leaves(function.result)]
}

//
// Constants: each has a global for each of its leaves, computed at the start
//

/// Leaves the result of `main` on the stack.
fn start(program: &ir::Program, layouts: &Layouts, globals: &[Range<usize>]) -> Function {
    let constants = program.constants.iter().zip(globals);
    let compute = |(id, globals): (&FunctionId, &Range<usize>)| {
        let store = globals.clone().rev().map(Instr::GlobalSet);
        [call(*id)].into_iter().chain(store)
    };
    Function {
        parameters: vec![],
        results: result(program, layouts, program.main),
        locals: vec![],
        body: constants
            .flat_map(compute)
            .chain([call(program.main)])
            .collect(),
    }
}

fn result(program: &ir::Program, layouts: &Layouts, function: FunctionId) -> Vec<ValType> {
    layouts.leaves(program.functions[function.0].result)
}

fn call(function: FunctionId) -> Instr {
    Instr::Call(function_index(function))
}

fn function_index(function: FunctionId) -> usize {
    HELPERS.len() + function.0
}

//
// Functions
//

/// Parameters are the first locals here too. Every path through the body returns, which WebAssembly's validator does
/// not see where the paths are the arms of an `if`: the last instruction tells it.
fn defined(
    function: &ir::Function,
    block: &Block,
    layouts: &Layouts,
    globals: &[Range<usize>],
) -> Function {
    let locals = function.locals.iter();
    let locals: Vec<Vec<ValType>> = locals.map(|ty| layouts.leaves(*ty)).collect();
    let body = Body {
        layouts,
        globals,
        types: &function.locals,
        leaves: ranges(locals.iter().map(Vec::len)),
    };
    let [parameters, results] = signature(function, layouts);
    Function {
        parameters,
        results,
        locals: locals[function.parameters..].concat(),
        body: [body.block(block), vec![Instr::Unreachable]].concat(),
    }
}

/// A value on the stack is its leaves, the first deepest. So one is stored last leaf first.
struct Body<'p> {
    layouts: &'p Layouts,
    /// Which globals are the leaves of each constant.
    globals: &'p [Range<usize>],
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
                self.compute(value, self.types[local.0])
                    .into_iter()
                    .chain(store)
                    .collect()
            }
            Statement::Switch(local, taken, blocks) => match taken[..] {
                [zero, one] => [
                    self.get(local),
                    vec![Instr::If],
                    self.block(&blocks[one]),
                    vec![Instr::Else],
                    self.block(&blocks[zero]),
                    vec![Instr::End],
                ]
                .concat(),
                _ => self.table(local, taken, blocks),
            },
            Statement::Return(local) => [self.get(local), vec![Instr::Return]].concat(),
            Statement::Tail(function, arguments) => {
                let call = Instr::ReturnCall(function_index(*function));
                [self.get_all(arguments), vec![call]].concat()
            }
        }
    }

    /// A branch to a `Block` goes on after its `End`. There is a `Block` for each block to run, which stands after the
    /// `End`, the first one's innermost, and one around them all, which each then leaves.
    fn table(&self, local: &Local, taken: &[usize], blocks: &[Block]) -> Vec<Instr> {
        let run = |(number, block): (usize, &Block)| {
            let leave = Instr::Br(blocks.len() - 1 - number);
            [vec![Instr::End], self.block(block), vec![leave]].concat()
        };
        [
            vec![Instr::Block; blocks.len() + 1],
            self.get(local),
            vec![Instr::BrTable(taken.to_vec())],
            blocks.iter().enumerate().flat_map(run).collect(),
            vec![Instr::End],
        ]
        .concat()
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
                let operation = match primitive.code {
                    Code::Inline(instructions) => instructions.to_vec(),
                    Code::Call(helper) => vec![Instr::Call(helper as usize)],
                };
                [self.get_all(operands), operation].concat()
            }
            Value::Call(function, arguments) => {
                [self.get_all(arguments), vec![call(*function)]].concat()
            }
            Value::Constant(constant) => {
                let globals = self.globals[constant.0].clone();
                globals.map(Instr::GlobalGet).collect()
            }
            Value::Make(case, fields) => self.make(ty, *case, fields),
            Value::Field(subject, case, number) => self.field(subject, *case, *number),
            Value::Tag(subject) => {
                let tag = self.layouts.tag(self.data(subject));
                self.get(subject)[..tag.len()].to_vec()
            }
        }
    }

    /// The leaves that only longer cases have are 0.
    fn make(&self, ty: Type, case: usize, fields: &[Local]) -> Vec<Instr> {
        let Type::Data(id) = ty else {
            unreachable!("only a struct and an enum are made")
        };
        let tag = self.layouts.tag(id).len();
        let (own, fields) = (self.layouts.own(id, case), self.get_all(fields));
        let shared = self.layouts.leaves(ty).into_iter().skip(tag);
        let payload = shared.enumerate().flat_map(|(index, leaf)| {
            let given = own.get(index).zip(fields.get(index));
            given.map_or(vec![zero(leaf)], |(own, get)| {
                [vec![get.clone()], convert(*own, leaf)].concat()
            })
        });
        vec![Instr::I32Const(case as i32); tag]
            .into_iter()
            .chain(payload)
            .collect()
    }

    fn field(&self, subject: &Local, case: usize, number: usize) -> Vec<Instr> {
        let id = self.data(subject);
        let tag = self.layouts.tag(id).len();
        let (own, shared) = (
            self.layouts.own(id, case),
            self.layouts.leaves(Type::Data(id)),
        );
        let (leaves, gets) = (self.layouts.field(id, case, number), self.get(subject));
        let read = leaves.flat_map(|index| {
            let get = gets[tag + index].clone();
            [vec![get], convert(shared[tag + index], own[index])].concat()
        });
        read.collect()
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
