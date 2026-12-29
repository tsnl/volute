use std::ops::Range;

use crate::ir::{self, Block, DataId, FunctionId, Local, Statement, Type, Value};
use crate::layout::{Layouts, ranges};
use crate::primitives::{Code, Helper};
use crate::wasm::{Export, Function, Instr, Module, ValType};

//
// Public API
//

/// The helpers come first, so that the number of each is known, and then the program's functions.
pub fn emit(program: &ir::Program, layouts: &Layouts) -> Module {
    let constants = program.constants.iter();
    let constants: Vec<Vec<ValType>> = constants.map(|id| result(program, layouts, *id)).collect();
    let globals = ranges(constants.iter().map(Vec::len));
    let helpers = HELPERS.map(helper).into_iter();
    let functions = program.functions.iter();
    let functions = functions.map(|it| function(it, layouts, &globals));
    let start = start(program, layouts, &globals);
    Module {
        functions: helpers.chain(functions).chain([start]).collect(),
        globals: constants.concat(),
        exports: vec![Export {
            name: "main",
            function: HELPERS.len() + program.functions.len(),
        }],
    }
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
fn function(function: &ir::Function, layouts: &Layouts, globals: &[Range<usize>]) -> Function {
    let locals = function.locals.iter();
    let locals: Vec<Vec<ValType>> = locals.map(|ty| layouts.leaves(*ty)).collect();
    let body = Body {
        layouts,
        globals,
        types: &function.locals,
        leaves: ranges(locals.iter().map(Vec::len)),
    };
    let (parameters, locals) = locals.split_at(function.parameters);
    Function {
        parameters: parameters.concat(),
        results: layouts.leaves(function.result),
        locals: locals.concat(),
        body: [body.block(&function.body), vec![Instr::Unreachable]].concat(),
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
            Value::Field(subject, case, number) => {
                let leaves = self.layouts.field(self.data(subject), *case, *number);
                self.get(subject)[leaves].to_vec()
            }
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
        let tag = self.layouts.tag(id).into_iter();
        let tag = tag.map(|_| Instr::I32Const(case as i32)).collect();
        let made = [tag, self.get_all(fields)].concat();
        let unused = self.layouts.leaves(ty).len() - made.len();
        [made, vec![Instr::I32Const(0); unused]].concat()
    }

    fn data(&self, local: &Local) -> DataId {
        match self.types[local.0] {
            Type::Data(id) => id,
            Type::I32 | Type::Bool => unreachable!("only a struct and an enum have cases"),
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
