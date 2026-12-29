use std::mem;

use crate::core::{self, What};
use crate::ir::{
    Block, Body, ConstantId, Data, DataId, Function, FunctionId, Local, Program, Statement, Type,
    Value,
};
use crate::primitives::PRIMITIVES;

//
// Public API
//

/// The definitions of each kind keep their order.
pub fn specialize(program: &core::Program) -> Program {
    let definitions = || program.definitions.iter();
    let mut bytes = Vec::new();
    Program {
        types: definitions().filter_map(|it| data(program, it)).collect(),
        functions: definitions()
            .filter_map(|it| function(program, it, &mut bytes))
            .collect(),
        data: bytes,
        constants: constants(program)
            .map(|id| function_id(program, id))
            .collect(),
        main: function_id(program, program.main),
    }
}

//
// Types
//

fn data(program: &core::Program, definition: &core::Definition) -> Option<Data> {
    let What::Data { place, cases } = &definition.what else {
        return None;
    };
    Some(Data {
        name: definition.name.clone(),
        place: place.clone(),
        cases: cases.iter().map(|case| types(program, case)).collect(),
    })
}

fn types(program: &core::Program, case: &core::Case) -> Vec<Type> {
    let fields = case.fields.iter();
    fields
        .map(|field| run_time_type(program, &field.ty))
        .collect()
}

fn run_time_type(program: &core::Program, ty: &core::Term) -> Type {
    match ty {
        core::Term::Builtin(builtin) => builtin_type(*builtin),
        core::Term::Global(id) => data_type(program, *id),
        core::Term::Run(result) => run_time_type(program, result),
        _ => unreachable!("this is not a type"),
    }
}

fn data_type(program: &core::Program, id: core::Id) -> Type {
    Type::Data(DataId(number(program, id)))
}

fn builtin_type(builtin: core::Builtin) -> Type {
    match builtin {
        core::Builtin::I32 => Type::I32,
        core::Builtin::Bool => Type::Bool,
        core::Builtin::Text => Type::Text,
        core::Builtin::Unit | core::Builtin::Io => Type::Unit,
    }
}

/// How many definitions of the same kind come before this one: types, or functions and constants.
fn number(program: &core::Program, id: core::Id) -> usize {
    let is_type = |id: usize| matches!(program.definitions[id].what, What::Data { .. });
    let before = (0..id.0).filter(|other| is_type(*other) == is_type(id.0));
    before.count()
}

//
// Functions
//

fn function(
    program: &core::Program,
    definition: &core::Definition,
    data: &mut Vec<u8>,
) -> Option<Function> {
    let (ty, value) = match &definition.what {
        What::Value { ty, value, .. } => (ty, value),
        What::Extern {
            ty, module, name, ..
        } => return Some(host_function(program, ty, module, name)),
        What::Data { .. } => return None,
    };
    let (parameters, value) = match value {
        core::Term::Lambda(parameters, body) => (parameters.as_slice(), &**body),
        value => (&[][..], value),
    };
    let mut body = Lowering {
        program,
        data,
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
        body: Body::Block(body.block),
    })
}

fn host_function(program: &core::Program, ty: &core::Term, module: &str, name: &str) -> Function {
    let core::Term::Fn(parameters, result) = ty else {
        unreachable!("only a function is the host's")
    };
    let parameters = parameters.iter().map(|ty| run_time_type(program, ty));
    let parameters: Vec<Type> = parameters.collect();
    Function {
        parameters: parameters.len(),
        locals: parameters,
        result: run_time_type(program, result),
        body: Body::Host {
            module: module.to_string(),
            name: name.to_string(),
        },
    }
}

