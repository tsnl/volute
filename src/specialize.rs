use std::mem;

use crate::core;
use crate::ir::{Block, Function, FunctionId, Local, Program, Statement, Type, Value};
use crate::primitives::PRIMITIVES;

//
// Public API
//

/// A constant is a function of no parameters, called once.
pub fn specialize(program: &core::Program) -> Program {
    let definitions = program.definitions.iter();
    Program {
        functions: definitions.map(|it| function(program, it)).collect(),
        main: function_id(program.main),
    }
}

//
// Functions
//

fn function(program: &core::Program, definition: &core::Definition) -> Function {
    let mut body = Body {
        program,
        scope: Vec::new(),
        locals: Vec::new(),
        block: Vec::new(),
    };
    let result = body.term(&definition.value);
    body.block.push(Statement::Return(result));
    Function {
        locals: body.locals,
        result: run_time_type(&definition.ty),
        body: body.block,
    }
}

fn function_id(definition: core::Id) -> FunctionId {
    FunctionId(definition.0)
}

fn run_time_type(ty: &core::Term) -> Type {
    match ty {
        core::Term::Builtin(builtin) => builtin_type(*builtin),
        _ => unreachable!("this is not a type"),
    }
}

fn builtin_type(builtin: core::Builtin) -> Type {
    match builtin {
        core::Builtin::I32 => Type::I32,
        core::Builtin::Bool => Type::Bool,
    }
}

struct Body<'p> {
    program: &'p core::Program,
    /// Where each variable in scope is, innermost last. A fact is nowhere.
    scope: Vec<Option<Local>>,
    locals: Vec<Type>,
    block: Block,
}

impl Body<'_> {
    fn term(&mut self, term: &core::Term) -> Local {
        match term {
            core::Term::Local(index) => self.scope[self.scope.len() - 1 - index].unwrap(),
            core::Term::Global(id) => {
                let ty = run_time_type(&self.program.definitions[id.0].ty);
                self.name(ty, Value::Constant(function_id(*id)))
            }
            core::Term::Number(number, ty) => {
                self.name(builtin_type(*ty), Value::Number(*number as u64))
            }
            core::Term::Bool(value) => self.name(Type::Bool, Value::Number(*value as u64)),
            core::Term::Operate(operator, operands) => {
                let operands = operands.iter().map(|operand| self.term(operand)).collect();
                let primitive = &PRIMITIVES[operator.0];
                let ty = builtin_type(primitive.result);
                self.name(ty, Value::Operate(primitive, operands))
            }
            core::Term::Let { value, body, .. } => {
                let value = self.term(value);
                self.under(Some(value), body)
            }
            core::Term::Match {
                subject,
                arms,
                result,
            } => {
                let subject = self.term(subject);
                let result = self.local(run_time_type(result));
                let arms = arms.iter().map(|arm| self.arm(arm, result)).collect();
                self.block.push(Statement::Switch(subject, arms));
                result
            }
            core::Term::Builtin(_) => unreachable!("a type is not there at run time"),
        }
    }

    /// A block that leaves the value of a term under a fact in `result`.
    fn arm(&mut self, term: &core::Term, result: Local) -> Block {
        let outer = mem::take(&mut self.block);
        let value = self.under(None, term);
        self.block.push(Statement::Let(result, Value::Copy(value)));
        mem::replace(&mut self.block, outer)
    }

    fn under(&mut self, variable: Option<Local>, body: &core::Term) -> Local {
        self.scope.push(variable);
        let value = self.term(body);
        self.scope.pop();
        value
    }

    fn name(&mut self, ty: Type, value: Value) -> Local {
        let local = self.local(ty);
        self.block.push(Statement::Let(local, value));
        local
    }

    fn local(&mut self, ty: Type) -> Local {
        self.locals.push(ty);
        Local(self.locals.len() - 1)
    }
}
