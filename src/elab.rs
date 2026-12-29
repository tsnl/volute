use std::collections::HashMap;
use std::mem;
use std::path::Path;

use tree_sitter::Node;

use crate::core::{
    Builtin, Case, Definition, Definitions, Field, Id, Operator, Program, Term, What,
};
use crate::eval::{bound, evaluate, type_name};
use crate::known::{Binding, Known, builtin_type, function_type};
use crate::primitives::PRIMITIVES;
use crate::report::Diagnostic;
use crate::scope::{Form, Operand, Scope, Typed, Variable};
use crate::signature::{self, Pack, Parameter, Signature};
use crate::syntax::{self, Source, field, fields, kind};
use crate::unify::Unknowns;
use crate::value::Value;

//
// Public API
//

/// The program's definitions come after the prelude's, whose names it uses as its own.
pub fn elaborate(source: &Source) -> Result<Program, Diagnostic> {
    let prelude = syntax::parse(Path::new("prelude.volute"), PRELUDE)?;
    let mut elaborator = Elaborator {
        known: Known::before_any(&prelude, source)?,
        open: Vec::new(),
        groups: Vec::new(),
        scope: Scope::default(),
        unknowns: Unknowns::default(),
    };
    elaborator.read_signatures()?;
    for index in 0..elaborator.known.bindings.len() {
        if elaborator.known.definitions[index].is_none() {
            elaborator.define(Id(index))?;
        }
    }
    Ok(Program {
        main: elaborator.known.main()?,
        definitions: elaborator.known.definitions.into_iter().flatten().collect(),
        groups: elaborator.groups,
    })
}

const PRELUDE: &str = include_str!("../prelude.volute");

//
// Signatures: what a call needs to know of a function, known before any body is elaborated
//

impl<'s> Elaborator<'s> {
    /// Those that give types come first, since the others name what they give.
    fn read_signatures(&mut self) -> Result<(), Diagnostic> {
        let own = self.known.source;
        let ids = (0..self.known.bindings.len()).map(Id);
        let (of_types, others): (Vec<_>, Vec<_>) = ids.partition(|id| self.known.gives_a_type(*id));
        for id in of_types.into_iter().chain(others) {
            let Binding { source, node } = self.known.bindings[id.0];
            self.known.source = source;
            if let Some(function) = function_type(node) {
                let signature = self.signature(function)?;
                let name = source.text_of(field(node, "name"));
                self.known.signatures.insert(name, signature);
            }
        }
        self.known.source = own;
        Ok(())
    }

    fn signature(&mut self, function: Node<'s>) -> Result<Signature<'s>, Diagnostic> {
        let source = self.known.source;
        let is_named = ![kind::FUNCTION, kind::FN].contains(&function.kind());
        let result = field(function, "result");
        let gives_a_type = self.known.is_type_of_types(source, result);
        let mut others = ["handlers", "inferred"].iter();
        let others = others.find_map(|pack| function.child_by_field_name(pack));
        let unsupported = others.filter(|_| gives_a_type);
        if let Some(unsupported) = unsupported.or(is_named.then_some(function)) {
            return Err(source.not_yet(unsupported));
        }
        let mut parameters = Vec::new();
        for parameter in signature::parameters(source, function)? {
            let ty = self.parameter_type(&parameter, gives_a_type)?;
            parameters.push((parameter, self.scope.read_back(&ty)));
            self.scope.variables.push(Some((parameter.name, ty)));
        }
        let result = match gives_a_type {
            true => Value::Type,
            false => self.type_of_value(result)?,
        };
        let result = self.scope.read_back(&result);
        self.scope.variables.clear();
        Ok(Signature { parameters, result })
    }

    fn parameter_type(
        &mut self,
        parameter: &Parameter<'s>,
        only_types: bool,
    ) -> Result<Value, Diagnostic> {
        let node = parameter.ty;
        if parameter.pack == Pack::Handlers {
            return self.handler_type(node);
        }
        if self.known.is_type_of_types(self.known.source, node) {
            return Ok(Value::Type);
        }
        let ty = self.type_of_value(node)?;
        match only_types || parameter.pack == Pack::Inferred {
            true => Err(self.known.source.not_yet(node)),
            false => Ok(ty),
        }
    }

    fn handler_type(&mut self, node: Node<'s>) -> Result<Value, Diagnostic> {
        match self.known.source.text_of(node) {
            "IO" if self.known.named("IO").is_none() => Ok(Value::Builtin(Builtin::Io)),
            _ => {
                let _ = self.ty(node)?;
                Err(self.known.source.not_yet(node))
            }
        }
    }

    /// The type that this node says, of a parameter, a result or a local.
    fn type_of_value(&mut self, node: Node<'s>) -> Result<Value, Diagnostic> {
        let ty = self.ty(node)?;
        Ok(self.value_of(&ty))
    }

    fn value_of(&self, ty: &Term) -> Value {
        evaluate(&self.known, ty, &|index| self.scope.variable(index))
    }

    /// Adds the parameters to a scope that is empty.
    fn enter(&mut self, signature: &Signature<'s>) {
        for (parameter, ty) in &signature.parameters {
            let ty = self.value_of(ty);
            self.scope.variables.push(Some((parameter.name, ty)));
        }
    }

    /// A type as it is written. What it names is defined before anything that names it.
    fn ty(&mut self, node: Node<'s>) -> Result<Term, Diagnostic> {
        let is_handler = |(_, ty)| ty == Value::Builtin(Builtin::Io);
        let name = self.known.source.text_of(node);
        if self.known.has_step(node) || self.scope.local(name).is_some_and(is_handler) {
            let message = "a type mentions no handler and no call that needs one".to_string();
            return Err(self.known.source.report("effect-in-type", node, message));
        }
        self.check(node, &Value::Type)
    }

    /// The struct or the enum of this name, where no local hides it.
    fn data_at(&self, node: Node) -> Option<Id> {
        let name = self.known.source.text_of(node);
        let id = self
            .known
            .named(name)
            .filter(|_| self.scope.local(name).is_none());
        id.filter(|id| self.known.data(*id).is_some())
    }
}

//
// Definitions: each is elaborated when something first names it, so that its group comes after those it uses. Naming
// one whose group is still open closes a cycle, which joins every group opened since into that one
//

/// The definitions that are known so far to reach each other, or one alone.
struct Group {
    members: Vec<Id>,
    reaches_itself: bool,
}

struct Elaborator<'s> {
    known: Known<'s>,
    /// The groups that a definition still being elaborated may join, the innermost last.
    open: Vec<Group>,
    groups: Vec<Vec<Id>>,
    scope: Scope<'s>,
    unknowns: Unknowns<'s>,
}

