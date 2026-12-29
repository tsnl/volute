use std::mem;

use crate::core;
use crate::ir::{Block, ConstantId, Function, FunctionId, Local, Program, Statement, Type, Value};
use crate::primitives::PRIMITIVES;

//
// Public API
//

/// Each definition becomes the function of its number.
pub fn specialize(program: &core::Program) -> Program {
    let definitions = program.definitions.iter();
    Program {
        functions: definitions.map(|it| function(program, it)).collect(),
        constants: constants(program).map(function_id).collect(),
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
    body.put(value, Target::Return);
    Function {
        parameters: parameters.len(),
        locals: body.locals,
        result: result_type(definition),
        body: body.block,
    }
}

/// Groups come after those they use, so this is also the order to compute the constants in.
fn constants(program: &core::Program) -> impl Iterator<Item = core::Id> {
    let ids = program.groups.iter().flat_map(|group| &group.members);
    ids.copied()
        .filter(|id| !matches!(program.definitions[id.0].ty, core::Term::Fn(..)))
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
    ConstantId(constants(program).position(|id| id == constant).unwrap())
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

/// What becomes of a term's value.
#[derive(Clone, Copy)]
enum Target {
    Return,
    Local(Local),
}

impl Body<'_> {
    fn put(&mut self, term: &core::Term, target: Target) {
        match (term, target) {
            (core::Term::Let { value, body, .. }, _) if matches!(**body, core::Term::Local(0)) => {
                self.put(value, target);
            }
            (core::Term::Let { value, body, .. }, _) => {
                let value = self.term(value);
                self.under(Some(value), |inner| inner.put(body, target));
            }
            (core::Term::Match { subject, arms, .. }, _) => {
                let subject = self.term(subject);
                let arms = arms.iter().map(|arm| self.arm(arm, target)).collect();
                self.block.push(Statement::Switch(subject, arms));
            }
            (core::Term::Call(id, arguments), Target::Return) => {
                let arguments = arguments.iter().map(|it| self.term(it)).collect();
                self.block
                    .push(Statement::Tail(function_id(*id), arguments));
            }
            (_, Target::Return) => {
                let value = self.term(term);
                self.block.push(Statement::Return(value));
            }
            (_, Target::Local(local)) => {
                let value = self.term(term);
                self.block.push(Statement::Let(local, Value::Copy(value)));
            }
        }
    }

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
                self.under(Some(value), |inner| inner.term(body))
            }
            core::Term::Match { result, .. } => {
                let result = self.local(run_time_type(result));
                self.put(term, Target::Local(result));
                result
            }
            core::Term::Builtin(_) | core::Term::Fn(..) => {
                unreachable!("a type is not there at run time")
            }
            core::Term::Lambda(..) => unreachable!("a function is only defined and called"),
        }
    }

    /// The block for a term under a fact.
    fn arm(&mut self, term: &core::Term, target: Target) -> Block {
        let outer = mem::take(&mut self.block);
        self.under(None, |inner| inner.put(term, target));
        mem::replace(&mut self.block, outer)
    }

    fn under<T>(&mut self, variable: Option<Local>, lower: impl FnOnce(&mut Self) -> T) -> T {
        self.scope.push(variable);
        let lowered = lower(self);
        self.scope.pop();
        lowered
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
