use std::cell::Cell;
use std::collections::HashMap;
use std::mem;

use tree_sitter::Node;

use crate::core::{Builtin, Case, Definition, Definitions, Field, Id, Recursion, Term, What};
use crate::eval::{Extent, evaluate, fields as field_types, read_back_each, work_out};
use crate::fill::Elaborator;
use crate::known::{Binding, Group, builtin_type, function_type};
use crate::primitives::PRIMITIVES;
use crate::recursion::on_a_part;
use crate::report::Diagnostic;
use crate::scope::{Form, Operand, Typed, Variable};
use crate::signature::{Signature, bound_types};
use crate::syntax::{field, fields, kind, path, unparenthesised};
use crate::value::Value;

//
// Definitions: each is elaborated when something first names it, so that its group comes after those it uses. Naming
// one whose group is still open closes a cycle, which joins every group opened since into that one
//

impl<'s> Elaborator<'s> {
    /// A group is complete when its first member is.
    pub fn define(&mut self, id: Id) -> Result<(), Diagnostic> {
        self.known.open.push(Group {
            members: vec![id],
            reaches_itself: false,
        });
        let what = self.apart(id, |inner| inner.what(id))?;
        self.add(id, what);
        match self.known.open.pop_if(|group| group.members[0] == id) {
            Some(group) => self.complete(group),
            None => Ok(()),
        }
    }

    fn add(&mut self, id: Id, what: What) {
        let Binding { source, node } = self.known.bindings[id.0];
        self.known.definitions[id.0] = Some(Definition {
            module: source.module.clone(),
            name: source.text_of(field(node, "name")).to_string(),
            place: source.place(field(node, "name")),
            what,
        });
    }

    /// Elaborates what is a definition's, in its own file and with nothing in scope.
    fn apart<T>(
        &mut self,
        id: Id,
        elaborate: impl FnOnce(&mut Self) -> Result<T, Diagnostic>,
    ) -> Result<T, Diagnostic> {
        let outer_scope = mem::take(&mut self.scope);
        let outer_source = mem::replace(&mut self.known.source, self.known.bindings[id.0].source);
        let elaborated = elaborate(self)?;
        self.known.source = outer_source;
        self.scope = outer_scope;
        Ok(elaborated)
    }

    fn what(&mut self, id: Id) -> Result<What, Diagnostic> {
        let signature = self.whole_signature(id)?;
        match (self.known.data(id), signature) {
            (Some(node), signature) => self.data(id, node, signature),
            (None, Some(signature)) if self.known.is_impl(id) => self.instance_of(id, signature),
            (None, Some(signature)) => self.function(id, signature),
            (None, None) => self.constant(id),
        }
    }

