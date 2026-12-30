use std::iter::successors;
use std::mem;

use crate::core::{self, Definitions, What};
use crate::eval::{self, written};
use crate::ir::{
    ArcId, Block, Body, ConstantId, Data, DataId, Function, FunctionId, Local, Program, Statement,
    Type, Value,
};
use crate::primitives::PRIMITIVES;
use crate::report::Diagnostic;
use crate::value;

//
// Public API
//

/// What the constants and `main` call, and what that calls. A function is copied for each choice of the types and the
/// instances that it takes.
pub fn specialize(program: &core::Program) -> Result<Program, Diagnostic> {
    let mut made = Made {
        program,
        types: Vec::new(),
        arcs: Vec::new(),
        copies: Vec::new(),
        waiting: Vec::new(),
        data: Vec::new(),
    };
    let constants = constants(program).map(|id| made.copy(Origin::Definition(id), vec![], None));
    let constants = constants.collect();
    let main = made.copy(Origin::Definition(program.main), vec![], None);
    let mut functions = Vec::new();
    while let Some(next) = made.waiting.pop() {
        made.limit(next)?;
        functions.push((next.0, made.function(next)));
    }
    functions.sort_by_key(|(number, _)| *number);
    Ok(Program {
        functions: functions.into_iter().map(|(_, it)| it).collect(),
        types: made.types.into_iter().map(|(_, data)| data).collect(),
        arcs: made.arcs,
        data: made.data,
        constants,
        main,
    })
}

/// Groups come after those they use, so this is also the order to compute the constants in.
fn constants(program: &core::Program) -> impl Iterator<Item = core::Id> {
    let ids = program.groups.iter().flatten().copied();
    ids.filter(|id| match program.what(*id) {
        What::Value { ty, .. } => time(program, ty) == Time::Running,
        What::Primitive { .. } | What::Extern { .. } | What::Data { .. } => false,
    })
}

/// What is made of a program so far. Each type and each copy is entered once, when something first asks for it, and is
/// found again by its value.
struct Made<'p> {
    program: &'p core::Program,
    types: Vec<(value::Value, Data)>,
    /// What each kind of box holds, by which it is found again.
    arcs: Vec<Type>,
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
            ty => self.enter(known_in(self.program, ty, scope)),
        }
    }

    /// A type may hold itself, so it has its place before its fields are entered.
    fn enter(&mut self, ty: value::Value) -> Type {
        if let value::Value::Builtin(builtin) = ty {
            return builtin_type(builtin);
        }
        if let Some(number) = self.types.iter().position(|(other, _)| *other == ty) {
            return Type::Data(DataId(number));
        }
        let (id, arguments) = ty.data();
        if self.program.is_box(id) {
            let held = self.enter(arguments[0].clone());
            return self.enter_box(held);
        }
        let number = self.types.len();
        let data = Data {
            name: written(self.program, &ty),
            place: self.program.definitions[id.0].place.clone(),
            cases: Vec::new(),
        };
        self.types.push((ty.clone(), data));
        for case in 0..self.program.cases(id).len() {
            let fields = eval::fields(self.program, &ty, case).into_iter();
            let fields = fields.map(|field| self.enter(field)).collect();
            self.types[number].1.cases.push(fields);
        }
        Type::Data(DataId(number))
    }

    fn enter_box(&mut self, held: Type) -> Type {
        let entered = self.arcs.iter().position(|other| *other == held);
        Type::Arc(ArcId(entered.unwrap_or_else(|| {
            self.arcs.push(held);
            self.arcs.len() - 1
        })))
    }
}

/// What a type or an instance is here.
fn known_in(program: &core::Program, term: &core::Term, scope: &[Variable]) -> value::Value {
    eval::evaluate(
        program,
        term,
        &|index| match &scope[scope.len() - 1 - index] {
            Variable::Known(value) => value.clone(),
            _ => unreachable!("what is known names only what is"),
        },
    )
}

/// When what has a type is there.
#[derive(PartialEq)]
enum Time {
    /// A type, an instance, or what is only called.
    Compiling,
    Running,
    /// A proof.
    Never,
}

