use std::iter::successors;
use std::mem;

use crate::core::{self, Definitions, What};
use crate::eval::{self, type_name};
use crate::ir::{
    Block, Body, ConstantId, Data, DataId, Function, FunctionId, Local, Program, Statement, Type,
    Value,
};
use crate::primitives::PRIMITIVES;
use crate::report::Diagnostic;
use crate::value;

//
// Public API
//

/// What the constants and `main` call, and what that calls. A function is copied for each choice of its type arguments.
pub fn specialize(program: &core::Program) -> Result<Program, Diagnostic> {
    let mut made = Made {
        program,
        types: Vec::new(),
        copies: Vec::new(),
        waiting: Vec::new(),
        data: Vec::new(),
    };
    let constants = constants(program).map(|id| made.copy(id, vec![], None));
    let constants = constants.collect();
    let main = made.copy(program.main, vec![], None);
    let mut functions = Vec::new();
    while let Some(next) = made.waiting.pop() {
        made.limit(next)?;
        functions.push((next.0, made.function(next)));
    }
    functions.sort_by_key(|(number, _)| *number);
    Ok(Program {
        functions: functions.into_iter().map(|(_, it)| it).collect(),
        types: made.types.into_iter().map(|(_, data)| data).collect(),
        data: made.data,
        constants,
        main,
    })
}

/// Groups come after those they use, so this is also the order to compute the constants in.
fn constants(program: &core::Program) -> impl Iterator<Item = core::Id> {
    let ids = program.groups.iter().flatten().copied();
    ids.filter(|id| match program.what(*id) {
        What::Value { ty, .. } => !matches!(ty, core::Term::Fn(..) | core::Term::Type),
        What::Extern { .. } | What::Data { .. } => false,
    })
}

/// What is made of a program so far. Each type and each copy is entered once, when something first asks for it, and is
/// found again by its value.
struct Made<'p> {
    program: &'p core::Program,
    types: Vec<(value::Value, Data)>,
    /// Each at the index of its function.
    copies: Vec<Copy>,
    /// Those whose bodies are not lowered yet. The last is next, so that a chain without end is followed before the
    /// many that branch from it.
    waiting: Vec<FunctionId>,
    data: Vec<u8>,
}

//
// Types
//

impl Made<'_> {
    /// The type of a value, or of what a run gives, once the types that it names are known.
    fn run_time(&mut self, ty: &core::Term, scope: &[Variable]) -> Type {
        match ty {
            core::Term::Run(result) => self.run_time(result, scope),
            ty => self.enter(type_in(self.program, ty, scope)),
        }
    }

    fn enter(&mut self, ty: value::Value) -> Type {
        if let value::Value::Builtin(builtin) = ty {
            return builtin_type(builtin);
        }
        if let Some(number) = self.types.iter().position(|(other, _)| *other == ty) {
            return Type::Data(DataId(number));
        }
        let mut cases = Vec::new();
        for case in 0..self.program.cases(ty.data().0).len() {
            let fields = eval::fields(self.program, &ty, case).into_iter();
            cases.push(fields.map(|field| self.enter(field)).collect());
        }
        self.types.push((ty, Data { cases }));
        Type::Data(DataId(self.types.len() - 1))
    }
}

fn type_in(program: &core::Program, ty: &core::Term, scope: &[Variable]) -> value::Value {
    eval::evaluate(
        program,
        ty,
        &|index| match &scope[scope.len() - 1 - index] {
            Variable::Type(ty) => ty.clone(),
            _ => unreachable!("a type names only types"),
        },
    )
}

fn builtin_type(builtin: core::Builtin) -> Type {
    match builtin {
        core::Builtin::I32 => Type::I32,
        core::Builtin::Bool => Type::Bool,
        core::Builtin::Text => Type::Text,
        core::Builtin::Unit | core::Builtin::Io => Type::Unit,
    }
}

//
// Copies
//

/// A definition at one choice of its type arguments.
struct Copy {
    of: core::Id,
    types: Vec<value::Value>,
    /// Whose call first asked for it.
    caller: Option<FunctionId>,
    /// What each parameter is in the body.
    scope: Vec<Variable>,
    /// The types of those that are there at run time.
    parameters: Vec<Type>,
    /// The type of a constant, or of what a function gives.
    result: Type,
}