    /// Leaves the parameters in scope. The facts that a function or an `impl` asks for, and the one that a lemma gives, are
    /// read here. What they reach may not reach this definition, since its type is not known before.
    fn whole_signature(&mut self, id: Id) -> Result<Option<Signature<'s>>, Diagnostic> {
        let Some(mut signature) = self.known.signature(id).cloned() else {
            return Ok(None);
        };
        for (parameter, stated) in &mut signature.parameters {
            if let Term::Same(_) = stated {
                *stated = self.fact(parameter.ty)?;
            }
            self.enter_parameter(parameter, stated);
        }
        if let Term::Same(_) = signature.result {
            let function = function_type(self.known.binding(id)).unwrap();
            signature.result = self.fact(field(function, "result"))?;
        }
        self.known.signatures[id.0] = Some(signature.clone());
        Ok(Some(signature))
    }

    fn complete(&mut self, group: Group) -> Result<(), Diagnostic> {
        for id in group.members.iter().filter(|_| group.reaches_itself) {
            let signature = self.known.signature(*id);
            if let Some(data) = self.known.data(*id) {
                let first = self.known.signature(group.members[0]);
                let [count, first] = [signature, first].map(|it| it.map(|it| it.parameters.len()));
                if count != first {
                    return self.apart(*id, |it| Err(it.known.unlike_parameters(*id, &group)));
                }
                match self.known.is_class(*id) {
                    true => return Err(self.known.bindings[id.0].source.not_yet(data)),
                    false => continue,
                }
            }
            if let Some(signature) = signature.cloned() {
                let found = match signature.form() {
                    Form::Run => Recursion::Unknown(Term::SomeRun(Box::new(signature.result))),
                    Form::Value => match on_a_part(&self.known, &group.members) {
                        Some(place) => Recursion::OnAPart(place),
                        None => Recursion::Unknown(
                            self.apart(*id, |inner| inner.witness(*id, &signature))?,
                        ),
                    },
                };
                let definition = self.known.definitions[id.0].as_mut();
                if let Some(What::Value { recursion, .. }) = definition.map(|it| &mut it.what) {
                    *recursion = Some(found);
                }
            }
        }
        self.groups.push(group.members);
        Ok(())
    }

    fn function(&mut self, id: Id, signature: Signature<'s>) -> Result<What, Diagnostic> {
        let body = field(self.known.value(id), "body");
        if self.is_extern(body) {
            return self.supplied(body, signature);
        }
        let result = self.stated(body, &signature.result)?;
        let form = signature.form();
        let (body, _) = self.whole(|inner| inner.elaborate(body, Some(&result), form))?;
        Ok(What::Value {
            ty: signature.ty(),
            value: Term::Lambda(signature.taken(), Box::new(body)),
            recursion: None,
        })
    }

    /// An `impl` is where an instance is made. One that only names another is that one.
    fn instance_of(&mut self, id: Id, signature: Signature<'s>) -> Result<What, Diagnostic> {
        let value = self.known.value(id);
        let class = self.value_of(&signature.result);
        let (made, _) = self.whole(|inner| match value.kind() {
            kind::RECORD | kind::CONSTRUCTION => {
                inner.binding_form(value, Some(&class), Form::Value)
            }
            _ => inner.term(value, Some(&class)),
        })?;
        Ok(What::Value {
            ty: signature.ty(),
            value: Term::Lambda(signature.taken(), Box::new(made)),
            recursion: None,
        })
    }

    /// Whether this body calls `extern`, which stands for a function that is made elsewhere.
    fn is_extern(&self, body: Node) -> bool {
        let called = body.child_by_field_name("function");
        called.is_some_and(|it| {
            let is_free = self.known.is_free(self.known.source, "extern") && !self.is_local(it);
            is_free && self.known.source.text_of(it) == "extern"
        })
    }

    /// What the compiler supplies is an extern of `"volute"`, in one of its own modules.
    fn supplied(&mut self, node: Node<'s>, signature: Signature<'s>) -> Result<What, Diagnostic> {
        let [module, name] = self.place_of_extern(node)?;
        if module != "volute" {
            return self.host_function(node, signature, [module, name]);
        }
        if !self.known.source.supplied {
            let message = "only the compiler's own modules name what it supplies".to_string();
            return Err(self.known.source.report("reserved-module", node, message));
        }
        let row = PRIMITIVES.iter().position(|row| row.name == name);
        Ok(What::Primitive {
            ty: signature.ty(),
            row: row.expect("the compiler names only rows that are there"),
        })
    }

    /// The module of an extern and its name there: the prelude's `Extern`, as it is worked out from what the call says.
    fn place_of_extern(&mut self, call: Node<'s>) -> Result<[String; 2], Diagnostic> {
        let arguments = fields(field(call, "arguments"), "argument");
        let function = field(call, "function");
        self.known
            .count("argument-count", call, function, 1, arguments.len())?;
        self.has_no_effect(arguments[0], "call of `extern`")?;
        let id = self.known.in_the_prelude("Extern");
        self.reach(id, call)?;
        let ty = Value::Data(id, vec![]);
        let (given, _) = self.whole(|inner| inner.term(arguments[0], Some(&ty)))?;
        let given = work_out(&self.known, Extent::Open, &Cell::new(0), |by| {
            by.value(&given, &|index| self.scope.variable(index))
        });
        if let Some(Value::Make(_, _, parts)) = given
            && let [Value::Text(module), Value::Text(name)] = &parts[..]
        {
            return Ok([module, name].map(|it| it.to_string()));
        }
        let message = "the compiler cannot work out the module and the name of this".to_string();
        Err(self
            .known
            .source
            .report("unknown-extern", arguments[0], message))
    }

    /// A value crosses to the host as its leaves, so its type is one whose leaves the host is told of. The host has
    /// nowhere to put the bytes of a text that it would give.
    fn host_function(
        &mut self,
        node: Node<'s>,
        signature: Signature<'s>,
        [module, name]: [String; 2],
    ) -> Result<What, Diagnostic> {
        let is_pure = matches!(signature.form(), Form::Value);
        let is_builtin = |ty: &Term| matches!(ty, Term::Builtin(_));
        let mut taken = signature.parameters.iter().map(|(_, ty)| ty);
        let gives_text = signature.result == Term::Builtin(Builtin::Text);
        if is_pure || gives_text || !taken.all(is_builtin) || !is_builtin(&signature.result) {
            return Err(self.known.source.not_yet(node));
        }
        Ok(What::Extern {
            ty: signature.ty(),
            witness: Term::SomeRun(Box::new(signature.result)),
            module,
            name,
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
            recursion: None,
        })
    }

    /// The value of `name := value;` or `name: Type := value;`, at the top of a file or in a block. The type may be a
    /// fact, and the value is then its proof.
    fn bound_value(&mut self, binding: Node<'s>) -> Result<Typed, Diagnostic> {
        let value = field(binding, "value");
        let stated = match binding.child_by_field_name("type") {
            Some(ty) if self.known.says_a_type(ty, &self.scope) => Some(self.type_of_value(ty)?),
            Some(ty) => {
                self.has_no_effect(value, "proof")?;
                let fact = self.fact(ty)?;
                Some(self.stated(ty, &fact)?)
            }
            None => None,
        };
        self.term(value, stated.as_ref())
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
}