impl<'s> Elaborator<'s> {
    /// The definition of the name that this node is.
    fn global(&mut self, node: Node<'s>) -> Result<Id, Diagnostic> {
        let id = self.known.named(self.known.source.text_of(node)).unwrap();
        let is_member = |group: &Group| group.members.contains(&id);
        match self.open.iter().position(is_member) {
            Some(start) => self.join(start, node)?,
            None if self.known.definitions[id.0].is_none() => self.define(id)?,
            None => {}
        }
        Ok(id)
    }

    /// A group is complete when its first member is.
    fn define(&mut self, id: Id) -> Result<(), Diagnostic> {
        self.open.push(Group {
            members: vec![id],
            reaches_itself: false,
        });
        let outer_scope = mem::take(&mut self.scope);
        let outer_source = mem::replace(&mut self.known.source, self.known.bindings[id.0].source);
        let name = self.known.name_of(id);
        let is_extern = field(self.known.binding(id), "value").kind() == kind::EXTERN;
        let signature = self.known.signatures.get(name).cloned();
        let what = match (self.known.data(id), signature) {
            (Some(node), signature) => self.data(id, node, signature)?,
            (None, Some(signature)) if is_extern => self.host_function(id, signature)?,
            (None, Some(signature)) => self.function(id, signature)?,
            (None, None) => self.constant(id)?,
        };
        self.known.source = outer_source;
        self.scope = outer_scope;
        let Binding { source, node } = self.known.bindings[id.0];
        self.known.definitions[id.0] = Some(Definition {
            name: name.to_string(),
            place: source.place(field(node, "name")),
            what,
        });
        match self.open.pop_if(|group| group.members[0] == id) {
            Some(group) => self.complete(group),
            None => Ok(()),
        }
    }

    fn complete(&mut self, group: Group) -> Result<(), Diagnostic> {
        for id in group.members.iter().filter(|_| group.reaches_itself) {
            let signature = self.known.signatures.get(self.known.name_of(*id));
            if let Some(signature) = signature.cloned() {
                let found = match signature.form() {
                    Form::Run => Term::SomeRun(Box::new(signature.result)),
                    Form::Value => self.witness(*id, &signature)?,
                };
                let definition = self.known.definitions[id.0].as_mut();
                if let Some(What::Value { witness, .. }) = definition.map(|it| &mut it.what) {
                    *witness = Some(found);
                }
            }
        }
        self.groups.push(group.members);
        Ok(())
    }

    /// A value of the type that the function gives, under its parameters.
    fn witness(&mut self, id: Id, signature: &Signature<'s>) -> Result<Term, Diagnostic> {
        let outer = mem::take(&mut self.scope);
        self.enter(signature);
        let result = self.value_of(&signature.result);
        let found = self.known.witness(&result, &self.scope);
        self.scope = outer;
        found.ok_or_else(|| self.known.may_be_empty(id, &result))
    }

    /// Makes one group of the open ones from `start` on. Only functions that give values may reach themselves. A value
    /// of a struct or an enum that does would hold another, without end. So whatever a type is applied to, what it
    /// holds is found in a finite number of steps.
    fn join(&mut self, start: usize, node: Node) -> Result<(), Diagnostic> {
        let joined = self.open.drain(start..);
        let members: Vec<Id> = joined.flat_map(|group| group.members).collect();
        if members.iter().any(|id| self.known.data(*id).is_some()) {
            return Err(self.known.no_size(&members));
        }
        let needs_a_value =
            |id: &&Id| self.known.is_constant(**id) || self.known.gives_a_type(**id);
        if let Some(needed) = members.iter().find(needs_a_value) {
            return Err(self.known.cycle(node, *needed, &members));
        }
        self.open.push(Group {
            members,
            reaches_itself: true,
        });
        Ok(())
    }

