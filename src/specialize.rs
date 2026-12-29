use std::mem;

use crate::core::{self, Definitions, What};
use crate::eval;
use crate::ir::{
    Block, Body, ConstantId, Data, DataId, Function, FunctionId, Local, Program, Statement, Type,
    Value,
};
use crate::primitives::PRIMITIVES;
use crate::value;

//
// Public API
//

/// The definitions of each kind keep their order.
pub fn specialize(program: &core::Program) -> Program {
    let mut types = Types {
        program,
        entered: Vec::new(),
    };
    let mut bytes = Vec::new();
    let definitions = program.definitions.iter();
    let functions = definitions.filter_map(|it| function(&it.what, &mut types, &mut bytes));
    Program {
        functions: functions.collect(),
        types: types.entered.into_iter().map(|(_, data)| data).collect(),
        data: bytes,
        constants: constants(program)
            .map(|id| function_id(program, id))
            .collect(),
        main: function_id(program, program.main),
    }
}

//
// Types: each is entered once for each choice of its arguments, when something first has it
//

struct Types<'p> {
    program: &'p core::Program,
    entered: Vec<(value::Value, Data)>,
}

impl Types<'_> {
    /// The type of a value, or of what a run gives. It is closed.
    fn run_time(&mut self, ty: &core::Term) -> Type {
        match ty {
            core::Term::Run(result) => self.run_time(result),
            ty => self.enter(eval::evaluate(self.program, ty, &[])),
        }
    }

    fn enter(&mut self, ty: value::Value) -> Type {
        if let value::Value::Builtin(builtin) = ty {
            return builtin_type(builtin);
        }
        if let Some(number) = self.entered.iter().position(|(other, _)| *other == ty) {
            return Type::Data(DataId(number));
        }
        let mut cases = Vec::new();
        for case in 0..self.program.cases(ty.data().0).len() {
            let fields = eval::fields(self.program, &ty, case).into_iter();
            cases.push(fields.map(|field| self.enter(field)).collect());
        }
        self.entered.push((ty, Data { cases }));
        Type::Data(DataId(self.entered.len() - 1))
    }
}

fn builtin_type(builtin: core::Builtin) -> Type {
    match builtin {
        core::Builtin::I32 => Type::I32,
        core::Builtin::Bool => Type::Bool,
        core::Builtin::Text => Type::Text,
        core::Builtin::Unit | core::Builtin::Io => Type::Unit,
    }
}

/// Whether nothing is left of the definition at run time: a struct, an enum, or a function that gives a type.
fn is_type(what: &What) -> bool {
    match what {
        What::Data { .. } => true,
        What::Value { ty, .. } => match ty {
            core::Term::Fn(_, result) => **result == core::Term::Type,
            ty => *ty == core::Term::Type,
        },
        What::Extern { .. } => false,
    }
}

//
// Functions
//

fn function(what: &What, types: &mut Types, data: &mut Vec<u8>) -> Option<Function> {
    let (ty, value) = match what {
        what if is_type(what) => return None,
        What::Value { ty, value, .. } => (ty, value),
        What::Extern {
            ty, module, name, ..
        } => return Some(host_function(types, ty, module, name)),
        What::Data { .. } => unreachable!("this is a type"),
    };
    let (parameters, value) = match value {
        core::Term::Lambda(parameters, body) => (parameters.as_slice(), &**body),
        value => (&[][..], value),
    };
    let result = result_type(types, ty);
    let mut body = Lowering {
        scope: (0..parameters.len()).map(Local).map(Some).collect(),
        locals: parameters.iter().map(|ty| types.run_time(ty)).collect(),
        block: Vec::new(),
        types,
        data,
    };
    body.put(value, Target::Return);
    Some(Function {
        parameters: parameters.len(),
        locals: body.locals,
        result,
        body: Body::Block(body.block),
    })
}

fn host_function(types: &mut Types, ty: &core::Term, module: &str, name: &str) -> Function {
    let core::Term::Fn(parameters, result) = ty else {
        unreachable!("only a function is the host's")
    };
    let parameters = parameters.iter().map(|ty| types.run_time(ty));
    let parameters: Vec<Type> = parameters.collect();
    Function {
        parameters: parameters.len(),
        locals: parameters,
        result: types.run_time(result),
        body: Body::Host {
            module: module.to_string(),
            name: name.to_string(),
        },
    }
}

