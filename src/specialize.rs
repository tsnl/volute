use std::mem;

use crate::core;
use crate::ir::{Block, ConstantId, Function, FunctionId, Local, Program, Statement, Type, Value};
use crate::primitives::PRIMITIVES;

//
// Public API
//

/// Each definition becomes the function of its number. Definitions come after those they use, so the constants among
/// them are already in the order to compute them.
pub fn specialize(program: &core::Program) -> Program {
    let definitions = program.definitions.iter();
    let ids = (0..program.definitions.len()).map(core::Id);
    Program {
        functions: definitions.map(|it| function(program, it)).collect(),
        constants: ids
            .filter(|id| is_constant(&program.definitions[id.0]))
            .map(function_id)
            .collect(),
        main: function_id(program.main),
    }
}

//
// Functions
//

fn function(program: &core::Program, definition: &core::Definition) -> Function {
    let (parameters, value) = match &definition.value {
        core::Term::Lambda(parameters, body) => (parameters.as_slice(), &**body),
        value => (&[][..], value),
    };
    let mut body = Body {
        program,
        scope: (0..parameters.len()).map(Local).map(Some).collect(),
        locals: parameters.iter().map(run_time_type).collect(),
        block: Vec::new(),
    };
    let result = body.term(value);
    body.block.push(Statement::Return(result));
    Function {
        parameters: parameters.len(),
        locals: body.locals,
        result: result_type(definition),
        body: body.block,
    }
}

fn is_constant(definition: &core::Definition) -> bool {
    !matches!(definition.ty, core::Term::Fn(..))
}

/// The type of a constant, or of what a function gives.
fn result_type(definition: &core::Definition) -> Type {
    match &definition.ty {
        core::Term::Fn(_, result) => run_time_type(result),
        ty => run_time_type(ty),
    }
}

fn function_id(definition: core::Id) -> FunctionId {
    FunctionId(definition.0)
}

fn constant_id(program: &core::Program, constant: core::Id) -> ConstantId {
    let before = program.definitions[..constant.0].iter();
    ConstantId(before.filter(|it| is_constant(it)).count())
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
                let ty = result_type(&self.program.definitions[id.0]);
                self.name(ty, Value::Constant(constant_id(self.program, *id)))
            }
            core::Term::Call(id, arguments) => {
                let arguments = arguments.iter().map(|it| self.term(it)).collect();
                let ty = result_type(&self.program.definitions[id.0]);
                self.name(ty, Value::Call(function_id(*id), arguments))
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
            core::Term::Builtin(_) | core::Term::Fn(..) => {
                unreachable!("a type is not there at run time")
            }
            core::Term::Lambda(..) => unreachable!("a function is only defined and called"),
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