/// Groups come after those they use, so this is also the order to compute the constants in.
fn constants(program: &core::Program) -> impl Iterator<Item = core::Id> {
    let ids = program.groups.iter().flatten().copied();
    ids.filter(|id| match &program.definitions[id.0].what {
        What::Value { ty, .. } => !matches!(ty, core::Term::Fn(..)),
        What::Extern { .. } | What::Data { .. } => false,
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

struct Lowering<'p> {
    program: &'p core::Program,
    data: &'p mut Vec<u8>,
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

/// A step is there to be run, so each is lowered once, where it stands, also if nothing uses what it gives.
impl Lowering<'_> {
    fn put(&mut self, term: &core::Term, target: Target) {
        match (term, target) {
            (core::Term::Let { value, body, .. }, _)
            | (
                core::Term::Then {
                    step: value,
                    rest: body,
                    ..
                },
                _,
            ) => match gives_what_it_binds(body) {
                true => self.put(value, target),
                false => {
                    let value = self.term(value);
                    self.under([Some(value)], |inner| inner.put(body, target));
                }
            },
            (core::Term::Done { value, .. }, _) => self.put(value, target),
            (
                core::Term::Match {
                    subject,
                    of,
                    arms,
                    rest,
                    ..
                },
                _,
            ) => {
                let subject = self.term(subject);
                self.switch(subject, of, arms, rest.as_deref(), target);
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
            core::Term::Text(text) => {
                let start = self.data.len();
                self.data.extend(text.bytes());
                self.name(Type::Text, Value::Text(start..self.data.len()))
            }
            core::Term::Unit => self.name(Type::Unit, Value::Unit),
            core::Term::Operate(operator, operands) => {
                let operands = operands.iter().map(|operand| self.term(operand)).collect();
                let primitive = &PRIMITIVES[operator.0];
                let ty = builtin_type(primitive.result);
                self.name(ty, Value::Operate(primitive, operands))
            }
            core::Term::Let { value, body, .. }
            | core::Term::Then {
                step: value,
                rest: body,
                ..
            } => {
                let value = self.term(value);
                self.under([Some(value)], |inner| inner.term(body))
            }
            core::Term::Done { value, .. } => self.term(value),
            core::Term::Match { result, .. } => {
                let result = self.local(run_time_type(self.program, result));
                self.put(term, Target::Local(result));
                result
            }
            core::Term::Make(id, case, fields) => {
                let fields = fields.iter().map(|field| self.term(field)).collect();
                self.name(data_type(self.program, *id), Value::Make(*case, fields))
            }
            core::Term::Field(id, subject, number) => {
                let subject = self.term(subject);
                self.field(*id, subject, 0, *number)
            }
            core::Term::Builtin(_) | core::Term::Fn(..) | core::Term::Run(_) => {
                unreachable!("a type is not there at run time")
            }
            core::Term::SomeRun(_) => unreachable!("a witness is not run"),
            core::Term::Lambda(..) => unreachable!("a function is only defined and called"),
        }
    }

    /// The type of this constant, or of what this function gives.
    fn given_by(&self, id: core::Id) -> Type {
        match &self.program.definitions[id.0].what {
            What::Value { ty, .. } | What::Extern { ty, .. } => result_type(self.program, ty),
            What::Data { .. } => unreachable!("a type is not there at run time"),
        }
    }

    /// The arm that several cases take is lowered once. Where there is one arm, nothing asks for the case.
    fn switch(
        &mut self,
        subject: Local,
        of: &core::Term,
        arms: &[Option<core::Term>],
        rest: Option<&core::Term>,
        target: Target,
    ) {
        let last = arms.iter().flatten().count();
        let (mut taken, mut blocks) = (Vec::new(), Vec::new());
        for (case, arm) in arms.iter().enumerate() {
            let Some(arm) = arm else {
                taken.push(last);
                continue;
            };
            taken.push(blocks.len());
            blocks.push(self.block(|inner| {
                let fields = inner.variables(subject, of, case);
                inner.under(fields, |inner| inner.put(arm, target));
            }));
        }
        blocks.extend(rest.map(|rest| self.block(|inner| inner.put(rest, target))));
        if blocks.len() == 1 {
            return self.block.append(&mut blocks[0]);
        }
        let number = match of {
            core::Term::Global(_) => self.name(Type::I32, Value::Tag(subject)),
            _ => subject,
        };
        self.block.push(Statement::Switch(number, taken, blocks));
    }

    /// Where an arm finds what it binds: the fields of its case, or a fact.
    fn variables(&mut self, subject: Local, of: &core::Term, case: usize) -> Vec<Option<Local>> {
        let core::Term::Global(id) = of else {
            return vec![None];
        };
        let fields = 0..self.program.cases(*id)[case].fields.len();
        fields
            .map(|number| Some(self.field(*id, subject, case, number)))
            .collect()
    }

    fn field(&mut self, id: core::Id, subject: Local, case: usize, number: usize) -> Local {
        let field = &self.program.cases(id)[case].fields[number];
        let ty = run_time_type(self.program, &field.ty);
        self.name(ty, Value::Field(subject, case, number))
    }

    fn block(&mut self, lower: impl FnOnce(&mut Self)) -> Block {
        let outer = mem::take(&mut self.block);
        lower(self);
        mem::replace(&mut self.block, outer)
    }

    fn under<T>(
        &mut self,
        variables: impl IntoIterator<Item = Option<Local>>,
        lower: impl FnOnce(&mut Self) -> T,
    ) -> T {
        let outer = self.scope.len();
        self.scope.extend(variables);
        let lowered = lower(self);
        self.scope.truncate(outer);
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

/// Then what is bound has the target of the whole, and a call may be the last thing done.
fn gives_what_it_binds(body: &core::Term) -> bool {
    match body {
        core::Term::Local(index) => *index == 0,
        core::Term::Done { value, .. } => gives_what_it_binds(value),
        _ => false,
    }
}
