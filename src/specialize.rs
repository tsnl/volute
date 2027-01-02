use std::collections::HashMap;
use std::mem;
use std::ops::Range;

use crate::core::{self, Definition, Definitions, Term, What};
use crate::eval;
use crate::ir::{
    Block, Data, DataId, Function, FunctionId, Host, Local, Program, Statement, Type, Value,
};
use crate::primitives::PRIMITIVES;
use crate::report::Diagnostic;

//
// Public API
//

/// What the constants and `main` call, and what that calls. A function is copied for each choice of the types and the
/// instances that it takes.
pub fn specialize(program: &core::Program) -> Result<Program, Diagnostic> {
    let mut made = Made {
        program,
        types: Vec::new(),
        hosts: Vec::new(),
        copies: Vec::new(),
        waiting: Vec::new(),
        texts: Vec::new(),
    };
    let constants = constants(program).map(|id| made.copy(Origin::Definition(id), vec![]));
    let constants = constants.collect();
    let main = made.copy(Origin::Definition(program.main), vec![]);
    let mut functions = Vec::new();
    while let Some(next) = made.waiting.pop() {
        made.limit(next)?;
        functions.push((next.0, made.function(next)));
    }
    functions.sort_by_key(|(number, _)| *number);
    Ok(Program {
        functions: functions.into_iter().map(|(_, it)| it).collect(),
        types: made.types.into_iter().map(|(_, data)| data).collect(),
        hosts: made.hosts,
        texts: made.texts,
        constants,
        main,
    })
}

/// Groups come after those they use, so this is also the order to compute the constants in.
fn constants(program: &core::Program) -> impl Iterator<Item = core::Id> {
    let ids = program.groups.iter().flatten().copied();
    ids.filter(|id| {
        let Definition { result, what, .. } = program.definition(*id);
        matches!(what, What::Constant(_)) && time(program, result) == Time::Running
    })
}

/// What is made of a program so far. Each type and each copy is entered once, when something first asks for it, and is
/// found again by its value.
struct Made<'p> {
    program: &'p core::Program,
    types: Vec<(Term, Data)>,
    hosts: Vec<Host>,
    /// Each at the index of its function: where that is written, and the types and the instances that it takes here.
    copies: Vec<(Origin, Vec<Term>)>,
    /// Those whose bodies are not lowered yet. The last is next, so that a chain without end is followed before the
    /// many that branch from it.
    waiting: Vec<FunctionId>,
    texts: Vec<String>,
}

//
// Types
//

impl Made<'_> {
    /// The type of a value, or of what a run gives, once the types that it names are known.
    fn run_time(&mut self, ty: &Term, scope: &Scope) -> Type {
        match ty {
            Term::Run(result) => self.run_time(result, scope),
            ty => self.enter(known_in(self.program, ty, scope)),
        }
    }

    /// A type may hold itself, so it has its place before its fields are entered.
    fn enter(&mut self, ty: Term) -> Type {
        if let Term::Builtin(builtin) = ty {
            return builtin_type(builtin);
        }
        if let Some(number) = self.types.iter().position(|(other, _)| *other == ty) {
            return Type::Data(DataId(number));
        }
        let number = self.types.len();
        self.types.push((ty.clone(), Data::new()));
        for case in 0..self.program.cases(ty.data().0).len() {
            let fields = eval::fields(self.program, &ty, case).into_iter();
            let fields = fields.map(|field| self.enter(field)).collect();
            self.types[number].1.push(fields);
        }
        Type::Data(DataId(number))
    }
}

