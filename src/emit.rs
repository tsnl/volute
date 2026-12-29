use crate::ir::{self, Statement, Type, Value};
use crate::wasm::{Export, Function, Instr, Module, ValType};

//
// Public API
//

pub fn emit(program: &ir::Program) -> Module {
    Module {
        functions: program.functions.iter().map(function).collect(),
        exports: vec![Export {
            name: "main",
            function: program.main.0,
        }],
    }
}

//
// Functions
//

fn function(function: &ir::Function) -> Function {
    Function {
        results: vec![machine_type(function.result)],
        locals: function.locals.iter().copied().map(machine_type).collect(),
        body: function.body.iter().flat_map(statement).collect(),
    }
}

fn machine_type(ty: Type) -> ValType {
    match ty {
        Type::I32 => ValType::I32,
    }
}

fn statement(statement: &Statement) -> Vec<Instr> {
    match statement {
        Statement::Let(local, value) => vec![compute(value), Instr::LocalSet(local.0)],
        Statement::Return(local) => vec![Instr::LocalGet(local.0)],
    }
}

fn compute(value: &Value) -> Instr {
    match value {
        Value::Number(bits) => Instr::I32Const(*bits as i32),
    }
}