/// Groups come after those they use, so this is also the order to compute the constants in.
fn constants(program: &core::Program) -> impl Iterator<Item = core::Id> {
    let ids = program.groups.iter().flatten().copied();
    ids.filter(|id| match program.what(*id) {
        what if is_type(what) => false,
        What::Value { ty, .. } => !matches!(ty, core::Term::Fn(..)),
        What::Extern { .. } | What::Data { .. } => false,
    })
}

/// The type of a constant, or of what a function gives.
fn result_type(types: &mut Types, ty: &core::Term) -> Type {
    match ty {
        core::Term::Fn(_, result) => types.run_time(result),
        ty => types.run_time(ty),
    }
}

fn function_id(program: &core::Program, id: core::Id) -> FunctionId {
    let before = program.definitions[..id.0].iter();
    FunctionId(before.filter(|it| !is_type(&it.what)).count())
}

fn constant_id(program: &core::Program, constant: core::Id) -> ConstantId {
    ConstantId(constants(program).position(|id| id == constant).unwrap())
}

struct Lowering<'f, 'p> {
    types: &'f mut Types<'p>,
    data: &'f mut Vec<u8>,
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
impl Lowering<'_, '_> {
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
                    arms,
                    rest,
                    ..
                },
                _,
            ) => {
                let subject = self.term(subject);
                self.switch(subject, arms, rest.as_deref(), target);
            }
            (core::Term::Call(id, arguments), Target::Return) => {
                let arguments = arguments.iter().map(|it| self.term(it)).collect();
                let function = function_id(self.types.program, *id);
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
                let constant = constant_id(self.types.program, *id);
                let ty = self.given_by(*id);
                self.name(ty, Value::Constant(constant))
            }
            core::Term::Call(id, arguments) => {
                let arguments = arguments.iter().map(|it| self.term(it)).collect();
                let function = function_id(self.types.program, *id);
                let ty = self.given_by(*id);
                self.name(ty, Value::Call(function, arguments))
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
                let result = self.types.run_time(result);
                let result = self.local(result);
                self.put(term, Target::Local(result));
                result
            }
            core::Term::Make(of, case, fields) => {
                let fields = fields.iter().map(|field| self.term(field)).collect();
                let ty = self.types.run_time(of);
                self.name(ty, Value::Make(*case, fields))
            }
            core::Term::Field(_, subject, number) => {
                let subject = self.term(subject);
                self.field(subject, 0, *number)
            }
            core::Term::Type | core::Term::Builtin(_) | core::Term::Fn(..) | core::Term::Run(_) => {
                unreachable!("a type is not there at run time")
            }
            core::Term::SomeRun(_) => unreachable!("a witness is not run"),
            core::Term::Lambda(..) => unreachable!("a function is only defined and called"),
        }
    }

    /// The type of this constant, or of what this function gives.
    fn given_by(&mut self, id: core::Id) -> Type {
        match self.types.program.what(id) {
            What::Value { ty, .. } | What::Extern { ty, .. } => result_type(self.types, ty),
            What::Data { .. } => unreachable!("a type is not there at run time"),
        }
    }

    /// The arm that several cases take is lowered once. Where there is one arm, nothing asks for the case.
    fn switch(
        &mut self,
        subject: Local,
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
                let fields = inner.variables(subject, case);
                inner.under(fields, |inner| inner.put(arm, target));
            }));
        }
        blocks.extend(rest.map(|rest| self.block(|inner| inner.put(rest, target))));
        if blocks.len() == 1 {
            return self.block.append(&mut blocks[0]);
        }
        let number = match self.locals[subject.0] {
            Type::Data(_) => self.name(Type::I32, Value::Tag(subject)),
            _ => subject,
        };
        self.block.push(Statement::Switch(number, taken, blocks));
    }

    /// Where an arm finds what it binds: the fields of its case, or a fact.
    fn variables(&mut self, subject: Local, case: usize) -> Vec<Option<Local>> {
        let Type::Data(id) = self.locals[subject.0] else {
            return vec![None];
        };
        let fields = 0..self.types.entered[id.0].1.cases[case].len();
        fields
            .map(|number| Some(self.field(subject, case, number)))
            .collect()
    }

    fn field(&mut self, subject: Local, case: usize, number: usize) -> Local {
        let Type::Data(id) = self.locals[subject.0] else {
            unreachable!("only a struct and an enum have fields")
        };
        let ty = self.types.entered[id.0].1.cases[case][number];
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