/// What a type or an instance is here.
fn known_in(program: &core::Program, term: &Term, scope: &Scope) -> Term {
    eval::evaluate(program, term, &|number| match &scope[&number] {
        Variable::Known(value) => Some(value.clone()),
        _ => unreachable!("what is known names only what is"),
    })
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

fn time(program: &core::Program, ty: &Term) -> Time {
    match ty {
        Term::Type | Term::Fn(..) => Time::Compiling,
        Term::Same(_) => Time::Never,
        Term::Data(id, _) if program.is_class(*id) => Time::Compiling,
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

/// Where a function is written.
#[derive(Clone, Copy, PartialEq)]
enum Origin {
    Definition(core::Id),
    /// In the field of this number of the instance that an `impl` makes.
    Field(core::Id, usize),
}

/// How many types and instances what a copy takes may be made of. A function that calls itself at a type made of its own
/// would need another copy without end, each at a larger one.
const LARGEST: usize = 200;

impl Made<'_> {
    /// It is entered before its body is lowered, so that a call of itself finds it.
    fn copy(&mut self, of: Origin, known: Vec<Term>) -> FunctionId {
        let copy = (of, known);
        if let Some(number) = self.copies.iter().position(|other| *other == copy) {
            return FunctionId(number);
        }
        self.copies.push(copy);
        let copy = FunctionId(self.copies.len() - 1);
        self.waiting.push(copy);
        copy
    }

    fn host(&mut self, host: Host) -> usize {
        let found = self.hosts.iter().position(|it| *it == host);
        found.unwrap_or_else(|| {
            self.hosts.push(host);
            self.hosts.len() - 1
        })
    }

    /// What each parameter is, the types of those that are there at run time, and the type of what it gives.
    fn signature(&mut self, of: Origin, known: &[Term]) -> (Scope, Vec<Type>, Type) {
        match of {
            Origin::Definition(id) => self.definition(id, known),
            Origin::Field(id, number) => self.field(id, number, known),
        }
    }

    fn definition(&mut self, id: core::Id, known: &[Term]) -> (Scope, Vec<Type>, Type) {
        let Definition { taken, result, .. } = self.program.definition(id);
        let (mut scope, mut parameters) = (Scope::new(), Vec::new());
        let mut known = known.iter();
        for (number, ty) in taken.iter().enumerate() {
            let variable = match time(self.program, ty) {
                Time::Compiling => Variable::Known(known.next().unwrap().clone()),
                Time::Never => Variable::Fact,
                Time::Running => {
                    parameters.push(self.run_time(ty, &scope));
                    Variable::Local(Local(parameters.len() - 1))
                }
            };
            scope.insert(number, variable);
        }
        let result = self.run_time(result, &scope);
        (scope, parameters, result)
    }

    /// This one is under what the `impl` takes, and its class says its type.
    fn field(&mut self, id: core::Id, number: usize, known: &[Term]) -> (Scope, Vec<Type>, Type) {
        let class = &self.program.definition(id).result;
        let class = eval::evaluate(self.program, class, &eval::bound(known));
        let fields = eval::fields(self.program, &class, 0);
        let Term::Fn(_, taken, result) = &fields[number] else {
            unreachable!("an instance holds only functions")
        };
        let (own, _) = held(self.program, id, number);
        let parameters: Vec<Type> = taken.iter().map(|ty| self.enter(ty.clone())).collect();
        let locals = own.zip((0..).map(|number| Variable::Local(Local(number))));
        let known = known.iter().cloned().map(Variable::Known).enumerate();
        let result = self.enter((**result).clone());
        (known.chain(locals).collect(), parameters, result)
    }

    fn limit(&self, last: FunctionId) -> Result<(), Diagnostic> {
        let (of, known) = &self.copies[last.0];
        let (Origin::Definition(id) | Origin::Field(id, _)) = *of;
        match known.iter().map(Term::size).sum::<usize>() > LARGEST {
            true => Err(Diagnostic {
                id: "endless-copies",
                place: self.program.definitions[id.0].place.clone(),
                message: format!(
                    "`{}` would be copied without end, each time for a larger type",
                    self.program.name(id)
                ),
            }),
            false => Ok(()),
        }
    }
}

//
// Functions
//

impl Made<'_> {
    fn function(&mut self, id: FunctionId) -> Function {
        let (of, known) = self.copies[id.0].clone();
        let (scope, locals, result) = self.signature(of, &known);
        let (value, asks) = match of {
            Origin::Field(instance, number) => (held(self.program, instance, number).1, false),
            Origin::Definition(definition) => {
                let Definition { result, what, .. } = self.program.definition(definition);
                match what {
                    What::Function { body, .. } | What::Constant(body) => {
                        (body, matches!(result, Term::Run(_)))
                    }
                    _ => unreachable!("this has no body"),
                }
            }
        };
        let parameters = locals.len();
        let mut body = Lowering {
            scope,
            locals,
            block: Vec::new(),
            made: self,
        };
        body.put(value, Target::Return);
        Function {
            asks,
            parameters,
            locals: body.locals,
            result,
            body: body.block,
        }
    }
}

/// The function in the field of this number of what an `impl` makes: the numbers of what it takes, and its body.
fn held(program: &core::Program, id: core::Id, number: usize) -> (Range<usize>, &Term) {
    let fields = program.instance_fields(id).expect("an `impl` makes one");
    match &fields[number] {
        Term::Lambda(first, taken, body) => (*first..first + taken.len(), body),
        _ => unreachable!("an instance holds only functions"),
    }
}

struct Lowering<'f, 'p> {
    made: &'f mut Made<'p>,
    scope: Scope,
    locals: Vec<Type>,
    block: Block,
}

/// What each variable is, by its number.
type Scope = HashMap<usize, Variable>;

/// What a variable in scope is.
#[derive(Clone)]
enum Variable {
    Local(Local),
    /// A type or an instance.
    Known(Term),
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
    fn put(&mut self, term: &Term, target: Target) {
        match (term, target) {
            (
                Term::Let {
                    variable,
                    ty,
                    value,
                    body,
                    ..
                },
                _,
            ) => match gives(body, *variable, ty) {
                true => self.put(value, target),
                false => {
                    self.bind(*variable, ty, value);
                    self.put(body, target);
                }
            },
            (Term::Done { value, .. }, _) => self.put(value, target),
            (
                Term::Match {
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
            (Term::Call(function, arguments), Target::Return) => {
                let (ty, called) = self.call(function, arguments);
                let last = match called {
                    Value::Call(function, arguments) => Statement::Tail(function, arguments),
                    operation => Statement::Return(self.name(ty, operation)),
                };
                self.block.push(last);
            }
            _ => {
                let value = self.term(term);
                self.block.push(match target {
                    Target::Return => Statement::Return(value),
                    Target::Local(local) => Statement::Let(local, Value::Copy(value)),
                });
            }
        }
    }

    fn term(&mut self, term: &Term) -> Local {
        match term {
            Term::Variable(number, _) => match self.scope[number] {
                Variable::Local(local) => local,
                _ => unreachable!("what is known, and a fact, are not there at run time"),
            },
            Term::Global(id) => {
                let mut constants = constants(self.made.program);
                let constant = constants.position(|it| it == *id).unwrap();
                let (_, _, ty) = self.made.definition(*id, &[]);
                self.name(ty, Value::Constant(constant))
            }
            Term::Call(function, arguments) => {
                let (ty, called) = self.call(function, arguments);
                self.name(ty, called)
            }
            Term::Number(number, ty) => self.name(builtin_type(*ty), Value::Number(*number as u64)),
            Term::Bool(value) => self.name(Type::Bool, Value::Number(*value as u64)),
            Term::Text(text) => {
                self.made.texts.push(text.to_string());
                self.name(Type::Text, Value::Text(self.made.texts.len() - 1))
            }
            Term::Unit => self.name(Type::Unit, Value::Unit),
            Term::Match { result, .. } => {
                let result = self.run_time(result);
                let result = self.local(result);
                self.put(term, Target::Local(result));
                result
            }
            Term::Make(of, case, fields) => {
                let fields = fields.iter().map(|field| self.term(field)).collect();
                let ty = self.run_time(of);
                self.name(ty, Value::Make(*case, fields))
            }
            Term::Field(_, subject, number) => {
                let subject = self.term(subject);
                self.field(subject, 0, *number)
            }
            Term::Let { .. } | Term::Done { .. } => {
                unreachable!("what is bound stands in front of a body")
            }
            Term::Type
            | Term::Data(..)
            | Term::Builtin(_)
            | Term::Fn(..)
            | Term::Run(_)
            | Term::Same(_)
            | Term::Proof(_)
            | Term::Unknown(_)
            | Term::SomeRun(_)
            | Term::Lambda(..) => unreachable!("this is not there at run time"),
        }
    }

    /// Binds a value of this type. A proof is not made.
    fn bind(&mut self, variable: usize, ty: &Term, value: &Term) {
        let bound = match time(self.made.program, ty) {
            Time::Never => Variable::Fact,
            _ => Variable::Local(self.term(value)),
        };
        self.scope.insert(variable, bound);
    }

    /// An instruction, or a call of the copy at what is known among the arguments, and the type of what it gives.
    fn call(&mut self, function: &Term, arguments: &[Term]) -> (Type, Value) {
        let program = self.made.program;
        let (origin, known, locals) = match function {
            Term::Field(_, instance, number) => {
                let (origin, known) = self.origin(instance, *number);
                let locals = arguments.iter().map(|it| self.term(it)).collect();
                (origin, known, locals)
            }
            function => {
                let taken = &program.definition(function.global()).taken;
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
        let (_, parameters, result) = self.made.signature(origin, &known);
        if let Origin::Definition(id) = origin {
            match &program.definition(id).what {
                What::Primitive(row) => {
                    return (result, Value::Operate(&PRIMITIVES[*row], locals));
                }
                What::Extern { module, name, .. } => {
                    let (module, name) = (module.clone(), name.clone());
                    let host = Host {
                        module,
                        name,
                        parameters,
                        result,
                    };
                    return (result, Value::Ask(self.made.host(host), locals));
                }
                _ => {}
            }
        }
        (result, Value::Call(self.made.copy(origin, known), locals))
    }

    /// The function that an instance holds in the field of this number. One that only passes on what it takes is the
    /// function that it calls, so an operator on numbers is an instruction and not a call.
    fn origin(&self, instance: &Term, number: usize) -> (Origin, Vec<Term>) {
        let program = self.made.program;
        let Term::Call(function, known) = known_in(program, instance, &self.scope) else {
            unreachable!("only an `impl` makes an instance")
        };
        let id = function.global();
        let (mut own, body) = held(program, id, number);
        if let Term::Call(function, arguments) = body
            && let Term::Global(called) = **function
        {
            let taken = &program.definition(called).taken;
            let given = || taken.iter().zip(arguments.iter());
            let at = |when| given().filter(move |it| time(program, it.0) == when);
            let (of_known, mut passed) = (at(Time::Compiling), at(Time::Running));
            let mut is_next =
                |it: &Term| matches!(it, Term::Variable(number, _) if own.next() == Some(*number));
            if passed.all(|it| is_next(it.1)) && own.next().is_none() {
                let of_known =
                    of_known.map(|it| eval::evaluate(program, it.1, &eval::bound(&known)));
                return (Origin::Definition(called), of_known.collect());
            }
        }
        (Origin::Field(id, number), known.to_vec())
    }

    fn run_time(&mut self, ty: &Term) -> Type {
        self.made.run_time(ty, &self.scope)
    }

    /// The arm that several cases take is lowered once. Where there is one arm, nothing asks for the case.
    fn switch(
        &mut self,
        subject: Local,
        arms: &[Option<core::Arm>],
        rest: Option<&Term>,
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
                let fields = inner.variables(subject, case).into_iter();
                inner.scope.extend((arm.first..).zip(fields));
                inner.put(&arm.body, target);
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
        let fields = 0..self.made.types[id.0].1[case].len();
        fields
            .map(|number| Variable::Local(self.field(subject, case, number)))
            .collect()
    }

    fn field(&mut self, subject: Local, case: usize, number: usize) -> Local {
        let Type::Data(id) = self.locals[subject.0] else {
            unreachable!("only a struct and an enum have fields")
        };
        let ty = self.made.types[id.0].1[case][number];
        self.name(ty, Value::Field(subject, case, number))
    }

    fn block(&mut self, lower: impl FnOnce(&mut Self)) -> Block {
        let outer = mem::take(&mut self.block);
        lower(self);
        mem::replace(&mut self.block, outer)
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

/// Whether a body gives this variable, or the one value that its type has. Then what is bound to it has the target of the
/// whole, and a call may be the last thing done.
fn gives(body: &Term, variable: usize, ty: &Term) -> bool {
    match body {
        Term::Variable(number, _) => *number == variable,
        Term::Unit => *ty == Term::Builtin(core::Builtin::Unit),
        Term::Done { value, .. } => gives(value, variable, ty),
        Term::Let { ty: of, body, .. } if matches!(**of, Term::Same(_)) => {
            gives(body, variable, ty)
        }
        _ => false,
    }
}