fn time(program: &core::Program, ty: &core::Term) -> Time {
    match ty {
        core::Term::Type | core::Term::Fn(..) => Time::Compiling,
        core::Term::Fact(..) => Time::Never,
        core::Term::Global(_) | core::Term::Call(..) if program.is_class(ty.global()) => {
            Time::Compiling
        }
        _ => Time::Running,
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

//
// Copies
//

/// A function at one choice of the types and the instances that it takes.
struct Copy {
    of: Origin,
    known: Vec<value::Value>,
    /// Whose call first asked for it.
    caller: Option<FunctionId>,
    /// What each parameter is in the body.
    scope: Scope,
    /// The types of those that are there at run time.
    parameters: Vec<Type>,
    /// The type of a constant, or of what a function gives.
    result: Type,
}

impl Copy {
    /// How many types and instances what it takes is made of.
    fn size(&self) -> usize {
        self.known.iter().map(value::Value::size).sum()
    }
}

/// Where a function is written.
#[derive(Clone, Copy, PartialEq)]
enum Origin {
    Definition(core::Id),
    /// In the field of this number of the instance that an `impl` makes.
    Field(core::Id, usize),
}

/// How many copies of one function may each be asked for by the one before, none for less than the last. A function
/// that calls itself at a type made of its own would need another without end, and one that takes a type apart would
/// not.
const COPIES_IN_A_ROW: usize = 8;

impl Made<'_> {
    /// It is entered before its body is lowered, so that a call of itself finds it.
    fn copy(
        &mut self,
        of: Origin,
        known: Vec<value::Value>,
        caller: Option<FunctionId>,
    ) -> FunctionId {
        let is_it = |other: &Copy| other.of == of && other.known == known;
        if let Some(number) = self.copies.iter().position(is_it) {
            return FunctionId(number);
        }
        let (scope, parameters, result) = match of {
            Origin::Definition(id) => self.definition(id, &known),
            Origin::Field(id, number) => self.field(id, number, &known),
        };
        self.copies.push(Copy {
            of,
            known,
            caller,
            scope,
            parameters,
            result,
        });
        let copy = FunctionId(self.copies.len() - 1);
        self.waiting.push(copy);
        copy
    }

    /// What each parameter of a definition is, the types of those that are there at run time, and the result's.
    fn definition(&mut self, id: core::Id, known: &[value::Value]) -> (Scope, Vec<Type>, Type) {
        let (taken, result) = signature(self.program, id);
        let (mut scope, mut parameters) = (Vec::new(), Vec::new());
        let mut known = known.iter();
        for ty in taken {
            let variable = match time(self.program, ty) {
                Time::Compiling => Variable::Known(known.next().unwrap().clone()),
                Time::Never => Variable::Fact,
                Time::Running => {
                    parameters.push(self.run_time(ty, &scope));
                    Variable::Local(Local(parameters.len() - 1))
                }
            };
            scope.push(variable);
        }
        let result = self.run_time(result, &scope);
        (scope, parameters, result)
    }

    /// The same of a function in an instance, which is under what the `impl` takes. Its class says its type.
    fn field(
        &mut self,
        id: core::Id,
        number: usize,
        known: &[value::Value],
    ) -> (Scope, Vec<Type>, Type) {
        let (_, class) = signature(self.program, id);
        let class = eval::evaluate(self.program, class, &eval::bound(known));
        let fields = eval::fields(self.program, &class, 0);
        let value::Value::Fn(taken, result) = &fields[number] else {
            unreachable!("an instance holds only functions")
        };
        let parameters: Vec<Type> = taken.iter().map(|ty| self.enter(ty.clone())).collect();
        let locals = (0..parameters.len()).map(|number| Variable::Local(Local(number)));
        let known = known.iter().cloned().map(Variable::Known);
        let result = self.enter((**result).clone());
        (known.chain(locals).collect(), parameters, result)
    }

    fn limit(&self, last: FunctionId) -> Result<(), Diagnostic> {
        let caller = |copy: &&Copy| copy.caller.map(|it| &self.copies[it.0]);
        let mut calls: Vec<&Copy> = successors(Some(&self.copies[last.0]), caller).collect();
        let (repeated, size) = (calls[0].of, calls[0].size());
        calls.reverse();
        let is_repeated = |call: &Copy| call.of == repeated && call.size() <= size;
        let same = (0..calls.len()).filter(|index| is_repeated(calls[*index]));
        let same: Vec<usize> = same.collect();
        if same.len() <= COPIES_IN_A_ROW {
            return Ok(());
        }
        let calls = &calls[same[0]..=same[1]];
        let calls: Vec<String> = calls.iter().map(|it| self.name(it)).collect();
        let (Origin::Definition(id) | Origin::Field(id, _)) = repeated;
        let (name, calls) = (self.written(repeated), calls.join(", which calls "));
        Err(Diagnostic {
            id: "endless-copies",
            place: self.program.definitions[id.0].place.clone(),
            message: format!("`{name}` would be copied without end: {calls}, and so on"),
        })
    }

    fn name(&self, copy: &Copy) -> String {
        let name = self.written(copy.of);
        let types: Vec<String> = copy
            .known
            .iter()
            .map(|ty| written(self.program, ty))
            .collect();
        match types.is_empty() {
            true => format!("`{name}`"),
            false => format!("`{name}` at `{}`", types.join("`, `")),
        }
    }

    fn written(&self, origin: Origin) -> String {
        match origin {
            Origin::Definition(id) => self.program.name(id),
            Origin::Field(id, number) => {
                let class = signature(self.program, id).1.global();
                let field = &self.program.cases(class)[0].fields[number].name;
                format!("{}.{field}", self.program.name(id))
            }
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
        let (locals, body) = match copy.of {
            Origin::Field(instance, number) => {
                self.body(id, &self.program.instance_fields(instance)[number])
            }
            Origin::Definition(definition) => match self.program.what(definition) {
                What::Value { value, .. } => self.body(id, value),
                What::Extern { module, name, .. } => {
                    let (module, name) = (module.clone(), name.clone());
                    (copy.parameters.clone(), Body::Host { module, name })
                }
                What::Primitive { .. } => unreachable!("a call of it is an instruction"),
                What::Data { .. } => unreachable!("a type is not there at run time"),
            },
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
        What::Value { ty, .. } | What::Primitive { ty, .. } | What::Extern { ty, .. } => match ty {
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
    scope: Scope,
    locals: Vec<Type>,
    block: Block,
}

type Scope = Vec<Variable>;

/// What a variable in scope is.
#[derive(Clone)]
enum Variable {
    Local(Local),
    /// A type or an instance.
    Known(value::Value),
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
            (core::Term::Let { ty, value, body }, _)
            | (
                core::Term::Then {
                    ty,
                    step: value,
                    rest: body,
                    ..
                },
                _,
            ) => match gives(body, 0) {
                true => self.put(value, target),
                false => {
                    let variable = self.variable(ty, value);
                    self.under([variable], |inner| inner.put(body, target));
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
            (core::Term::Call(function, arguments), Target::Return) => {
                match self.call(function, arguments) {
                    (_, Value::Call(function, arguments)) => {
                        self.block.push(Statement::Tail(function, arguments));
                    }
                    (ty, operation) => {
                        let value = self.name(ty, operation);
                        self.block.push(Statement::Return(value));
                    }
                }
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
                _ => unreachable!("what is known, and a fact, are not there at run time"),
            },
            core::Term::Global(id) => {
                let mut constants = constants(self.made.program);
                let constant = ConstantId(constants.position(|it| it == *id).unwrap());
                let function = self
                    .made
                    .copy(Origin::Definition(*id), vec![], Some(self.id));
                let ty = self.made.copies[function.0].result;
                self.name(ty, Value::Constant(constant))
            }
            core::Term::Call(function, arguments) => {
                let (ty, called) = self.call(function, arguments);
                self.name(ty, called)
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
            core::Term::Let { ty, value, body }
            | core::Term::Then {
                ty,
                step: value,
                rest: body,
                ..
            } => {
                let variable = self.variable(ty, value);
                self.under([variable], |inner| inner.term(body))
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
            core::Term::Type
            | core::Term::Builtin(_)
            | core::Term::Fn(..)
            | core::Term::Run(_)
            | core::Term::Fact(..)
            | core::Term::Proof(_) => unreachable!("no type and no proof is there at run time"),
            core::Term::Unknown { .. } => unreachable!("the elaborator solves each"),
            core::Term::SomeRun(_) => unreachable!("a witness is not run"),
            core::Term::Lambda(..) => unreachable!("a function is only defined and called"),
        }
    }

    /// What a binding of a value of this type binds. A proof is not made.
    fn variable(&mut self, ty: &core::Term, value: &core::Term) -> Variable {
        match time(self.made.program, ty) {
            Time::Never => Variable::Fact,
            _ => Variable::Local(self.term(value)),
        }
    }

    /// An instruction, or a call of the copy at what is known among the arguments, and the type of what it gives.
    fn call(&mut self, function: &core::Term, arguments: &[core::Term]) -> (Type, Value) {
        let program = self.made.program;
        let (origin, known, locals) = match function {
            core::Term::Field(_, instance, number) => {
                let (origin, known) = self.held(instance, *number);
                let locals = arguments.iter().map(|it| self.term(it)).collect();
                (origin, known, locals)
            }
            function => {
                let (taken, _) = signature(program, function.global());
                let (mut known, mut locals) = (Vec::new(), Vec::new());
                for (ty, argument) in taken.iter().zip(arguments) {
                    match time(program, ty) {
                        Time::Compiling => known.push(known_in(program, argument, &self.scope)),
                        Time::Running => locals.push(self.term(argument)),
                        Time::Never => {}
                    }
                }
                (Origin::Definition(function.global()), known, locals)
            }
        };
        if let Origin::Definition(id) = origin
            && let What::Primitive { row, .. } = program.what(id)
        {
            let (.., result) = self.made.definition(id, &known);
            return (result, Value::Operate(&PRIMITIVES[*row], locals));
        }
        let copy = self.made.copy(origin, known, Some(self.id));
        let result = self.made.copies[copy.0].result;
        (result, Value::Call(copy, locals))
    }

    /// The function that an instance holds in the field of this number. One that only passes on what it takes is the
    /// function that it calls, so an operator on numbers is an instruction and not a call.
    fn held(&self, instance: &core::Term, number: usize) -> (Origin, Vec<value::Value>) {
        let program = self.made.program;
        let value::Value::Instance(id, known) = known_in(program, instance, &self.scope) else {
            unreachable!("only an `impl` makes an instance")
        };
        let core::Term::Lambda(own, body) = &program.instance_fields(id)[number] else {
            unreachable!("an instance holds only functions")
        };
        if let core::Term::Call(function, arguments) = &**body
            && let core::Term::Global(called) = **function
        {
            let given = || signature(program, called).0.iter().zip(arguments);
            let at = |when| given().filter(move |it| time(program, it.0) == when);
            let (of_known, passed) = (at(Time::Compiling), at(Time::Running));
            let own_locals = (0..own.len()).rev().map(core::Term::Local);
            if passed.map(|it| it.1.clone()).eq(own_locals) {
                let variable = |index: usize| eval::bound(&known)(index - own.len());
                let of_known = of_known.map(|it| eval::evaluate(program, it.1, &variable));
                return (Origin::Definition(called), of_known.collect());
            }
        }
        (Origin::Field(id, number), known)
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

/// Whether a body gives the variable at an index. Then what is bound to it has the target of the whole, and a call may be
/// the last thing done.
fn gives(body: &core::Term, variable: usize) -> bool {
    match body {
        core::Term::Local(index) => *index == variable,
        core::Term::Done { value, .. } => gives(value, variable),
        core::Term::Let { ty, body, .. } if matches!(**ty, core::Term::Fact(..)) => {
            gives(body, variable + 1)
        }
        _ => false,
    }
}
