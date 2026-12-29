use std::mem;
use std::path::Path;

use tree_sitter::Node;

use crate::core::{
    Builtin, Case, Definition, Definitions, Field, Id, Operator, Program, Term, What,
};
use crate::eval::{evaluate, read_back};
use crate::known::{Binding, Known, Signature, builtin_type, function_type};
use crate::primitives::PRIMITIVES;
use crate::report::Diagnostic;
use crate::scope::{Form, Operand, Scope, Typed, Variable};
use crate::syntax::{self, Source, field, fields, kind};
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

    /// The names of the packs are in scope for the result.
    fn signature(&mut self, function: Node<'s>) -> Result<Signature<'s>, Diagnostic> {
        let [round, handlers, inferred] =
            ["round", "handlers", "inferred"].map(|pack| function.child_by_field_name(pack));
        let is_named = ![kind::FUNCTION, kind::FN].contains(&function.kind());
        let result = field(function, "result");
        let gives_a_type = self.known.is_type_of_types(self.known.source, result);
        let unsupported = inferred.or(handlers.filter(|_| gives_a_type));
        if let Some(unsupported) = unsupported.or(is_named.then_some(function)) {
            return Err(self.known.source.not_yet(unsupported));
        }
        let type_of = match gives_a_type {
            true => Self::type_of_types,
            false => Self::type_of_value,
        };
        self.pack(round, type_of)?;
        let count = self.scope.variables.len();
        self.pack(handlers, Self::handler_type)?;
        let result = type_of(self, result)?;
        let mut parameters: Vec<_> = mem::take(&mut self.scope.variables)
            .into_iter()
            .flatten()
            .collect();
        Ok(Signature {
            handlers: parameters.split_off(count),
            parameters,
            result,
        })
    }

    /// Adds the variables of a pack to the scope.
    fn pack(
        &mut self,
        pack: Option<Node<'s>>,
        type_of: fn(&mut Self, Node<'s>) -> Result<Value, Diagnostic>,
    ) -> Result<(), Diagnostic> {
        for parameter in pack.map_or(vec![], |pack| fields(pack, "param")) {
            let Some(ty) = parameter.child_by_field_name("type") else {
                return Err(self.known.source.not_yet(parameter));
            };
            let ty = type_of(self, ty)?;
            let node = parameter.child_by_field_name("name");
            let name = node.map_or("_", |name| self.known.source.text_of(name));
            if let Some(node) = node.filter(|_| name != "_" && self.scope.local(name).is_some()) {
                return Err(self.known.source.duplicate(node));
            }
            self.scope.variables.push(Some((name, ty)));
        }
        Ok(())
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

    /// The type of what stands for a type or gives one.
    fn type_of_types(&mut self, node: Node<'s>) -> Result<Value, Diagnostic> {
        if self.known.is_type_of_types(self.known.source, node) {
            return Ok(Value::Type);
        }
        let _ = self.ty(node)?;
        Err(self.known.source.not_yet(node))
    }

    /// The type that this node says, of a parameter, a result or a local.
    fn type_of_value(&mut self, node: Node<'s>) -> Result<Value, Diagnostic> {
        let ty = self.ty(node)?;
        Ok(evaluate(&self.known, &ty, &[]))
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
        self.known.definitions[id.0] = Some(Definition {
            name: name.to_string(),
            what,
        });
        match self.open.pop_if(|group| group.members[0] == id) {
            Some(group) => self.complete(group),
            None => Ok(()),
        }
    }

    fn complete(&mut self, group: Group) -> Result<(), Diagnostic> {
        for id in group.members.iter().filter(|_| group.reaches_itself) {
            if let Some(signature) = self.known.signatures.get(self.known.name_of(*id)) {
                let given = &signature.result;
                let found = match signature.form() {
                    Form::Run => Some(Term::SomeRun(Box::new(read_back(given)))),
                    Form::Value => self.known.witness(given),
                };
                let found = found.ok_or_else(|| self.known.may_be_empty(*id, given))?;
                let definition = self.known.definitions[id.0].as_mut();
                if let Some(What::Value { witness, .. }) = definition.map(|it| &mut it.what) {
                    *witness = Some(found);
                }
            }
        }
        self.groups.push(group.members);
        Ok(())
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
        let result = Some(&signature.result);
        let variables = signature.parameters.iter().chain(&signature.handlers);
        self.scope.variables = variables.cloned().map(Some).collect();
        let (body, _) = self.elaborate(body, result, signature.form())?;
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
        let mut parameters = signature.parameters.iter();
        let takes_data = parameters.any(|(_, ty)| matches!(ty, Value::Data(..)));
        let is_pure = signature.handlers.is_empty();
        let gives_leaves = matches!(
            signature.result,
            Value::Data(..) | Value::Builtin(Builtin::Text)
        );
        if is_pure || takes_data || gives_leaves {
            return Err(self.known.source.not_yet(ty));
        }
        Ok(What::Extern {
            ty: signature.ty(),
            witness: Term::SomeRun(Box::new(read_back(&signature.result))),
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
            false => self.bound_value(binding)?,
        };
        Ok(What::Value {
            ty: read_back(&ty),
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
                return inner.call(node);
            }
            let (value, ty) = inner.term(node, expected)?;
            Ok((Form::Run.give(value, &ty), ty))
        })?;
        self.expect(node, expected, run)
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
        let typed = match node.kind() {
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
            kind::CALL => {
                let called = self.call(node)?;
                match self.known.is_step(node) {
                    true => self.scope.bind(None, Form::Run, called),
                    false => called,
                }
            }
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
        if typed.1 == Value::Type && ![kind::NAME, kind::CALL].contains(&node.kind()) {
            return Err(self.known.source.not_yet(node));
        }
        self.expect(node, expected, typed)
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
                let _ = self.known.data_of(ty, kind::STRUCT, node)?;
                self.construct(node, (ty.clone(), 0), form)
            }
            _ => unreachable!("these are the forms that bind"),
        }
    }

    fn expect(
        &self,
        node: Node,
        expected: Option<&Value>,
        (term, ty): Typed,
    ) -> Result<Typed, Diagnostic> {
        match expected {
            Some(expected) if *expected != ty => Err(self.known.mismatch(node, expected)),
            _ => Ok((term, ty)),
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
                Ok((Term::Global(id), evaluate(&self.known, ty, &[])))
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
        Ok((choice(subject, no, yes, form.ty(&ty)), ty))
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
                kind::LOCAL => (Some(field(statement, "name")), self.bound_value(statement)?),
                kind::DISCARD => (None, self.infer(field(statement, "value"))?),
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
                Ok((form.give(Term::Unit, &unit), unit))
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
    fn call(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let function = field(node, "function");
        let name = self.known.source.text_of(function);
        let signature = self.known.signatures.get(name).cloned();
        let Some(signature) = signature.filter(|_| self.scope.local(name).is_none()) else {
            return Err(match self.infer(function)? {
                (_, Value::Type) => self.known.takes_no_arguments(node, function),
                _ => self.known.source.not_yet(node),
            });
        };
        let handlers = signature.handlers.iter();
        let handlers = handlers.map(|(_, ty)| {
            self.scope
                .handler(ty)
                .ok_or_else(|| self.known.has_no_handler(function))
        });
        let handlers = handlers.collect::<Result<Vec<Operand>, _>>()?;
        let arguments = fields(field(node, "arguments"), "argument");
        let (wanted, written) = (signature.parameters.len(), arguments.len());
        if written != wanted {
            let message = format!("the number of arguments of `{name}` is {wanted}, not {written}");
            return Err(self.known.source.report("argument-count", node, message));
        }
        let mut given = Vec::new();
        for (number, (_, ty)) in signature.parameters.iter().enumerate() {
            let goes_first = arguments[number + 1..]
                .iter()
                .any(|it| self.known.has_step(*it));
            let argument = self.term(arguments[number], Some(ty))?;
            given.push(self.scope.operand(argument, goes_first));
        }
        let given = given
            .into_iter()
            .chain(handlers)
            .map(|it| self.scope.placed(it));
        let given = given.collect();
        let id = self.global(function)?;
        Ok((Term::Call(id, given), signature.result))
    }
}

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
        let variables = signature.into_iter().flat_map(|it| it.parameters);
        self.scope.variables = variables.map(Some).collect();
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

    /// What a construction names, `Point` or `Shape.Circle`: a type, and the number of its case. The type's arguments
    /// are those of the type expected.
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
        let ty = match expected {
            _ if !self.known.gives_a_type(id) => unapplied,
            Some(ty @ Value::Data(other, _)) if *other == id => ty.clone(),
            Some(expected) => return Err(self.known.mismatch(node, expected)),
            None => return Err(self.known.cannot_infer(node)),
        };
        let case = named.child_by_field_name("member");
        let case = case.map_or(Ok(0), |case| self.known.case(id, case))?;
        Ok((ty, case))
    }

    /// The type `of` is applied, or is a second name.
    fn second_name(&self, node: Node, of: Node, wanted: &str, (term, ty): Typed) -> Diagnostic {
        if ty != Value::Type {
            return self.known.mismatch(of, &Value::Type);
        }
        let named = evaluate(&self.known, &term, &[]);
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
        let mut given: Vec<(usize, Operand)> = Vec::new();
        for init in fields(node, "field") {
            let name = field(init, "name");
            let (number, field_type) = self.known.member(&ty, case, name)?;
            if given.iter().any(|(other, ..)| *other == number) {
                return Err(self.known.source.duplicate(name));
            }
            let value = self.term(field(init, "value"), Some(&field_type))?;
            given.push((number, self.scope.operand(value, true)));
        }
        let (id, _) = ty.data();
        let mut variables = Vec::new();
        for (number, Field { name, .. }) in self.known.cases(id)[case].fields.iter().enumerate() {
            let Some(index) = given.iter().position(|(other, _)| *other == number) else {
                let message = format!(
                    "`{}` needs its field `{name}`",
                    self.known.name_of_case(id, case)
                );
                return Err(self.known.source.report("missing-field", node, message));
            };
            variables.push(self.scope.placed(given.swap_remove(index).1));
        }
        let made = Term::Make(Box::new(read_back(&ty)), case, variables);
        Ok((form.give(made, &ty), ty))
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
            of: Box::new(read_back(&of)),
            arms,
            rest,
            result: Box::new(form.ty(&result)),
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
        Ok((form.give(value, &ty), ty))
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
        let settled = form.give(Term::Bool(settling), &bool);
        let (no, yes) = match settling {
            false => (settled, right),
            true => (right, settled),
        };
        Ok((choice(subject, no, yes, form.ty(&bool)), bool))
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
        let first = self.scope.operand(first, goes_first);
        let operand_type = first.ty.clone();
        let builtin = match operand_type {
            Value::Builtin(builtin) if builtin != Builtin::Text => builtin,
            _ => return Err(self.known.source.not_yet(node)),
        };
        let Some((operator, ty)) = operator(symbol, operands.len(), builtin) else {
            let written = self.known.source.text_of(field(node, "operator"));
            let message = format!(
                "`{written}` does not take `{}`",
                self.known.name_of_type(&operand_type)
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