    fn function(&mut self, id: Id, signature: Signature<'s>) -> Result<What, Diagnostic> {
        let body = field(field(self.known.binding(id), "value"), "body");
        self.enter(&signature);
        let result = self.value_of(&signature.result);
        let form = signature.form();
        let (body, _) = self.whole(|inner| inner.elaborate(body, Some(&result), form))?;
        Ok(What::Value {
            ty: signature.ty(),
            value: Term::Lambda(signature.taken(), Box::new(body)),
            witness: None,
        })
    }

    /// A value crosses to the host as its leaves, so its type is one whose leaves the host is told of. The host has
    /// nowhere to put the bytes of a text that it would give.
    fn host_function(&mut self, id: Id, signature: Signature<'s>) -> Result<What, Diagnostic> {
        let value = field(self.known.binding(id), "value");
        if let Some(stated) = self.known.binding(id).child_by_field_name("type") {
            return Err(self.known.source.not_yet(stated));
        }
        let ty = field(value, "type");
        let is_pure = matches!(signature.form(), Form::Value);
        let is_builtin = |ty: &Term| matches!(ty, Term::Builtin(_));
        let mut taken = signature.parameters.iter().map(|(_, ty)| ty);
        let gives_text = signature.result == Term::Builtin(Builtin::Text);
        if is_pure || gives_text || !taken.all(is_builtin) || !is_builtin(&signature.result) {
            return Err(self.known.source.not_yet(ty));
        }
        Ok(What::Extern {
            ty: signature.ty(),
            witness: Term::SomeRun(Box::new(signature.result)),
            module: self.known.source.text_in(field(value, "module"))?,
            name: self.known.source.text_in(field(value, "name"))?,
        })
    }

    fn constant(&mut self, id: Id) -> Result<What, Diagnostic> {
        let binding = self.known.binding(id);
        let stated = binding.child_by_field_name("type");
        let is_type = |stated| self.known.is_type_of_types(self.known.source, stated);
        let (value, ty) = match stated.is_some_and(is_type) {
            true => (self.ty(field(binding, "value"))?, Value::Type),
            false => self.whole(|inner| inner.bound_value(binding))?,
        };
        Ok(What::Value {
            ty: self.scope.read_back(&ty),
            value,
            witness: None,
        })
    }

    /// The value of `name := value;` or `name: Type := value;`, at the top of a file or in a block.
    fn bound_value(&mut self, binding: Node<'s>) -> Result<Typed, Diagnostic> {
        let stated = binding.child_by_field_name("type");
        let stated = stated.map(|ty| self.type_of_value(ty)).transpose()?;
        self.term(field(binding, "value"), stated.as_ref())
    }

    /// The value of a definition, with nothing left out of it.
    fn whole(
        &mut self,
        elaborate: impl FnOnce(&mut Self) -> Result<Typed, Diagnostic>,
    ) -> Result<Typed, Diagnostic> {
        let (mut term, ty) = self.settled(|inner| inner.under([], elaborate))?;
        self.unknowns.fill(&mut term);
        Ok((term, ty))
    }

    /// What a statement leaves out, the statement says.
    fn settled(
        &mut self,
        elaborate: impl FnOnce(&mut Self) -> Result<Typed, Diagnostic>,
    ) -> Result<Typed, Diagnostic> {
        let before = self.unknowns.count();
        let (term, ty) = elaborate(self)?;
        match self.unknowns.unsolved(before) {
            Some(unknown) => Err(self.known.unsolved(unknown)),
            None => Ok((term, self.unknowns.solved(&ty))),
        }
    }
}

//
// Steps: a call of a program is one, and so is any form with a step in it that binds variables of its own. In a value
// it is bound in front, and its result stands in its place. So the steps come out in the order written
//

/// These bind variables of their own, or may bind an operand, so what they bind stays inside them.
const BINDING_FORMS: [&str; 6] = [
    kind::IF,
    kind::MATCH,
    kind::BLOCK,
    kind::BINARY,
    kind::CONSTRUCTION,
    kind::RECORD,
];

impl<'s> Elaborator<'s> {
    /// Elaborates a term under these variables, with all that it binds in front of it.
    fn under(
        &mut self,
        variables: impl IntoIterator<Item = Variable<'s>>,
        elaborate: impl FnOnce(&mut Self) -> Result<Typed, Diagnostic>,
    ) -> Result<Typed, Diagnostic> {
        let outer = self.scope.enter(variables);
        let (body, ty) = elaborate(self)?;
        Ok((self.scope.leave(outer, body, &ty), ty))
    }

    /// The value as what the form asks for.
    fn give(&self, form: Form, value: Term, ty: &Value) -> Term {
        form.give(value, self.scope.read_back(ty))
    }

    fn elaborate(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        match form {
            Form::Value => self.term(node, expected),
            Form::Run => self.run(node, expected),
        }
    }