//
// Types
//

impl<'s> Elaborator<'s> {
    /// The type that this node says, of a value of the running program.
    pub fn type_of_value(&mut self, node: Node<'s>) -> Result<Value, Diagnostic> {
        let ty = self.ty(node)?;
        let ty = self.value_of(&ty);
        self.known.runs(node, &ty)?;
        Ok(ty)
    }

    /// A type as it is written. What it names is defined before anything that names it.
    pub fn ty(&mut self, node: Node<'s>) -> Result<Term, Diagnostic> {
        self.has_no_effect(node, "type")?;
        self.check(node, &Value::Type)
    }

    /// The fact that `a = b`, or that this `bool` is `true`.
    fn fact(&mut self, node: Node<'s>) -> Result<Term, Diagnostic> {
        self.has_no_effect(node, "fact")?;
        let node = unparenthesised(node);
        let is_sameness = node.kind() == kind::BINARY
            && self.known.source.text_of(field(node, "operator")) == "=";
        let (fact, _) = self.whole(|inner| {
            let fact = match is_sameness {
                true => {
                    let ty = inner.unknowns.add("the type", node);
                    let one = inner.check(field(node, "left"), &ty)?;
                    let other = inner.check(field(node, "right"), &ty)?;
                    Term::Same(Box::new([inner.scope.read_back(&ty), one, other]))
                }
                false => {
                    let bool = Value::Builtin(Builtin::Bool);
                    Term::came(inner.check(node, &bool)?, true)
                }
            };
            Ok((fact, Value::Fact))
        })?;
        Ok(fact)
    }

    pub fn has_no_effect(&self, node: Node<'s>, what: &str) -> Result<(), Diagnostic> {
        if self.known.has_step(node) || self.names_a_handler(node) {
            let message = format!("a {what} mentions no handler and no call that needs one");
            return Err(self.known.source.report("effect-in-type", node, message));
        }
        Ok(())
    }

