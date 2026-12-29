use std::ops::Range;

use crate::ir::{self, FunctionId, Local, Statement, Type, Value};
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
                self.compute(value).into_iter().chain(store).collect()
            }
            Statement::Switch(local, arms) => [
                self.get(local),
                vec![Instr::If],
                self.block(&arms[1]),
                vec![Instr::Else],
                self.block(&arms[0]),
                vec![Instr::End],
            ]
            .concat(),
            Statement::Return(local) => [self.get(local), vec![Instr::Return]].concat(),
            Statement::Tail(function, arguments) => {
                let call = Instr::ReturnCall(function_index(*function));
                [self.get_all(arguments), vec![call]].concat()
            }
        }
    }

    fn compute(&self, value: &Value) -> Vec<Instr> {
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
            Value::Make(fields) => self.get_all(fields),
            Value::Field(subject, number) => {
                let Type::Struct(id) = self.types[subject.0] else {
                    unreachable!("only a struct has fields")
                };
                self.get(subject)[self.layouts.field(id, *number)].to_vec()
            }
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