    /// The run that gives what this expression does. The type is its result's.
    fn run(&mut self, node: Node<'s>, expected: Option<&Value>) -> Result<Typed, Diagnostic> {
        let run = self.under([], |inner| {
            if BINDING_FORMS.contains(&node.kind()) {
                return inner.binding_form(node, expected, Form::Run);
            }
            if inner.known.is_step(node) {
                return inner.call(node, expected);
            }
            let (value, ty) = inner.term(node, expected)?;
            Ok((inner.give(Form::Run, value, &ty), ty))
        })?;
        Ok((run.0, self.expect(node, expected, &run.1)?))
    }
}

//
// Terms
//

impl<'s> Elaborator<'s> {
    fn infer(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        self.term(node, None)
    }

    fn check(&mut self, node: Node<'s>, expected: &Value) -> Result<Term, Diagnostic> {
        self.term(node, Some(expected)).map(|(term, _)| term)
    }

    /// What is expected goes down to the innermost expression that gives the value, so that a mismatch is reported
    /// there.
    fn term(&mut self, node: Node<'s>, expected: Option<&Value>) -> Result<Typed, Diagnostic> {
        let (term, ty) = match node.kind() {
            kind::INT => self.integer(node, self.known.source.text_of(node))?,
            kind::BOOL => (
                Term::Bool(self.known.source.text_of(node) == "true"),
                Value::Builtin(Builtin::Bool),
            ),
            kind::TEXT => (
                Term::Text(self.known.source.text_in(node)?),
                Value::Builtin(Builtin::Text),
            ),
            kind::NAME => self.name(node)?,
            kind::UNARY => self.unary(node)?,
            kind::CALL if self.known.is_step(node) => {
                let called = self.call(node, expected)?;
                self.scope.bind(None, Form::Run, called)
            }
            kind::CALL if self.known.has_step(node) => self.call(node, expected)?,
            kind::CALL => self.under([], |inner| inner.call(node, expected))?,
            kind::FIELD if self.data_at(field(node, "receiver")).is_some() => {
                let made = self.made(node, expected)?;
                self.construct(node, made, Form::Value)?
            }
            kind::FIELD => self.read(node)?,
            kind if BINDING_FORMS.contains(&kind) && self.known.has_step(node) => {
                let run = self.run(node, expected)?;
                self.scope.bind(None, Form::Run, run)
            }
            kind if BINDING_FORMS.contains(&kind) => {
                self.under([], |inner| inner.binding_form(node, expected, Form::Value))?
            }
            _ => return Err(self.known.source.not_yet(node)),
        };
        if ty == Value::Type && ![kind::NAME, kind::CALL].contains(&node.kind()) {
            return Err(self.known.source.not_yet(node));
        }
        Ok((term, self.expect(node, expected, &ty)?))
    }

    fn binding_form(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        match node.kind() {
            kind::IF => self.if_else(node, expected, form),
            kind::MATCH => self.match_on(node, expected, form),
            kind::BLOCK => self.block(node, expected, form),
            kind::BINARY => self.binary(node, form),
            kind::CONSTRUCTION => {
                let made = self.made(node, expected)?;
                self.construct(node, made, form)
            }
            kind::RECORD => {
                let ty = expected.ok_or_else(|| self.known.cannot_infer(node))?;
                let ty = self.unknowns.solved(ty);
                let _ = self.known.data_of(&ty, kind::STRUCT, node)?;
                self.construct(node, (ty, 0), form)
            }
            _ => unreachable!("these are the forms that bind"),
        }
    }

    /// The type, once it is made one with what is expected.
    fn expect(
        &mut self,
        node: Node,
        expected: Option<&Value>,
        ty: &Value,
    ) -> Result<Value, Diagnostic> {
        match expected {
            Some(expected) if !self.unknowns.unify(expected, ty) => {
                let expected = self.unknowns.solved(expected);
                Err(self.known.mismatch(node, &expected))
            }
            _ => Ok(self.unknowns.solved(ty)),
        }
    }

    fn integer(&self, node: Node, text: &str) -> Result<Typed, Diagnostic> {
        let ty = Value::Builtin(Builtin::I32);
        match text.parse::<i32>() {
            Ok(number) => Ok((Term::Number(number.into(), Builtin::I32), ty)),
            Err(_) => Err(self.known.mismatch(node, &ty)),
        }
    }

    fn name(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let name = self.known.source.text_of(node);
        match self.scope.local(name) {
            Some((_, Value::Builtin(Builtin::Io))) => {
                let message = format!("`{name}` is a handler, which is handed on unwritten");
                return Err(self.known.source.report("type-mismatch", node, message));
            }
            Some(local) => return Ok(local),
            None => {}
        }
        match (self.known.named(name), builtin_type(name)) {
            (Some(id), _) if function_type(self.known.binding(id)).is_some() => {
                Err(self.known.not_applied(node, id))
            }
            (Some(id), _) if self.known.data(id).is_some() => {
                Ok((Term::Global(self.global(node)?), Value::Type))
            }
            (Some(_), _) => {
                let id = self.global(node)?;
                let What::Value { ty, .. } = self.known.what(id) else {
                    unreachable!("a constant is a value")
                };
                Ok((Term::Global(id), evaluate(&self.known, ty, &bound(&[]))))
            }
            (None, Some(builtin)) => Ok((Term::Builtin(builtin), Value::Type)),
            (None, None) => Err(self.known.unknown_name(node)),
        }
    }