    fn names_a_handler(&self, node: Node<'s>) -> bool {
        let is_handler = |(_, ty)| ty == Value::Builtin(Builtin::Io);
        let local = self.scope.local(self.known.source.text_of(node));
        let local = local.filter(|_| node.kind() == kind::NAME);
        let mut parts = node.walk();
        local.is_some_and(is_handler)
            || node.children(&mut parts).any(|it| self.names_a_handler(it))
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
    fn elaborate(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        match form {
            Form::Value => self.ending(node, expected),
            Form::Run => self.run(node, expected),
        }
    }

    /// What an arm or a block ends in. The fact that this shows is stated outside of them, since a lemma's call may say
    /// something of a variable of their own.
    fn ending(&mut self, node: Node<'s>, expected: Option<&Value>) -> Result<Typed, Diagnostic> {
        match (expected, self.term(node, expected)?) {
            (None, (_, Value::Same(_))) => Err(self.known.unstated(node)),
            (_, ending) => Ok(ending),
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
            let (value, ty) = inner.ending(node, expected)?;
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
        let node = unparenthesised(node);
        if let Some(goal @ Value::Same(_)) = expected {
            return self.show(node, goal);
        }
        let is_known_there = self.is_known_there(node, expected);
        let (term, ty) = match node.kind() {
            // It says a fact, which no value has in it yet.
            kind::UNARY | kind::BINARY if expected == Some(&Value::Type) => {
                return Err(self.known.source.not_yet(node));
            }
            kind::INT => self.integer(node, self.known.source.text_of(node))?,
            kind::BOOL => (
                Term::Bool(self.known.source.text_of(node) == "true"),
                Value::Builtin(Builtin::Bool),
            ),
            kind::TEXT => (
                Term::Text(self.known.source.text_in(node)?),
                Value::Builtin(Builtin::Text),
            ),
            _ if self.is_name(node) => self.name(node, &path(node), expected)?,
            kind::FN => (self.function_type(node)?, Value::Type),
            kind::FIELD_FUNCTION => self.function_field(node, expected)?,
            kind::UNARY => self.unary(node, expected)?,
            kind::CALL if self.known.is_step(node) => {
                let called = self.call(node, expected)?;
                self.scope.bind(None, Form::Run, called)
            }
            kind::CALL if self.known.has_step(node) => self.call(node, expected)?,
            kind::CALL => self.under([], |inner| inner.call(node, expected))?,
            kind::FIELD if self.data_at(&path(field(node, "receiver"))).is_some() => {
                let made = self.made(node, expected)?;
                self.construct(node, made, Form::Value)?
            }
            kind::FIELD => self.read(node)?,
            kind::BINARY if self.known.has_step(node) && self.settling(node).is_some() => {
                self.connect_with_step(node)?
            }
            kind if BINDING_FORMS.contains(&kind) && self.known.has_step(node) => {
                let run = self.run(node, expected)?;
                self.scope.bind(None, Form::Run, run)
            }
            kind if BINDING_FORMS.contains(&kind) => {
                self.under([], |inner| inner.binding_form(node, expected, Form::Value))?
            }
            _ => return Err(self.known.source.not_yet(node)),
        };
        let may_be_a_type = self.is_name(node) || [kind::CALL, kind::FN].contains(&node.kind());
        if ty == Value::Type && !may_be_a_type {
            return Err(self.known.source.not_yet(node));
        }
        if !is_known_there {
            self.known.runs(node, &ty)?;
        }
        Ok((term, self.expect(node, expected, &ty)?))
    }

    /// The proof of a fact. What stands there may show another: that is then known, and search goes on from it.
    fn show(&mut self, node: Node<'s>, goal: &Value) -> Result<Typed, Diagnostic> {
        self.under([], |inner| match node.kind() {
            kind::IF | kind::BLOCK => inner.binding_form(node, Some(goal), Form::Value),
            kind::MATCH => Err(inner.known.source.not_yet(node)),
            _ => {
                let given = inner.infer(node)?;
                if !matches!(given.1, Value::Same(_)) {
                    return Err(inner.known.mismatch(node, goal));
                }
                let _ = inner.scope.bind(None, Form::Value, given);
                inner.search(node, goal)
            }
        })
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
            kind::BINARY => self.binary(node, expected, form),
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

    fn integer(&self, node: Node, text: &str) -> Result<Typed, Diagnostic> {
        let ty = Value::Builtin(Builtin::I32);
        match text.parse::<i32>() {
            Ok(number) => Ok((Term::Number(number.into(), Builtin::I32), ty)),
            Err(_) => Err(self.known.mismatch(node, &ty)),
        }
    }

    /// `path` is the names of the node, or of a part of it.
    fn name(
        &mut self,
        node: Node<'s>,
        path: &[Node<'s>],
        expected: Option<&Value>,
    ) -> Result<Typed, Diagnostic> {
        let source = self.known.source;
        let name = source.text_of(path[0]);
        match self.scope.local(name) {
            Some((_, Value::Builtin(Builtin::Io))) => {
                let message = format!("`{name}` is a handler, which is handed on unwritten");
                return Err(self.known.source.report("type-mismatch", node, message));
            }
            Some((_, Value::Fact | Value::Same(_))) => {
                let message = format!(
                    "`{name}` is a fact, which proofs use without its name, and not a value"
                );
                return Err(self.known.source.report("type-mismatch", node, message));
            }
            Some(local) => return Ok(local),
            None => {}
        }
        let builtin = builtin_type(name).filter(|_| self.known.is_free(source, name));
        match (self.known.named(source, path), builtin) {
            (Some(id), _) if function_type(self.known.binding(id)).is_some() => {
                match expected.map(|it| self.unknowns.solved(it)) {
                    Some(ty @ Value::Fn(..)) => self.passed_on(node, id, ty),
                    _ => Err(self.known.not_applied(node, id)),
                }
            }
            (Some(id), _) if self.known.is_impl(id) && self.known.signature(id).is_none() => {
                Err(self.known.mismatch(node, &Value::Type))
            }
            (Some(id), _) if self.known.is_impl(id) => {
                let ty = expected.cloned();
                let ty = ty.unwrap_or_else(|| self.unknowns.add(name, node));
                let found = self.found(node, |search| search.apply(id, &ty))?;
                Ok((found, self.unknowns.solved(&ty)))
            }
            (Some(id), _) if self.known.data(id).is_some() => {
                self.reach(id, node)?;
                Ok((Term::Global(id), Value::Type))
            }
            (Some(id), _) => {
                self.reach(id, node)?;
                let What::Value { ty, .. } = self.known.what(id) else {
                    unreachable!("a constant is a value")
                };
                Ok((Term::Global(id), self.stated(node, ty)?))
            }
            (None, Some(builtin)) => Ok((Term::Builtin(builtin), Value::Type)),
            (None, None) => Err(self.known.unknown_name(path)),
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
    fn arm_of_test(
        &mut self,
        test: &Term,
        outcome: bool,
        elaborate: impl FnOnce(&mut Self) -> Result<Typed, Diagnostic>,
    ) -> Result<Typed, Diagnostic> {
        self.under([("_", Value::Fact)], |inner| {
            inner.scope.learn(Term::came(test.clone(), outcome));
            elaborate(inner)
        })
    }

    fn if_else(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        let subject = self.check(field(node, "condition"), &Value::Builtin(Builtin::Bool))?;
        let consequence = field(node, "consequence");
        let (yes, ty) = self.arm_of_test(&subject, true, |inner| {
            inner.elaborate(consequence, expected, form)
        })?;
        let alternative = field(node, "alternative");
        let (no, _) = self.arm_of_test(&subject, false, |inner| {
            inner.elaborate(alternative, Some(&ty), form)
        })?;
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
                ((Term::Local(0), _), Some((innermost @ "_", _))) => {
                    *innermost = name.unwrap_or("_");
                }
                (value, _) => {
                    let _ = self.scope.bind(name, Form::Value, value);
                }
            }
        }
        match (node.child_by_field_name("result"), expected) {
            (Some(result), _) => self.elaborate(result, expected, form),
            (None, Some(goal @ Value::Same(_))) => self.search(node, goal),
            (None, _) => {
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

/// `and`, or `or`, which a left side of this value settles.
fn connection(settling: bool, left: Term, settled: Term, right: Term, result: Term) -> Term {
    match settling {
        false => choice(left, settled, right, result),
        true => choice(left, right, settled, result),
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
        let named = self.named(&path(function));
        let signed = named.and_then(|id| Some((id, self.known.signature(id)?.clone())));
        let Some((id, signature)) = signed else {
            return self.call_field(node, expected);
        };
        let io = Value::Builtin(Builtin::Io);
        let is_program = matches!(signature.form(), Form::Run);
        if is_program && self.scope.nearest(|ty| *ty == io).is_none() {
            return Err(self.known.has_no_handler(function));
        }
        let parameters = &signature.parameters;
        let arguments = fields(field(node, "arguments"), "argument");
        let places = signature.round();
        self.known.count(
            "argument-count",
            node,
            function,
            places.len(),
            arguments.len(),
        )?;
        let types = self.types(node, &signature, &arguments)?;
        let result = evaluate(&self.known, &signature.result, &bound_types(&types));
        let result = self.expect(node, expected, &result)?;
        let written = places.into_iter().zip(arguments).enumerate();
        let written = written.filter(|(_, (place, _))| types[*place].is_none());
        let written = written.map(|(number, (place, argument))| {
            let before = bound_types(&types[..place]);
            let ty = evaluate(&self.known, &parameters[place].1, &before);
            (number, argument, ty)
        });
        let written: Vec<Written> = written.collect();
        let mut given = self.given(&written, false)?;
        self.reach(id, function)?;
        let given =
            |inner: &mut Self, number| Ok(inner.scope.placed(given.remove(&number).unwrap()));
        let called = self.applied(node, id, &signature, &types, given)?;
        let result = match (result, &called) {
            (Value::Fact, Term::Call(_, given)) => {
                let signature = self.known.signature(id).unwrap();
                self.said(node, &signature.about(&signature.result, given))?
            }
            (result, _) => result,
        };
        Ok((called, result))
    }

    /// `a.area(it)`, a call of a function that an instance holds.
    fn call_field(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
    ) -> Result<Typed, Diagnostic> {
        let function = field(node, "function");
        let receiver = function.child_by_field_name("receiver");
        let is_read = receiver.is_some_and(|it| self.data_at(&path(it)).is_none());
        let callee = match is_read && !self.is_name(function) {
            true => self.read(function)?,
            false => self.infer(function)?,
        };
        let (class, instance, number, (taken, result)) = match callee {
            (Term::Field(class, instance, number), Value::Fn(taken, result)) => {
                (class, instance, number, (taken, result))
            }
            (_, Value::Type) => return Err(self.known.takes_no_arguments(node, function)),
            _ => return Err(self.known.source.not_yet(node)),
        };
        let arguments = fields(field(node, "arguments"), "argument");
        self.known.count(
            "argument-count",
            node,
            function,
            taken.len(),
            arguments.len(),
        )?;
        let result = self.expect(node, expected, &result)?;
        let written = arguments.into_iter().zip(taken).enumerate();
        let written = written.map(|(number, (argument, ty))| (number, argument, ty));
        let written: Vec<Written> = written.collect();
        let instance = self.scope.here(*instance);
        let mut given = self.given(&written, false)?;
        let given = (0..written.len()).map(|it| self.scope.placed(given.remove(&it).unwrap()));
        let given = given.collect();
        let instance = Box::new(self.scope.placed(instance));
        let function = Term::Field(class, instance, number);
        Ok((Term::Call(Box::new(function), given), result))
    }

    /// The argument for each parameter that is a type: the one written, or an unknown.
    fn types(
        &mut self,
        call: Node<'s>,
        signature: &Signature<'s>,
        arguments: &[Node<'s>],
    ) -> Result<Vec<Option<Value>>, Diagnostic> {
        let mut types = self.unknowns.of(signature, call);
        for (place, argument) in signature.round().into_iter().zip(arguments) {
            if let Some(unknown) = &mut types[place] {
                let ty = self.type_of_value(*argument)?;
                let _ = self.unknowns.unify(unknown, &ty);
                *unknown = ty;
            }
        }
        Ok(types)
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
                let is_computed = !self.known.holds_a_function(&value.1);
                self.scope.operand(value, goes_first && is_computed)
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

/// The number of a parameter or a field, what is written for it, and its type.
type Written<'s> = (usize, Node<'s>, Value);

//
// Functions as values, which only an `impl` holds yet
//

impl<'s> Elaborator<'s> {
    fn function_type(&mut self, node: Node<'s>) -> Result<Term, Diagnostic> {
        let mut others = ["handlers", "inferred"].iter();
        if let Some(pack) = others.find_map(|pack| node.child_by_field_name(pack)) {
            return Err(self.known.source.not_yet(pack));
        }
        let taken = fields(field(node, "round"), "param").into_iter();
        let taken = taken.map(|parameter| self.type_of_value(field(parameter, "type")));
        let taken = taken.collect::<Result<_, _>>()?;
        let result = self.type_of_value(field(node, "result"))?;
        Ok(self.scope.read_back(&Value::Fn(taken, Box::new(result))))
    }

    /// The function `(it) := it.side * it.side`, whose field says what it takes.
    fn function_field(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
    ) -> Result<Typed, Diagnostic> {
        let expected = expected.expect("a field has a type");
        let expected = self.unknowns.solved(expected);
        let Value::Fn(taken, result) = &expected else {
            return Err(self.known.mismatch(node, &expected));
        };
        if let Some(handlers) = node.child_by_field_name("handlers") {
            return Err(self.known.source.not_yet(handlers));
        }
        let parameters = fields(field(node, "round"), "param");
        let name = field(node.parent().unwrap(), "name");
        self.known
            .count("parameter-count", node, name, taken.len(), parameters.len())?;
        let mut variables: Vec<Variable> = Vec::new();
        for (parameter, ty) in parameters.into_iter().zip(taken) {
            if let Some(stated) = parameter.child_by_field_name("type") {
                let own = self.type_of_value(stated)?;
                let _ = self.expect(stated, Some(ty), &own)?;
            }
            let name = field(parameter, "name");
            let text = self.known.source.text_of(name);
            if text != "_" && variables.iter().any(|(other, _)| *other == text) {
                return Err(self.known.source.duplicate(name));
            }
            variables.push((text, self.unknowns.solved(ty)));
        }
        let body = field(node, "body");
        let (body, _) = self.arm(variables, body, Some(result), Form::Value)?;
        let types = read_back_each(taken, self.scope.variables.len());
        Ok((Term::Lambda(types, Box::new(body)), expected))
    }
}

//
// Structs and enums. A struct has one case, of its own name, so both are declared and made as one thing
//

impl<'s> Elaborator<'s> {
    /// The parameters are the variables in scope for the fields' types. A field may name the type itself, which is
    /// known for that before its cases are.
    fn data(
        &mut self,
        id: Id,
        value: Node<'s>,
        signature: Option<Signature<'s>>,
    ) -> Result<What, Diagnostic> {
        let parameters = signature.as_ref().map_or(vec![], Signature::taken);
        let binding = self.known.binding(id);
        if let Some(stated) = binding.child_by_field_name("type") {
            return Err(self.known.source.not_yet(stated));
        }
        let itself = What::Data {
            parameters: parameters.clone(),
            cases: vec![],
        };
        self.add(id, itself);
        let written = match value.kind() {
            kind::STRUCT => vec![(field(binding, "name"), value)],
            _ => fields(value, "case")
                .into_iter()
                .map(|case| (field(case, "name"), case))
                .collect(),
        };
        let mut cases: Vec<Case> = Vec::new();
        for (node, case) in written {
            let name = self.known.source.text_of(node).to_string();
            if cases.iter().any(|other| other.name == name) {
                return Err(self.known.source.duplicate(node));
            }
            let fields = self.declared_fields(id, case)?;
            cases.push(Case { name, fields });
        }
        Ok(What::Data { parameters, cases })
    }

    /// To the kernel a type is made of its own values at the parameters that it has itself, and at no others. So the
    /// types that it holds are also finitely many.
    fn declared_fields(&mut self, id: Id, case: Node<'s>) -> Result<Vec<Field>, Diagnostic> {
        let parameters = (0..self.scope.variables.len()).rev();
        let parameters: Vec<Value> = parameters.map(|index| self.scope.variable(index)).collect();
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
            let stated = field(declaration, "type");
            let ty = self.ty(stated)?;
            let ty = self.value_of(&ty);
            if !matches!(ty, Value::Fn(..)) {
                self.known.runs(stated, &ty)?;
            }
            let is_changed = |part: &Value| match part {
                Value::Data(id, given) => self.known.is_open(*id) && *given != parameters,
                _ => false,
            };
            if let Some(changed) = ty.find(&is_changed) {
                return Err(self.known.changed_parameters(stated, id, changed));
            }
            let ty = self.scope.read_back(&ty);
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
            Some(receiver) if !self.is_name(named) => (receiver, kind::ENUM),
            _ => (named, kind::STRUCT),
        };
        let Some(id) = self.data_at(&path(of)) else {
            let typed = self.infer(of)?;
            return Err(self.second_name(named, of, wanted, typed));
        };
        self.reach(id, of)?;
        let unapplied = Value::Data(id, vec![]);
        let _ = self.known.data_of(&unapplied, wanted, of)?;
        let signature = self.known.signature(id);
        let parameters = signature.iter().flat_map(|it| &it.parameters);
        let arguments = parameters.map(|(it, _)| self.unknowns.add(it.name, node));
        let ty = Value::Data(id, arguments.collect());
        let ty = self.expect(node, expected, &ty)?;
        let case = match wanted {
            kind::ENUM => self.known.case(id, field(named, "member"))?,
            _ => 0,
        };
        Ok((ty, case))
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
        let is_instance = self.known.is_instance_type(&ty);
        for init in fields(node, "field") {
            let name = field(init, "name");
            let (number, field_type) = self.known.member(&ty, case, name)?;
            if written.iter().any(|(other, ..)| *other == number) {
                return Err(self.known.source.duplicate(name));
            }
            if is_instance && !matches!(field_type, Value::Fn(..)) {
                return Err(self.known.source.not_yet(init));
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
        let (subject, ty) = match self.is_name(receiver) {
            true => self.name(receiver, &path(receiver), None)?,
            false => self.infer(receiver)?,
        };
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
        let node = field(pattern, "case");
        let path = path(node);
        let (case, of) = path.split_last().unwrap();
        let (id, _) = subject.data();
        match self.data_at(of) {
            Some(named) if named == id => self.known.case(id, *case),
            Some(_) => Err(self.known.mismatch(node, subject)),
            None => {
                let typed = self.name(node, of, None)?;
                // A local hides the module that the path would begin with.
                let place = if self.is_local(of[0]) {
                    0
                } else {
                    of.len() - 1
                };
                Err(self.second_name(node, of[place], kind::ENUM, typed))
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
        let types = field_types(&self.known, of, case);
        let mut names = vec![None; types.len()];
        for taken in fields(pattern, "field") {
            let name = field(taken, "name");
            let (number, _) = self.known.member(of, case, name)?;
            if names[number].is_some() {
                return Err(self.known.source.duplicate(name));
            }
            let variable = taken.child_by_field_name("binding").unwrap_or(name);
            let text = Some(self.known.source.text_of(variable));
            if names.contains(&text) {
                return Err(self.known.source.duplicate(variable));
            }
            names[number] = text;
        }
        let names = names.into_iter().map(|name| name.unwrap_or("_"));
        Ok(names.zip(types).collect())
    }
}

//
// Operators
//

impl<'s> Elaborator<'s> {
    fn unary(&mut self, node: Node<'s>, expected: Option<&Value>) -> Result<Typed, Diagnostic> {
        let operator = self.known.source.text_of(field(node, "operator"));
        let operand = field(node, "operand");
        match (operator, operand.kind()) {
            ("-", kind::INT) => {
                self.integer(node, &format!("-{}", self.known.source.text_of(operand)))
            }
            _ => self.operate(node, operator, &[operand], expected),
        }
    }

    fn binary(
        &mut self,
        node: Node<'s>,
        expected: Option<&Value>,
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        let (left, right) = (field(node, "left"), field(node, "right"));
        let (value, ty) = match self.known.source.text_of(field(node, "operator")) {
            "and" | "or" => {
                let (settling, sides) = (self.settling(node).unwrap(), self.sides(node));
                let first = self.check(sides[0], &Value::Builtin(Builtin::Bool))?;
                return self.connect(settling, first, &sides[1..], form);
            }
            "!=" => {
                let (equal, ty) = self.operate(node, "==", &[left, right], None)?;
                self.call_operator(node, "!", vec![equal], vec![ty], None)?
            }
            "=" => return Err(self.known.no_test(node)),
            operator => self.operate(node, operator, &[left, right], expected)?,
        };
        Ok((self.give(form, value, &ty), ty))
    }

    /// `and` is settled by a left side that is `false`, and `or` by one that is `true`.
    fn settling(&self, node: Node) -> Option<bool> {
        match self.known.source.text_of(field(node, "operator")) {
            "and" => Some(false),
            "or" => Some(true),
            _ => None,
        }
    }

    /// `a and b and c` is made as `a and (b and c)`, so that `c` is under the facts of `a` and of `b`, and not under one
    /// of both that each proof would have to take apart.
    fn sides(&self, node: Node<'s>) -> Vec<Node<'s>> {
        let [left, right] = ["left", "right"].map(|side| field(node, side));
        let is_connected =
            |it: &Node<'s>| it.kind() == kind::BINARY && self.settling(*it) == self.settling(node);
        let before = match is_connected(&left) {
            true => self.sides(left),
            false => vec![left],
        };
        [before, vec![right]].concat()
    }

    /// The first side is elaborated already.
    fn connect(
        &mut self,
        settling: bool,
        first: Term,
        others: &[Node<'s>],
        form: Form,
    ) -> Result<Typed, Diagnostic> {
        let bool = Value::Builtin(Builtin::Bool);
        let (rest, _) = self.arm_of_test(&first, !settling, |inner| match others {
            [last] => inner.elaborate(*last, Some(&bool), form),
            [next, others @ ..] => {
                let next = inner.check(*next, &bool)?;
                inner.connect(settling, next, others, form)
            }
            [] => unreachable!("an operator has two sides"),
        })?;
        let settled = self.give(form, Term::Bool(settling), &bool);
        let result = form.ty(self.scope.read_back(&bool));
        Ok((connection(settling, first, settled, rest, result), bool))
    }

    /// In a value, a step on the left is bound in front. One on the right runs in its arm, and of what a run gives
    /// nothing is known. So the value is made again, of the left side and of what the run gave: a test of it then says
    /// how both came out.
    fn connect_with_step(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let (settling, bool) = (self.settling(node).unwrap(), Value::Builtin(Builtin::Bool));
        let [left, right] = ["left", "right"].map(|side| field(node, side));
        let left = self.check(left, &bool)?;
        if !self.known.has_step(right) {
            return self.connect(settling, left, &[right], Form::Value);
        }
        let left = self.scope.operand((left, bool.clone()), true);
        let first = self.scope.placed(left.clone());
        let run = self.under([], |inner| {
            inner.connect(settling, first, &[right], Form::Run)
        })?;
        let _ = self.scope.bind(None, Form::Run, run);
        let (left, ty) = (self.scope.placed(left), self.scope.read_back(&bool));
        let given = Term::Local(1);
        let made = connection(settling, left, Term::Bool(settling), given, ty);
        Ok((made, bool))
    }

    /// `a > b` is `b < a`, with `a` still computed first. An operator whose class takes one type wants all its operands
    /// of the first one's, and the class of any other takes the types of both and of the result.
    fn operate(
        &mut self,
        node: Node<'s>,
        symbol: &str,
        operands: &[Node<'s>],
        expected: Option<&Value>,
    ) -> Result<Typed, Diagnostic> {
        let (symbol, is_reversed) = match symbol {
            ">" => ("<", true),
            ">=" => ("<=", true),
            symbol => (symbol, false),
        };
        let class = self.class_of(symbol, operands.len()).0;
        let is_of_one_type = self.takes_one_type(class);
        let goes_first = is_reversed || operands[1..].iter().any(|it| self.known.has_step(*it));
        let (first, ty) = self.infer(operands[0])?;
        let mut types = vec![ty.clone()];
        let first = self.scope.operand((first, ty.clone()), goes_first);
        let mut given = Vec::new();
        for operand in &operands[1..] {
            let (operand, ty) = self.term(*operand, is_of_one_type.then_some(&ty))?;
            given.push(operand);
            types.push(ty);
        }
        let place = if is_reversed { given.len() } else { 0 };
        given.insert(place, self.scope.placed(first));
        self.call_operator(node, symbol, given, types, expected)
    }
}
