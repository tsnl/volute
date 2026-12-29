use std::mem;

use crate::core::{self, What};
use crate::ir::{
    Block, ConstantId, Function, FunctionId, Local, Program, Statement, Struct, StructId, Type,
    Value,
};
use crate::primitives::PRIMITIVES;

//
// Public API
//

/// The definitions of each kind keep their order.
pub fn specialize(program: &core::Program) -> Program {
    let definitions = || program.definitions.iter();
    Program {
        structs: definitions()
            .filter_map(|it| structure(program, it))
            .collect(),
        functions: definitions()
            .filter_map(|it| function(program, it))
            .collect(),
        constants: constants(program)
            .map(|id| function_id(program, id))
            .collect(),
        main: function_id(program, program.main),
    }
}

//
// Types
//

fn structure(program: &core::Program, definition: &core::Definition) -> Option<Struct> {
    let What::Struct { place, fields } = &definition.what else {
        return None;
    };
    let types = fields.iter().map(|field| run_time_type(program, &field.ty));
    Some(Struct {
        name: definition.name.clone(),
        place: place.clone(),
        fields: types.collect(),
    })
}

fn run_time_type(program: &core::Program, ty: &core::Term) -> Type {
    match ty {
        core::Term::Builtin(builtin) => builtin_type(*builtin),
        core::Term::Global(id) => struct_type(program, *id),
        _ => unreachable!("this is not a type"),
    }
}

fn struct_type(program: &core::Program, id: core::Id) -> Type {
    Type::Struct(StructId(number(program, id)))
}

fn builtin_type(builtin: core::Builtin) -> Type {
    match builtin {
        core::Builtin::I32 => Type::I32,
        core::Builtin::Bool => Type::Bool,
    }
}

/// How many definitions of the same kind come before this one: structs, or functions and constants.
fn number(program: &core::Program, id: core::Id) -> usize {
    let is_struct = |id: usize| matches!(program.definitions[id].what, What::Struct { .. });
    let before = (0..id.0).filter(|other| is_struct(*other) == is_struct(id.0));
    before.count()
}

//
// Functions
//

fn function(program: &core::Program, definition: &core::Definition) -> Option<Function> {
    let What::Value { ty, value } = &definition.what else {
        return None;
    };
    let (parameters, value) = match value {
        core::Term::Lambda(parameters, body) => (parameters.as_slice(), &**body),
        value => (&[][..], value),
    };
    let mut body = Body {
        program,
        scope: (0..parameters.len()).map(Local).map(Some).collect(),
        locals: parameters
            .iter()
            .map(|ty| run_time_type(program, ty))
            .collect(),
        block: Vec::new(),
    };
    body.put(value, Target::Return);
    Some(Function {
        parameters: parameters.len(),
        locals: body.locals,
        result: result_type(program, ty),
        body: body.block,
    })
}

/// Groups come after those they use, so this is also the order to compute the constants in.
fn constants(program: &core::Program) -> impl Iterator<Item = core::Id> {
    let ids = program.groups.iter().flat_map(|group| &group.members);
    ids.copied()
        .filter(|id| match &program.definitions[id.0].what {
            What::Value { ty, .. } => !matches!(ty, core::Term::Fn(..)),
            What::Struct { .. } => false,
        })
}

/// The type of a constant, or of what a function gives.
fn result_type(program: &core::Program, ty: &core::Term) -> Type {
    match ty {
        core::Term::Fn(_, result) => run_time_type(program, result),
        ty => run_time_type(program, ty),
    }
}

fn function_id(program: &core::Program, definition: core::Id) -> FunctionId {
    FunctionId(number(program, definition))
}

fn constant_id(program: &core::Program, constant: core::Id) -> ConstantId {
    ConstantId(constants(program).position(|id| id == constant).unwrap())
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
                let function = function_id(self.program, *id);
                self.block.push(Statement::Tail(function, arguments));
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
                let constant = constant_id(self.program, *id);
                self.name(self.given_by(*id), Value::Constant(constant))
            }
            core::Term::Call(id, arguments) => {
                let arguments = arguments.iter().map(|it| self.term(it)).collect();
                let function = function_id(self.program, *id);
                self.name(self.given_by(*id), Value::Call(function, arguments))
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
                let result = self.local(run_time_type(self.program, result));
                self.put(term, Target::Local(result));
                result
            }
            core::Term::Make(id, fields) => {
                let fields = fields.iter().map(|field| self.term(field)).collect();
                self.name(struct_type(self.program, *id), Value::Make(fields))
            }
            core::Term::Field(id, subject, number) => {
                let What::Struct { fields, .. } = &self.program.definitions[id.0].what else {
                    unreachable!("only a struct has fields")
                };
                let ty = run_time_type(self.program, &fields[*number].ty);
                let subject = self.term(subject);
                self.name(ty, Value::Field(subject, *number))
            }
            core::Term::Builtin(_) | core::Term::Fn(..) => {
                unreachable!("a type is not there at run time")
            }
            core::Term::Lambda(..) => unreachable!("a function is only defined and called"),
        }
    }

    /// The type of this constant, or of what this function gives.
    fn given_by(&self, id: core::Id) -> Type {
        match &self.program.definitions[id.0].what {
            What::Value { ty, .. } => result_type(self.program, ty),
            What::Struct { .. } => unreachable!("a type is not there at run time"),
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
