use crate::ir::{self, FunctionId, Local, Statement, Type, Value};
use crate::primitives::{Code, Helper};
use crate::wasm::{Export, Function, Instr, Module, ValType};

//
// Public API
//

/// The helpers come first, so that the number of each is known, and then the program's functions.
pub fn emit(program: &ir::Program) -> Module {
    let helpers = HELPERS.map(helper).into_iter();
    let functions = program.functions.iter().map(function);
    Module {
        functions: helpers.chain(functions).chain([start(program)]).collect(),
        globals: results(program),
        exports: vec![Export {
            name: "main",
            function: HELPERS.len() + program.functions.len(),
        }],
    }
}

//
// Constants: each has a global of its number, computed at the start
//

fn results(program: &ir::Program) -> Vec<ValType> {
    let constants = program.constants.iter();
    constants.map(|id| result(program, *id)).collect()
}

/// Leaves the result of `main` on the stack.
fn start(program: &ir::Program) -> Function {
    let constants = program.constants.iter().enumerate();
    let compute = |(global, id): (usize, &FunctionId)| [call(*id), Instr::GlobalSet(global)];
    Function {
        parameters: vec![],
        results: vec![result(program, program.main)],
        locals: vec![],
        body: constants
            .flat_map(compute)
            .chain([call(program.main)])
            .collect(),
    }
}

fn result(program: &ir::Program, function: FunctionId) -> ValType {
    machine_type(program.functions[function.0].result)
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
fn function(function: &ir::Function) -> Function {
    let locals: Vec<ValType> = function.locals.iter().copied().map(machine_type).collect();
    let (parameters, locals) = locals.split_at(function.parameters);
    Function {
        parameters: parameters.to_vec(),
        results: vec![machine_type(function.result)],
        locals: locals.to_vec(),
        body: [block(&function.body), vec![Instr::Unreachable]].concat(),
    }
}

fn machine_type(ty: Type) -> ValType {
    match ty {
        Type::I32 | Type::Bool => ValType::I32,
    }
}

fn block(statements: &[Statement]) -> Vec<Instr> {
    statements.iter().flat_map(statement).collect()
}

fn statement(statement: &Statement) -> Vec<Instr> {
    match statement {
        Statement::Let(local, value) => [compute(value), vec![Instr::LocalSet(local.0)]].concat(),
        Statement::Switch(local, arms) => [
            vec![get(local), Instr::If],
            block(&arms[1]),
            vec![Instr::Else],
            block(&arms[0]),
            vec![Instr::End],
        ]
        .concat(),
        Statement::Return(local) => vec![get(local), Instr::Return],
        Statement::Tail(function, arguments) => {
            let call = Instr::ReturnCall(function_index(*function));
            arguments.iter().map(get).chain([call]).collect()
        }
    }
}

fn compute(value: &Value) -> Vec<Instr> {
    match value {
        Value::Number(bits) => vec![Instr::I32Const(*bits as i32)],
        Value::Copy(local) => vec![get(local)],
        Value::Operate(primitive, operands) => {
            let operands = operands.iter().map(get).collect();
            let operation = match primitive.code {
                Code::Inline(instructions) => instructions.to_vec(),
                Code::Call(helper) => vec![Instr::Call(helper as usize)],
            };
            [operands, operation].concat()
        }
        Value::Call(function, arguments) => {
            arguments.iter().map(get).chain([call(*function)]).collect()
        }
        Value::Constant(constant) => vec![Instr::GlobalGet(constant.0)],
    }
}

fn get(local: &Local) -> Instr {
    Instr::LocalGet(local.0)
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