/// How many copies of one function may each be asked for by the one before. A function that calls itself at a type made
/// of its own would need another without end.
const COPIES_IN_A_ROW: usize = 8;

impl Made<'_> {
    /// It is entered before its body is lowered, so that a call of itself finds it.
    fn copy(
        &mut self,
        of: core::Id,
        types: Vec<value::Value>,
        caller: Option<FunctionId>,
    ) -> FunctionId {
        let is_it = |other: &Copy| other.of == of && other.types == types;
        if let Some(number) = self.copies.iter().position(is_it) {
            return FunctionId(number);
        }
        let (taken, result) = signature(self.program, of);
        let (mut scope, mut parameters) = (Vec::new(), Vec::new());
        let mut given = types.iter();
        for ty in taken {
            let variable = match ty {
                core::Term::Type => Variable::Type(given.next().unwrap().clone()),
                ty => {
                    parameters.push(self.run_time(ty, &scope));
                    Variable::Local(Local(parameters.len() - 1))
                }
            };
            scope.push(variable);
        }
        let result = self.run_time(result, &scope);
        self.copies.push(Copy {
            of,
            types,
            caller,
            scope,
            parameters,
            result,
        });
        let copy = FunctionId(self.copies.len() - 1);
        self.waiting.push(copy);
        copy
    }

    fn limit(&self, last: FunctionId) -> Result<(), Diagnostic> {
        let caller = |copy: &&Copy| copy.caller.map(|it| &self.copies[it.0]);
        let mut calls: Vec<&Copy> = successors(Some(&self.copies[last.0]), caller).collect();
        let repeated = calls[0].of;
        calls.reverse();
        let same = (0..calls.len()).filter(|index| calls[*index].of == repeated);
        let same: Vec<usize> = same.collect();
        if same.len() <= COPIES_IN_A_ROW {
            return Ok(());
        }
        let calls = &calls[same[0]..=same[1]];
        let calls: Vec<String> = calls.iter().map(|it| self.name(it)).collect();
        let definition = &self.program.definitions[repeated.0];
        let (name, calls) = (&definition.name, calls.join(", which calls "));
        Err(Diagnostic {
            id: "endless-copies",
            place: definition.place.clone(),
            message: format!("`{name}` would be copied without end: {calls}, and so on"),
        })
    }

    fn name(&self, copy: &Copy) -> String {
        let name = self.program.name(copy.of);
        let types: Vec<String> = copy
            .types
            .iter()
            .map(|ty| type_name(self.program, ty))
            .collect();
        match types.is_empty() {
            true => format!("`{name}`"),
            false => format!("`{name}` at `{}`", types.join("`, `")),
        }
    }
}

//
// Functions
//

impl Made<'_> {
    fn function(&mut self, id: FunctionId) -> Function {
        let copy = &self.copies[id.0];
        let (parameters, result) = (copy.parameters.len(), copy.result);
        let (locals, body) = match self.program.what(copy.of) {
            What::Value { value, .. } => self.body(id, value),
            What::Extern { module, name, .. } => {
                let (module, name) = (module.clone(), name.clone());
                (copy.parameters.clone(), Body::Host { module, name })
            }
            What::Data { .. } => unreachable!("a type is not there at run time"),
        };
        Function {
            parameters,
            locals,
            result,
            body,
        }
    }

    fn body(&mut self, id: FunctionId, value: &core::Term) -> (Vec<Type>, Body) {
        let copy = &self.copies[id.0];
        let mut body = Lowering {
            scope: copy.scope.clone(),
            locals: copy.parameters.clone(),
            block: Vec::new(),
            id,
            made: self,
        };
        let value = match value {
            core::Term::Lambda(_, body) => body,
            value => value,
        };
        body.put(value, Target::Return);
        (body.locals, Body::Block(body.block))
    }
}

/// What a definition takes, and the type of what it is or gives.
fn signature(program: &core::Program, id: core::Id) -> (&[core::Term], &core::Term) {
    match program.what(id) {
        What::Value { ty, .. } | What::Extern { ty, .. } => match ty {
            core::Term::Fn(taken, result) => (taken, result),
            ty => (&[], ty),
        },
        What::Data { .. } => unreachable!("a type is not there at run time"),
    }
}

struct Lowering<'f, 'p> {
    made: &'f mut Made<'p>,
    /// The function that this is the body of.
    id: FunctionId,
    /// The innermost is last.
    scope: Vec<Variable>,
    locals: Vec<Type>,
    block: Block,
}