    /// The steps of an arm stay in it.
    fn arm(
        &mut self,
        variables: impl IntoIterator<Item = Variable<'s>>,
        body: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        self.under(variables, |inner| inner.elaborate(body, expected, form))
    }

    /// An arm is under the fact that the test came out its way.
    fn if_else(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        let subject = self.check(field(node, "condition"), &Value::Builtin(Builtin::Bool))?;
        let consequence = field(node, "consequence");
        let (yes, ty) = self.arm([None], consequence, expected, form)?;
        let alternative = field(node, "alternative");
        let (no, _) = self.arm([None], alternative, Some(&ty), form)?;
        let result = form.ty(self.scope.read_back(&ty));
        Ok((choice(subject, no, yes, result), ty))
    }

    /// Each statement binds its value in those after it. One that ends in a step gives its name to the step's result.
    fn block(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        for statement in fields(node, "statement") {
            let (name, value) = match statement.kind() {
                kind::LOCAL => {
                    let value = self.settled(|inner| inner.bound_value(statement))?;
                    (Some(field(statement, "name")), value)
                }
                kind::DISCARD => {
                    let value = field(statement, "value");
                    (None, self.settled(|inner| inner.infer(value))?)
                }
                _ => return Err(self.known.source.not_yet(statement)),
            };
            if value.1 == Value::Type {
                return Err(self.known.source.not_yet(field(statement, "value")));
            }
            let name = name.map(|name| self.known.source.text_of(name));
            match (value, self.scope.variables.last_mut()) {
                // An expression names no variable without a name, so this one is what a step gave.
                ((Term::Local(0), ty), Some(innermost @ None)) => {
                    *innermost = name.map(|name| (name, ty));
                }
                (value, _) => {
                    let _ = self.scope.bind(name, Form::Value, value);
                }
            }
        }
        match node.child_by_field_name("result") {
            Some(result) => self.elaborate(result, expected, form),
            None => {
                let unit = Value::Builtin(Builtin::Unit);
                Ok((self.give(form, Term::Unit, &unit), unit))
            }
        }
    }
}

/// A match on a `bool`, whose cases are `false` and `true`.
fn choice(subject: Term, no: Term, yes: Term, result: Term) -> Term {
    Term::Match {
        subject: Box::new(subject),
        of: Box::new(Term::Builtin(Builtin::Bool)),
        arms: vec![Some(no), Some(yes)],
        rest: None,
        result: Box::new(result),
    }
}

//
// Calls
//

impl<'s> Elaborator<'s> {
    /// What is written says a type, and so does what is expected of the call. The arguments say the rest, from left to
    /// right.
    fn call(&mut self, node: Node<'s>, expected: Option<&Value>) -> Result<Typed, Diagnostic> {
        let function = field(node, "function");
        let name = self.known.source.text_of(function);
        let signature = self.known.signatures.get(name).cloned();
        let Some(signature) = signature.filter(|_| self.scope.local(name).is_none()) else {
            return Err(match self.infer(function)? {
                (_, Value::Type) => self.known.takes_no_arguments(node, function),
                _ => self.known.source.not_yet(node),
            });
        };
        let io = Value::Builtin(Builtin::Io);
        let is_program = matches!(signature.form(), Form::Run);
        if is_program && self.scope.nearest(&io).is_none() {
            return Err(self.known.has_no_handler(function));
        }
        let parameters = &signature.parameters;
        let arguments = fields(field(node, "arguments"), "argument");
        let place = |number| {
            let mut packs = parameters.iter().map(|(parameter, _)| parameter.pack);
            packs.position(|pack| pack == Pack::Round(number))
        };
        let places: Vec<usize> = (0..).map_while(place).collect();
        let (wanted, count) = (places.len(), arguments.len());
        if count != wanted {
            let message = format!("the number of arguments of `{name}` is {wanted}, not {count}");
            return Err(self.known.source.report("argument-count", node, message));
        }
        let types = self.types(node, &signature, &arguments)?;
        let result = evaluate(&self.known, &signature.result, &bound_types(&types));
        let result = self.expect(node, expected, &result)?;
        let written = places.into_iter().zip(arguments);
        let written = written.filter(|(place, _)| types[*place].is_none());
        let written = written.map(|(place, argument)| {
            let before = bound_types(&types[..place]);
            let ty = evaluate(&self.known, &parameters[place].1, &before);
            (place, argument, ty)
        });
        let written: Vec<Written> = written.collect();
        let mut given = self.given(&written, false)?;
        let id = self.global(function)?;
        let arguments = parameters.iter().zip(&types).enumerate();
        let arguments = arguments.map(|(place, ((parameter, _), ty))| match (ty, parameter.pack) {
            (Some(ty), _) => self.scope.read_back(ty),
            (None, Pack::Handlers) => self.scope.nearest(&io).unwrap().term,
            (None, _) => self.scope.placed(given.remove(&place).unwrap()),
        });
        Ok((Term::Call(id, arguments.collect()), result))
    }

