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
// Constants: each is computed once, into the global of its function's number, after those it uses
//

fn results(program: &ir::Program) -> Vec<ValType> {
    let functions = program.functions.iter();
    functions.map(|it| machine_type(it.result)).collect()
}

/// Leaves the result of `main` on the stack.
fn start(program: &ir::Program) -> Function {
    let main = program.main.0;
    let constants = (0..program.functions.len()).filter(|index| *index != main);
    let compute = |index| [call(FunctionId(index)), Instr::GlobalSet(index)];
    Function {
        parameters: vec![],
        results: vec![machine_type(program.functions[main].result)],
        locals: vec![],
        body: constants
            .flat_map(compute)
            .chain([call(program.main)])
            .collect(),
    }
}

fn call(function: FunctionId) -> Instr {
    Instr::Call(HELPERS.len() + function.0)
}

//
// Functions
//

fn function(function: &ir::Function) -> Function {
    Function {
        parameters: vec![],
        results: vec![machine_type(function.result)],
        locals: function.locals.iter().copied().map(machine_type).collect(),
        body: block(&function.body),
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
        Statement::Return(local) => vec![get(local)],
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
        Value::Constant(function) => vec![Instr::GlobalGet(function.0)],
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