/// What a variable in scope is.
#[derive(Clone)]
enum Variable {
    Local(Local),
    Type(value::Value),
    /// Nothing is there at run time.
    Fact,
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
                    self.under([Variable::Local(value)], |inner| inner.put(body, target));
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
                let (function, arguments) = self.call(*id, arguments);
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
            core::Term::Local(index) => match self.scope[self.scope.len() - 1 - index] {
                Variable::Local(local) => local,
                _ => unreachable!("a type and a fact are not there at run time"),
            },
            core::Term::Global(id) => {
                let mut constants = constants(self.made.program);
                let constant = ConstantId(constants.position(|it| it == *id).unwrap());
                let function = self.made.copy(*id, vec![], Some(self.id));
                let ty = self.made.copies[function.0].result;
                self.name(ty, Value::Constant(constant))
            }
            core::Term::Call(id, arguments) => {
                let (function, arguments) = self.call(*id, arguments);
                let ty = self.made.copies[function.0].result;
                self.name(ty, Value::Call(function, arguments))
            }
            core::Term::Number(number, ty) => {
                self.name(builtin_type(*ty), Value::Number(*number as u64))
            }
            core::Term::Bool(value) => self.name(Type::Bool, Value::Number(*value as u64)),
            core::Term::Text(text) => {
                let start = self.made.data.len();
                self.made.data.extend(text.bytes());
                self.name(Type::Text, Value::Text(start..self.made.data.len()))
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
                self.under([Variable::Local(value)], |inner| inner.term(body))
            }
            core::Term::Done { value, .. } => self.term(value),
            core::Term::Match { result, .. } => {
                let result = self.run_time(result);
                let result = self.local(result);
                self.put(term, Target::Local(result));
                result
            }
            core::Term::Make(of, case, fields) => {
                let fields = fields.iter().map(|field| self.term(field)).collect();
                let ty = self.run_time(of);
                self.name(ty, Value::Make(*case, fields))
            }
            core::Term::Field(_, subject, number) => {
                let subject = self.term(subject);
                self.field(subject, 0, *number)
            }
            core::Term::Type | core::Term::Builtin(_) | core::Term::Fn(..) | core::Term::Run(_) => {
                unreachable!("a type is not there at run time")
            }
            core::Term::Unknown { .. } => unreachable!("the elaborator solves each"),
            core::Term::SomeRun(_) => unreachable!("a witness is not run"),
            core::Term::Lambda(..) => unreachable!("a function is only defined and called"),
        }
    }

    /// The copy to call, at the types that are among the arguments, and the others.
    fn call(&mut self, id: core::Id, arguments: &[core::Term]) -> (FunctionId, Vec<Local>) {
        let (taken, _) = signature(self.made.program, id);
        let (mut types, mut locals) = (Vec::new(), Vec::new());
        for (ty, argument) in taken.iter().zip(arguments) {
            match ty {
                core::Term::Type => types.push(type_in(self.made.program, argument, &self.scope)),
                _ => locals.push(self.term(argument)),
            }
        }
        (self.made.copy(id, types, Some(self.id)), locals)
    }

    fn run_time(&mut self, ty: &core::Term) -> Type {
        self.made.run_time(ty, &self.scope)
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

    /// What an arm binds: the fields of its case, or a fact.
    fn variables(&mut self, subject: Local, case: usize) -> Vec<Variable> {
        let Type::Data(id) = self.locals[subject.0] else {
            return vec![Variable::Fact];
        };
        let fields = 0..self.made.types[id.0].1.cases[case].len();
        fields
            .map(|number| Variable::Local(self.field(subject, case, number)))
            .collect()
    }

    fn field(&mut self, subject: Local, case: usize, number: usize) -> Local {
        let Type::Data(id) = self.locals[subject.0] else {
            unreachable!("only a struct and an enum have fields")
        };
        let ty = self.made.types[id.0].1.cases[case][number];
        self.name(ty, Value::Field(subject, case, number))
    }

    fn block(&mut self, lower: impl FnOnce(&mut Self)) -> Block {
        let outer = mem::take(&mut self.block);
        lower(self);
        mem::replace(&mut self.block, outer)
    }

    fn under<T>(
        &mut self,
        variables: impl IntoIterator<Item = Variable>,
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