    /// The argument for each parameter that is a type: the one written, or an unknown.
    fn types(
        &mut self,
        call: Node<'s>,
        signature: &Signature<'s>,
        arguments: &[Node<'s>],
    ) -> Result<Vec<Option<Value>>, Diagnostic> {
        let parameters = signature.parameters.iter();
        let argument = |(it, ty): &(Parameter<'s>, Term)| match (ty, it.pack) {
            (Term::Type, Pack::Round(number)) => self.type_of_value(arguments[number]).map(Some),
            (Term::Type, _) => Ok(Some(self.unknowns.add(it.name, call))),
            _ => Ok(None),
        };
        parameters.map(argument).collect()
    }

    /// What a call or a construction is given, elaborated from left to right. A struct that does not say its type waits
    /// until the others have, if they must say it, and is still computed in its turn.
    fn given(
        &mut self,
        written: &[Written<'s>],
        binds_each: bool,
    ) -> Result<HashMap<usize, Operand>, Diagnostic> {
        let (mut given, mut waiting) = (HashMap::new(), Vec::new());
        for (index, (number, node, ty)) in written.iter().enumerate() {
            let ty = self.unknowns.solved(ty);
            let operand = if node.kind() == kind::RECORD && matches!(ty, Value::Unknown(_)) {
                let form = match self.known.has_step(*node) {
                    true => Form::Run,
                    false => Form::Value,
                };
                let reserved = self.scope.reserve(form, ty.clone());
                let operand = reserved.operand();
                waiting.push((reserved, *node, ty));
                operand
            } else {
                let may_bind =
                    |it: &Written| it.1.kind() == kind::RECORD || self.known.has_step(it.1);
                let goes_first = binds_each || written[index + 1..].iter().any(may_bind);
                let value = self.term(*node, Some(&ty))?;
                self.scope.operand(value, goes_first)
            };
            given.insert(*number, operand);
        }
        for (reserved, node, ty) in waiting {
            let taken = self.scope.go_back_to(&reserved);
            let (term, _) = self.elaborate(node, Some(&ty), reserved.form)?;
            self.scope.return_with(taken, term);
        }
        Ok(given)
    }
}

/// The variables of a call's arguments, of which only the types are known while compiling.
fn bound_types(arguments: &[Option<Value>]) -> impl Fn(usize) -> Value {
    |index| {
        let argument = arguments[arguments.len() - 1 - index].clone();
        argument.expect("a type names only types")
    }
}

/// The number of a parameter or a field, what is written for it, and its type.
type Written<'s> = (usize, Node<'s>, Value);

//
// Structs and enums. A struct has one case, of its own name, so both are declared and made as one thing
//

impl<'s> Elaborator<'s> {
    /// The parameters are the variables in scope for the fields' types.
    fn data(
        &mut self,
        id: Id,
        value: Node<'s>,
        signature: Option<Signature<'s>>,
    ) -> Result<What, Diagnostic> {
        let parameters = signature.as_ref().map_or(vec![], Signature::taken);
        signature.iter().for_each(|it| self.enter(it));
        let binding = self.known.binding(id);
        if let Some(stated) = binding.child_by_field_name("type") {
            return Err(self.known.source.not_yet(stated));
        }
        let written = match value.kind() {
            kind::STRUCT => vec![(field(binding, "name"), value)],
            _ => fields(value, "case")
                .into_iter()
                .map(|case| (field(case, "name"), case))
                .collect(),
        };
        let mut cases: Vec<Case> = Vec::new();
        for (node, case) in written {
            if let Some(stated) = case.child_by_field_name("type") {
                return Err(self.known.source.not_yet(stated));
            }
            let name = self.known.source.text_of(node).to_string();
            if cases.iter().any(|other| other.name == name) {
                return Err(self.known.source.duplicate(node));
            }
            let fields = self.declared_fields(case)?;
            cases.push(Case { name, fields });
        }
        Ok(What::Data { parameters, cases })
    }

    fn declared_fields(&mut self, case: Node<'s>) -> Result<Vec<Field>, Diagnostic> {
        let mut declared: Vec<Field> = Vec::new();
        for declaration in fields(case, "field") {
            if let Some(instance) = declaration.child_by_field_name("impl") {
                return Err(self.known.source.not_yet(instance));
            }
            let node = field(declaration, "name");
            let name = self.known.source.text_of(node).to_string();
            if declared.iter().any(|other| other.name == name) {
                return Err(self.known.source.duplicate(node));
            }
            let ty = self.ty(field(declaration, "type"))?;
            declared.push(Field { name, ty });
        }
        Ok(declared)
    }

    /// What a construction names, `Point` or `Shape.Circle`: a type, and the number of its case. What is expected says
    /// the type's arguments, or else the fields do.
    fn made(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
    ) -> Result<(Value, usize), Diagnostic> {
        let named = node.child_by_field_name("type").unwrap_or(node);
        let (of, wanted) = match named.child_by_field_name("receiver") {
            Some(receiver) => (receiver, kind::ENUM),
            None => (named, kind::STRUCT),
        };
        let Some(id) = self.data_at(of) else {
            let typed = self.infer(of)?;
            return Err(self.second_name(named, of, wanted, typed));
        };
        let unapplied = Value::Data(self.global(of)?, vec![]);
        let _ = self.known.data_of(&unapplied, wanted, of)?;
        let signature = self.known.signatures.get(self.known.name_of(id));
        let parameters = signature.iter().flat_map(|it| &it.parameters);
        let arguments = parameters.map(|(it, _)| self.unknowns.add(it.name, node));
        let ty = Value::Data(id, arguments.collect());
        let ty = self.expect(node, expected, &ty)?;
        let case = named.child_by_field_name("member");
        let case = case.map_or(Ok(0), |case| self.known.case(id, case))?;
        Ok((ty, case))
    }

    /// The type `of` is applied, or is a second name.
    fn second_name(&self, node: Node, of: Node, wanted: &str, (term, ty): Typed) -> Diagnostic {
        if ty != Value::Type {
            return self.known.mismatch(of, &Value::Type);
        }
        let named = self.value_of(&term);
        match self.known.data_of(&named, wanted, of) {
            Ok(id) => self.known.not_by_its_own_name(node, of, id),
            Err(other) => other,
        }
    }

    /// The values are computed in the order written: each is bound under those before it, and the case is made of
    /// the variables.
    fn construct(
        &mut self,
        node: Node<'s>,
        (ty, case): (Value, usize),
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        let mut written: Vec<Written> = Vec::new();
        for init in fields(node, "field") {
            let name = field(init, "name");
            let (number, field_type) = self.known.member(&ty, case, name)?;
            if written.iter().any(|(other, ..)| *other == number) {
                return Err(self.known.source.duplicate(name));
            }
            written.push((number, field(init, "value"), field_type));
        }
        let mut given = self.given(&written, true)?;
        let (id, _) = ty.data();
        let mut variables = Vec::new();
        for (number, Field { name, .. }) in self.known.cases(id)[case].fields.iter().enumerate() {
            let Some(value) = given.remove(&number) else {
                let message = format!(
                    "`{}` needs its field `{name}`",
                    self.known.name_of_case(id, case)
                );
                return Err(self.known.source.report("missing-field", node, message));
            };
            variables.push(self.scope.placed(value));
        }
        let made = Term::Make(Box::new(self.scope.read_back(&ty)), case, variables);
        Ok((self.give(form, made, &ty), ty))
    }

    fn read(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let receiver = field(node, "receiver");
        let (subject, ty) = self.infer(receiver)?;
        if ty == Value::Type {
            return Err(self.second_name(node, receiver, kind::ENUM, (subject, ty)));
        }
        let id = self.known.data_of(&ty, kind::STRUCT, receiver)?;
        let (number, ty) = self.known.member(&ty, 0, field(node, "member"))?;
        Ok((Term::Field(id, Box::new(subject), number), ty))
    }
}

//
// `match`: each arm is laid against the cases that the arms before it leave
//

impl<'s> Elaborator<'s> {
    fn match_on(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        let matched = field(node, "subject");
        let (subject, of) = self.infer(matched)?;
        let id = self.known.data_of(&of, kind::ENUM, matched)?;
        let mut arms: Vec<Option<Term>> = vec![None; self.known.cases(id).len()];
        let mut rest = None;
        let mut result = expected.cloned();
        for arm in fields(node, "arm") {
            let pattern = field(arm, "pattern");
            let case = match pattern.kind() {
                kind::REST => None,
                _ => Some(self.case_of_pattern(pattern, &of)?),
            };
            let is_taken = |arm: &Option<Term>| rest.is_some() || arm.is_some();
            if case.map_or(arms.iter().all(is_taken), |case| is_taken(&arms[case])) {
                let message = "the arms before this one take all that it would".to_string();
                return Err(self
                    .known
                    .source
                    .report("unreachable-arm", pattern, message));
            }
            let variables = match case {
                Some(case) => self.variables(pattern, &of, case)?,
                None => Vec::new(),
            };
            let body = field(arm, "body");
            let (body, ty) = self.arm(variables, body, result.as_ref(), form)?;
            result = Some(ty);
            match case {
                Some(case) => arms[case] = Some(body),
                None => rest = Some(Box::new(body)),
            }
        }
        if rest.is_none() && arms.contains(&None) {
            return Err(self.known.missing_arm(node, id, &arms));
        }
        let result = result.ok_or_else(|| self.known.cannot_infer(node))?;
        let matched = Term::Match {
            subject: Box::new(subject),
            of: Box::new(self.scope.read_back(&of)),
            arms,
            rest,
            result: Box::new(form.ty(self.scope.read_back(&result))),
        };
        Ok((matched, result))
    }

    fn case_of_pattern(&mut self, pattern: Node<'s>, subject: &Value) -> Result<usize, Diagnostic> {
        let path = field(pattern, "case");
        let mut cursor = path.walk();
        let names = path.named_children(&mut cursor);
        // A comment is a named child too.
        let names: Vec<Node> = names.filter(|child| !child.is_extra()).collect();
        let [of, case] = names[..] else {
            return Err(self.known.source.not_yet(path));
        };
        let (id, _) = subject.data();
        match self.data_at(of) {
            Some(named) if named == id => self.known.case(id, case),
            Some(_) => Err(self.known.mismatch(path, subject)),
            None => {
                let typed = self.name(of)?;
                Err(self.second_name(path, of, kind::ENUM, typed))
            }
        }
    }

    /// A variable for each field of the case. One that the pattern leaves out has no name.
    fn variables(
        &self,
        pattern: Node<'s>,
        of: &Value,
        case: usize,
    ) -> Result<Vec<Variable<'s>>, Diagnostic> {
        let mut variables = vec![None; self.known.cases(of.data().0)[case].fields.len()];
        for taken in fields(pattern, "field") {
            let name = field(taken, "name");
            let (number, ty) = self.known.member(of, case, name)?;
            if variables[number].is_some() {
                return Err(self.known.source.duplicate(name));
            }
            let variable = taken.child_by_field_name("binding").unwrap_or(name);
            let text = self.known.source.text_of(variable);
            if variables.iter().flatten().any(|(other, _)| *other == text) {
                return Err(self.known.source.duplicate(variable));
            }
            variables[number] = Some((text, ty));
        }
        Ok(variables)
    }
}

//
// Operators
//

impl<'s> Elaborator<'s> {
    fn unary(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let operator = self.known.source.text_of(field(node, "operator"));
        let operand = field(node, "operand");
        match (operator, operand.kind()) {
            ("-", kind::INT) => {
                self.integer(node, &format!("-{}", self.known.source.text_of(operand)))
            }
            _ => self.operate(node, operator, &[operand]),
        }
    }

    fn binary(&mut self, node: Node<'s>, form: Form) -> Result<Typed, Diagnostic> {
        let (left, right) = (field(node, "left"), field(node, "right"));
        let (value, ty) = match self.known.source.text_of(field(node, "operator")) {
            "and" => return self.connect(false, left, right, form),
            "or" => return self.connect(true, left, right, form),
            "!=" => {
                let (equal, _) = self.operate(node, "==", &[left, right])?;
                let (not, ty) = operator("!", 1, Builtin::Bool).unwrap();
                (Term::Operate(not, vec![equal]), Value::Builtin(ty))
            }
            operator => self.operate(node, operator, &[left, right])?,
        };
        Ok((self.give(form, value, &ty), ty))
    }

    /// `and` is settled by a left side that is `false`, and `or` by one that is `true`.
    fn connect(
        &mut self,
        settling: bool,
        left: Node<'s>,
        right: Node<'s>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        let bool = Value::Builtin(Builtin::Bool);
        let subject = self.check(left, &bool)?;
        let (right, _) = self.arm([None], right, Some(&bool), form)?;
        let settled = self.give(form, Term::Bool(settling), &bool);
        let (no, yes) = match settling {
            false => (settled, right),
            true => (right, settled),
        };
        let result = form.ty(self.scope.read_back(&bool));
        Ok((choice(subject, no, yes, result), bool))
    }

    /// The first operand's type says which row of `primitives` the operator is, and so what the others must be. `a > b`
    /// is `b < a`, with `a` still computed first.
    fn operate(
        &mut self,
        node: Node<'s>,
        symbol: &str,
        operands: &[Node<'s>],
    ) -> Result<Typed, Diagnostic> {
        let (symbol, is_reversed) = match symbol {
            ">" => ("<", true),
            ">=" => ("<=", true),
            symbol => (symbol, false),
        };
        let goes_first = is_reversed || operands[1..].iter().any(|it| self.known.has_step(*it));
        let first = self.infer(operands[0])?;
        let operand_type = first.1.clone();
        let first = self.scope.operand(first, goes_first);
        let builtin = match operand_type {
            Value::Builtin(builtin) if builtin != Builtin::Text => builtin,
            Value::Unknown(_) => return Err(self.known.cannot_infer(operands[0])),
            _ => return Err(self.known.source.not_yet(node)),
        };
        let Some((operator, ty)) = operator(symbol, operands.len(), builtin) else {
            let symbol = self.known.source.text_of(field(node, "operator"));
            let message = format!(
                "`{symbol}` does not take `{}`",
                type_name(&self.known, &operand_type)
            );
            return Err(self
                .known
                .source
                .report("type-mismatch", operands[0], message));
        };
        let mut given = Vec::new();
        for operand in &operands[1..] {
            given.push(self.check(*operand, &operand_type)?);
        }
        given.insert(
            if is_reversed { given.len() } else { 0 },
            self.scope.placed(first),
        );
        Ok((Term::Operate(operator, given), Value::Builtin(ty)))
    }
}

/// The row for a symbol that takes this many operands of this type, and the type of its result.
fn operator(symbol: &str, count: usize, operand: Builtin) -> Option<(Operator, Builtin)> {
    let index = PRIMITIVES
        .iter()
        .position(|row| row.operator == symbol && row.operands == vec![operand; count])?;
    Some((Operator(index), PRIMITIVES[index].result))
}
