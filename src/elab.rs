use std::collections::HashMap;
use std::mem;

use tree_sitter::Node;

use crate::core::{Builtin, Case, Definition, Field, Id, Operator, Program, Term, What};
use crate::primitives::PRIMITIVES;
use crate::report::Diagnostic;
use crate::syntax::{Source, field, fields, kind};

//
// Public API
//

pub fn elaborate(source: &Source) -> Result<Program, Diagnostic> {
    let file = source.tree.root_node();
    if let Some(import) = file.child_by_field_name("import") {
        return Err(source.not_yet(import));
    }
    let bindings = fields(file, "item");
    let mut elaborator = Elaborator {
        source,
        ids: by_name(source, &bindings)?,
        signatures: HashMap::new(),
        definitions: bindings.iter().map(|_| None).collect(),
        open: Vec::new(),
        groups: Vec::new(),
        scope: Vec::new(),
        bindings,
    };
    elaborator.read_signatures()?;
    for index in 0..elaborator.bindings.len() {
        let _ = elaborator.global(field(elaborator.bindings[index], "name"))?;
    }
    Ok(Program {
        main: elaborator.main(file)?,
        definitions: elaborator.definitions.into_iter().flatten().collect(),
        groups: elaborator.groups,
    })
}

fn by_name<'s>(
    source: &Source<'s>,
    bindings: &[Node<'s>],
) -> Result<HashMap<&'s str, Id>, Diagnostic> {
    let mut named = HashMap::new();
    for (index, binding) in bindings.iter().enumerate() {
        if binding.kind() != kind::BINDING {
            return Err(source.not_yet(*binding));
        }
        let name = field(*binding, "name");
        if named.insert(source.text_of(name), Id(index)).is_some() {
            return Err(source.duplicate(name));
        }
    }
    Ok(named)
}

//
// Signatures: what a call needs to know of a function, known before any body is elaborated
//

#[derive(Clone)]
struct Signature<'s> {
    /// One that is not bound is named `_`, which no expression can say.
    parameters: Vec<(&'s str, Term)>,
    result: Term,
}

impl<'s> Elaborator<'s> {
    fn read_signatures(&mut self) -> Result<(), Diagnostic> {
        for binding in self.bindings.clone() {
            if is_a(binding, kind::FUNCTION) {
                let name = self.source.text_of(field(binding, "name"));
                let signature = self.signature(field(binding, "value"))?;
                self.signatures.insert(name, signature);
            }
        }
        Ok(())
    }

    fn signature(&mut self, function: Node<'s>) -> Result<Signature<'s>, Diagnostic> {
        let handlers = function.child_by_field_name("handlers");
        let inferred = function.child_by_field_name("inferred");
        if let Some(unsupported) = handlers.or(inferred) {
            return Err(self.source.not_yet(unsupported));
        }
        let mut parameters = Vec::new();
        for parameter in fields(field(function, "round"), "param") {
            let name = field(parameter, "name");
            let ty = self.ty(field(parameter, "type"))?;
            let is_taken =
                |(other, _): &(&str, Term)| *other != "_" && *other == self.source.text_of(name);
            if parameters.iter().any(is_taken) {
                return Err(self.source.duplicate(name));
            }
            parameters.push((self.source.text_of(name), ty));
        }
        Ok(Signature {
            parameters,
            result: self.ty(field(function, "result"))?,
        })
    }

    /// The type that this node names. A struct or an enum is defined before anything that names it.
    fn ty(&mut self, node: Node<'s>) -> Result<Term, Diagnostic> {
        if node.kind() != kind::NAME {
            return Err(self.source.not_yet(node));
        }
        let name = self.source.text_of(node);
        if self.data_named(name).is_some() {
            return Ok(Term::Global(self.global(node)?));
        }
        match (self.local(name), self.ids.get(name), name) {
            (None, None, "i32") => Ok(Term::Builtin(Builtin::I32)),
            (None, None, "bool") => Ok(Term::Builtin(Builtin::Bool)),
            (None, None, "Type") => Err(self.source.not_yet(node)),
            (None, None, _) => Err(self.unknown_name(node)),
            _ => {
                let message = format!("`{name}` is not a type");
                Err(self.source.report("type-mismatch", node, message))
            }
        }
    }

    /// The struct or the enum of this name, where no local hides it.
    fn data_named(&self, name: &str) -> Option<Id> {
        let id = self.ids.get(name).filter(|_| self.local(name).is_none());
        id.copied().filter(|id| self.is_type(*id))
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
    source: &'s Source<'s>,
    bindings: Vec<Node<'s>>,
    ids: HashMap<&'s str, Id>,
    signatures: HashMap<&'s str, Signature<'s>>,
    /// Each at the index of its binding, once it is elaborated.
    definitions: Vec<Option<Definition>>,
    /// The groups that a definition still being elaborated may join, the innermost last.
    open: Vec<Group>,
    groups: Vec<Vec<Id>>,
    /// The variables in scope, innermost last. One that no name reaches is `None`.
    scope: Vec<Option<(&'s str, Term)>>,
}

/// A term and its type.
type Typed = (Term, Term);

impl<'s> Elaborator<'s> {
    fn main(&self, file: Node<'s>) -> Result<Id, Diagnostic> {
        let Some(signature) = self.signatures.get("main") else {
            let message = "no function `main` is defined".to_string();
            return Err(self.source.report("missing-main", file, message));
        };
        let main = self.ids["main"];
        let function = field(self.bindings[main.0], "value");
        if let Some(parameter) = field(function, "round").child_by_field_name("param") {
            let message = "nothing gives `main` an argument".to_string();
            return Err(self.source.report("main-parameter", parameter, message));
        }
        if signature.result != Term::Builtin(Builtin::I32) {
            let message = "`main` gives an `i32`".to_string();
            let result = field(function, "result");
            return Err(self.source.report("type-mismatch", result, message));
        }
        Ok(main)
    }

    /// The definition of the name that this node is.
    fn global(&mut self, node: Node<'s>) -> Result<Id, Diagnostic> {
        let id = self.ids[self.source.text_of(node)];
        let is_member = |group: &Group| group.members.contains(&id);
        match self.open.iter().position(is_member) {
            Some(start) => self.join(start, node)?,
            None if self.definitions[id.0].is_none() => self.define(id)?,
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
        let name = self.name_of(id);
        let what = match self.signatures.get(name) {
            Some(signature) => self.function(id, signature.clone())?,
            None if self.is_type(id) => self.data(id)?,
            None => self.constant(id)?,
        };
        self.scope = outer_scope;
        self.definitions[id.0] = Some(Definition {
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
            if let Some(Signature { result, .. }) = self.signatures.get(self.name_of(*id)) {
                let found = self.witness(result, &[]);
                let found = found.ok_or_else(|| self.may_be_empty(*id, result))?;
                let definition = self.definitions[id.0].as_mut();
                if let Some(What::Value { witness, .. }) = definition.map(|it| &mut it.what) {
                    *witness = Some(found);
                }
            }
        }
        self.groups.push(group.members);
        Ok(())
    }

    /// A value of the type, of the first case whose fields all have one. A type met inside itself is held to have none,
    /// since a value of it would need another first.
    fn witness(&self, ty: &Term, outer: &[Id]) -> Option<Term> {
        match ty {
            Term::Builtin(Builtin::I32) => Some(Term::Number(0, Builtin::I32)),
            Term::Builtin(Builtin::Bool) => Some(Term::Bool(false)),
            Term::Global(id) if outer.contains(id) => None,
            Term::Global(id) => {
                let inside = [outer, &[*id]].concat();
                let mut cases = self.cases(*id).iter().enumerate();
                cases.find_map(|(number, case)| {
                    let fields = case.fields.iter();
                    let fields = fields.map(|field| self.witness(&field.ty, &inside));
                    Some(Term::Make(*id, number, fields.collect::<Option<_>>()?))
                })
            }
            _ => unreachable!("no function gives this"),
        }
    }

    /// Makes one group of the open ones from `start` on. A function may reach itself, and a constant may not. A type
    /// may not either, which is left to `layout` to find.
    fn join(&mut self, start: usize, node: Node) -> Result<(), Diagnostic> {
        let joined = self.open.drain(start..);
        let members: Vec<Id> = joined.flat_map(|group| group.members).collect();
        if let Some(constant) = members.iter().find(|id| self.is_constant(**id)) {
            let names: Vec<&str> = members.iter().map(|id| self.name_of(*id)).collect();
            return Err(cycle(self.source, node, self.name_of(*constant), &names));
        }
        self.open.push(Group {
            members,
            reaches_itself: true,
        });
        Ok(())
    }

    fn name_of(&self, id: Id) -> &'s str {
        self.source.text_of(field(self.bindings[id.0], "name"))
    }

    fn is_constant(&self, id: Id) -> bool {
        let binding = self.bindings[id.0];
        !is_a(binding, kind::FUNCTION) && !self.is_type(id)
    }

    fn is_type(&self, id: Id) -> bool {
        let binding = self.bindings[id.0];
        is_a(binding, kind::STRUCT) || is_a(binding, kind::ENUM)
    }

    fn function(
        &mut self,
        id: Id,
        Signature { parameters, result }: Signature<'s>,
    ) -> Result<What, Diagnostic> {
        self.scope = parameters.iter().cloned().map(Some).collect();
        let body = field(field(self.bindings[id.0], "value"), "body");
        let body = self.check(body, &result)?;
        let types: Vec<Term> = parameters.into_iter().map(|(_, ty)| ty).collect();
        Ok(What::Value {
            ty: Term::Fn(types.clone(), Box::new(result)),
            value: Term::Lambda(types, Box::new(body)),
            witness: None,
        })
    }

    fn constant(&mut self, id: Id) -> Result<What, Diagnostic> {
        let (value, ty) = self.bound_value(self.bindings[id.0])?;
        Ok(What::Value {
            ty,
            value,
            witness: None,
        })
    }

    /// The value of `name := value;` or `name: Type := value;`, at the top of a file or in a block.
    fn bound_value(&mut self, binding: Node<'s>) -> Result<Typed, Diagnostic> {
        let stated = binding.child_by_field_name("type");
        let stated = stated.map(|ty| self.ty(ty)).transpose()?;
        self.term(field(binding, "value"), stated.as_ref())
    }
}

//
// Terms
//

impl<'s> Elaborator<'s> {
    fn infer(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        self.term(node, None)
    }

    fn check(&mut self, node: Node<'s>, expected: &Term) -> Result<Term, Diagnostic> {
        self.term(node, Some(expected)).map(|(term, _)| term)
    }

    /// What is expected goes down to the innermost expression that gives the value, so that a mismatch is reported
    /// there.
    fn term(&mut self, node: Node<'s>, expected: Option<&Term>) -> Result<Typed, Diagnostic> {
        let (term, ty) = match node.kind() {
            kind::INT => self.integer(node, self.source.text_of(node))?,
            kind::BOOL => (
                Term::Bool(self.source.text_of(node) == "true"),
                Term::Builtin(Builtin::Bool),
            ),
            kind::NAME => self.name(node)?,
            kind::UNARY => self.unary(node)?,
            kind::BINARY => self.binary(node)?,
            kind::IF => self.if_else(node, expected)?,
            kind::MATCH => self.match_on(node, expected)?,
            kind::BLOCK => self.block(node, &fields(node, "statement"), expected)?,
            kind::CALL => self.call(node)?,
            kind::CONSTRUCTION => {
                let made = self.made(field(node, "type"))?;
                self.construct(node, made)?
            }
            kind::RECORD => {
                let ty = expected.ok_or_else(|| self.cannot_infer(node))?;
                self.construct(node, (self.data_of(ty, kind::STRUCT, node)?, 0))?
            }
            kind::FIELD if self.names_data(field(node, "receiver")) => {
                let made = self.made(node)?;
                self.construct(node, made)?
            }
            kind::FIELD => self.read(node)?,
            _ => return Err(self.source.not_yet(node)),
        };
        match expected {
            Some(expected) if *expected != ty => Err(self.mismatch(node, expected)),
            _ => Ok((term, ty)),
        }
    }

    fn integer(&self, node: Node, text: &str) -> Result<Typed, Diagnostic> {
        let ty = Term::Builtin(Builtin::I32);
        match text.parse::<i32>() {
            Ok(number) => Ok((Term::Number(number.into(), Builtin::I32), ty)),
            Err(_) => Err(self.mismatch(node, &ty)),
        }
    }

    fn name(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let name = self.source.text_of(node);
        if let Some(local) = self.local(name) {
            return Ok(local);
        }
        match self.ids.get(name) {
            Some(id) if !self.is_constant(*id) => Err(self.source.not_yet(node)),
            Some(_) => {
                let id = self.global(node)?;
                let Some(What::Value { ty, .. }) = self.elaborated(id) else {
                    unreachable!("a constant is elaborated when it is named")
                };
                Ok((Term::Global(id), ty.clone()))
            }
            None => Err(self.unknown_name(node)),
        }
    }

    /// Else `Shape.Empty` would read a field.
    fn names_data(&self, node: Node) -> bool {
        node.kind() == kind::NAME && self.data_named(self.source.text_of(node)).is_some()
    }

    fn elaborated(&self, id: Id) -> Option<&What> {
        self.definitions[id.0].as_ref().map(|it| &it.what)
    }

    fn local(&self, name: &str) -> Option<Typed> {
        let mut outward = self.scope.iter().rev().enumerate();
        outward.find_map(|(index, variable)| match variable {
            Some((other, ty)) if *other == name => Some((Term::Local(index), ty.clone())),
            _ => None,
        })
    }

    /// An arm is under the fact that the test came out its way.
    fn if_else(&mut self, node: Node<'s>, expected: Option<&Term>) -> Result<Typed, Diagnostic> {
        let subject = self.check(field(node, "condition"), &Term::Builtin(Builtin::Bool))?;
        let consequence = field(node, "consequence");
        let (yes, ty) = self.under([None], |inner| inner.term(consequence, expected))?;
        let alternative = field(node, "alternative");
        let no = self.under([None], |inner| inner.check(alternative, &ty))?;
        Ok(choice(subject, no, yes, ty))
    }

    /// The value of a block from these of its statements on.
    fn block(
        &mut self,
        block: Node<'s>,
        statements: &[Node<'s>],
        expected: Option<&Term>,
    ) -> Result<Typed, Diagnostic> {
        let Some((first, rest)) = statements.split_first() else {
            let result = block.child_by_field_name("result");
            return self.term(result.ok_or_else(|| self.source.not_yet(block))?, expected);
        };
        let (name, (value, value_type)) = match first.kind() {
            kind::LOCAL => (Some(field(*first, "name")), self.bound_value(*first)?),
            kind::DISCARD => (None, self.infer(field(*first, "value"))?),
            _ => return Err(self.source.not_yet(*first)),
        };
        let variable = name.map(|name| (self.source.text_of(name), value_type.clone()));
        let (body, ty) = self.under([variable], |inner| inner.block(block, rest, expected))?;
        let bound = Term::Let {
            ty: Box::new(value_type),
            value: Box::new(value),
            body: Box::new(body),
        };
        Ok((bound, ty))
    }

    fn under<T>(
        &mut self,
        variables: impl IntoIterator<Item = Option<(&'s str, Term)>>,
        elaborate: impl FnOnce(&mut Self) -> Result<T, Diagnostic>,
    ) -> Result<T, Diagnostic> {
        let outer = self.scope.len();
        self.scope.extend(variables);
        let elaborated = elaborate(self)?;
        self.scope.truncate(outer);
        Ok(elaborated)
    }
}

/// A match on a `bool`, whose cases are `false` and `true`.
fn choice(subject: Term, no: Term, yes: Term, ty: Term) -> Typed {
    let matched = Term::Match {
        subject: Box::new(subject),
        of: Box::new(Term::Builtin(Builtin::Bool)),
        arms: vec![Some(no), Some(yes)],
        rest: None,
        result: Box::new(ty.clone()),
    };
    (matched, ty)
}

//
// Calls
//

impl<'s> Elaborator<'s> {
    fn call(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let function = field(node, "function");
        let name = self.source.text_of(function);
        let signature = self.signatures.get(name).cloned();
        let Some(Signature { parameters, result }) =
            signature.filter(|_| self.local(name).is_none())
        else {
            let _ = self.infer(function)?;
            return Err(self.source.not_yet(node));
        };
        let arguments = fields(field(node, "arguments"), "argument");
        let (wanted, written) = (parameters.len(), arguments.len());
        if written != wanted {
            let message = format!("the number of arguments of `{name}` is {wanted}, not {written}");
            return Err(self.source.report("argument-count", node, message));
        }
        let arguments = arguments.iter().zip(&parameters);
        let arguments = arguments.map(|(argument, (_, ty))| self.check(*argument, ty));
        let arguments = arguments.collect::<Result<_, _>>()?;
        let id = self.global(function)?;
        Ok((Term::Call(id, arguments), result))
    }
}

//
// Structs and enums. A struct has one case, of its own name, so both are declared and made as one thing
//

impl<'s> Elaborator<'s> {
    fn data(&mut self, id: Id) -> Result<What, Diagnostic> {
        let binding = self.bindings[id.0];
        if let Some(stated) = binding.child_by_field_name("type") {
            return Err(self.source.not_yet(stated));
        }
        let value = field(binding, "value");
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
                return Err(self.source.not_yet(stated));
            }
            let name = self.source.text_of(node).to_string();
            if cases.iter().any(|other| other.name == name) {
                return Err(self.source.duplicate(node));
            }
            let fields = self.declared_fields(case)?;
            cases.push(Case { name, fields });
        }
        let place = self.source.place(field(binding, "name"));
        Ok(What::Data { place, cases })
    }

    fn declared_fields(&mut self, case: Node<'s>) -> Result<Vec<Field>, Diagnostic> {
        let mut declared: Vec<Field> = Vec::new();
        for declaration in fields(case, "field") {
            if let Some(instance) = declaration.child_by_field_name("impl") {
                return Err(self.source.not_yet(instance));
            }
            let node = field(declaration, "name");
            let name = self.source.text_of(node).to_string();
            if declared.iter().any(|other| other.name == name) {
                return Err(self.source.duplicate(node));
            }
            let ty = self.ty(field(declaration, "type"))?;
            declared.push(Field { name, ty });
        }
        Ok(declared)
    }

    /// What a construction names, `Point` or `Shape.Circle`: a type, and the number of its case.
    fn made(&mut self, node: Node<'s>) -> Result<(Id, usize), Diagnostic> {
        if node.kind() != kind::FIELD {
            let ty = self.ty(node)?;
            return Ok((self.data_of(&ty, kind::STRUCT, node)?, 0));
        }
        let receiver = field(node, "receiver");
        let ty = self.ty(receiver)?;
        let id = self.data_of(&ty, kind::ENUM, receiver)?;
        Ok((id, self.case(id, field(node, "member"))?))
    }

    /// The values are computed in the order written: each is bound under those before it, and the case is made of
    /// the variables.
    fn construct(&mut self, node: Node<'s>, made: (Id, usize)) -> Result<Typed, Diagnostic> {
        let outer = self.scope.len();
        let mut given: Vec<(usize, Term, Term)> = Vec::new();
        for init in fields(node, "field") {
            let name = field(init, "name");
            let (number, field_type) = self.member(made, name)?;
            if given.iter().any(|(other, ..)| *other == number) {
                return Err(self.source.duplicate(name));
            }
            let value = self.check(field(init, "value"), &field_type)?;
            given.push((number, field_type, value));
            self.scope.push(None);
        }
        self.scope.truncate(outer);
        let (id, case) = made;
        let mut variables = Vec::new();
        for (number, Field { name, .. }) in self.cases(id)[case].fields.iter().enumerate() {
            let mut inward = given.iter().rev();
            let Some(index) = inward.position(|(other, ..)| *other == number) else {
                let message = format!("`{}` needs its field `{name}`", self.name_of_case(made));
                return Err(self.source.report("missing-field", node, message));
            };
            variables.push(Term::Local(index));
        }
        let bind = |body, (_, ty, value)| Term::Let {
            ty: Box::new(ty),
            value: Box::new(value),
            body: Box::new(body),
        };
        let value = given
            .into_iter()
            .rfold(Term::Make(id, case, variables), bind);
        Ok((value, Term::Global(id)))
    }

    fn read(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let receiver = field(node, "receiver");
        let (subject, ty) = self.infer(receiver)?;
        let id = self.data_of(&ty, kind::STRUCT, receiver)?;
        let (number, ty) = self.member((id, 0), field(node, "member"))?;
        Ok((Term::Field(id, Box::new(subject), number), ty))
    }

    /// The number and the type of the field that this node names.
    fn member(&self, case: (Id, usize), name: Node) -> Result<(usize, Term), Diagnostic> {
        let text = self.source.text_of(name);
        let mut declared = self.cases(case.0)[case.1].fields.iter().enumerate();
        let found = declared.find(|(_, field)| field.name == text);
        found
            .map(|(number, field)| (number, field.ty.clone()))
            .ok_or_else(|| self.unknown_field(case, name))
    }

    /// The number of the case that this node names.
    fn case(&self, id: Id, name: Node) -> Result<usize, Diagnostic> {
        let text = self.source.text_of(name);
        let found = self.cases(id).iter().position(|case| case.name == text);
        found.ok_or_else(|| {
            let message = format!("`{}` has no case `{text}`", self.name_of(id));
            self.source.report("unknown-case", name, message)
        })
    }

    fn cases(&self, id: Id) -> &[Case] {
        match self.elaborated(id) {
            Some(What::Data { cases, .. }) => cases,
            _ => unreachable!("a type is elaborated when it is named"),
        }
    }

    /// The definition of the type, which must be a struct or an enum, whichever is asked for.
    fn data_of(&self, ty: &Term, wanted: &str, node: Node) -> Result<Id, Diagnostic> {
        match ty {
            Term::Global(id) if is_a(self.bindings[id.0], wanted) => Ok(*id),
            _ => {
                let wanted = if wanted == kind::STRUCT {
                    "a struct"
                } else {
                    "an enum"
                };
                let message = format!("`{}` is not {wanted}", self.name_of_type(ty));
                Err(self.source.report("type-mismatch", node, message))
            }
        }
    }
}

//
// `match`: each arm is laid against the cases that the arms before it leave
//

impl<'s> Elaborator<'s> {
    fn match_on(&mut self, node: Node<'s>, expected: Option<&Term>) -> Result<Typed, Diagnostic> {
        let matched = field(node, "subject");
        let (subject, of) = self.infer(matched)?;
        let id = self.data_of(&of, kind::ENUM, matched)?;
        let mut arms: Vec<Option<Term>> = vec![None; self.cases(id).len()];
        let mut rest = None;
        let mut result = expected.cloned();
        for arm in fields(node, "arm") {
            let pattern = field(arm, "pattern");
            let case = match pattern.kind() {
                kind::REST => None,
                _ => Some(self.case_of_pattern(pattern, id)?),
            };
            let is_taken = |arm: &Option<Term>| rest.is_some() || arm.is_some();
            if case.map_or(arms.iter().all(is_taken), |case| is_taken(&arms[case])) {
                let message = "the arms before this one take all that it would".to_string();
                return Err(self.source.report("unreachable-arm", pattern, message));
            }
            let variables = match case {
                Some(case) => self.variables(pattern, (id, case))?,
                None => Vec::new(),
            };
            let body = field(arm, "body");
            let (body, ty) = self.under(variables, |inner| inner.term(body, result.as_ref()))?;
            result = Some(ty);
            match case {
                Some(case) => arms[case] = Some(body),
                None => rest = Some(Box::new(body)),
            }
        }
        if rest.is_none() && arms.contains(&None) {
            return Err(self.missing_arm(node, id, &arms));
        }
        let result = result.ok_or_else(|| self.cannot_infer(node))?;
        let matched = Term::Match {
            subject: Box::new(subject),
            of: Box::new(of),
            arms,
            rest,
            result: Box::new(result.clone()),
        };
        Ok((matched, result))
    }

    fn case_of_pattern(&self, pattern: Node<'s>, id: Id) -> Result<usize, Diagnostic> {
        let path = field(pattern, "case");
        let mut cursor = path.walk();
        let names = path.named_children(&mut cursor);
        // A comment is a named child too.
        let names: Vec<Node> = names.filter(|child| !child.is_extra()).collect();
        let [of, case] = names[..] else {
            return Err(self.source.not_yet(path));
        };
        match self.data_named(self.source.text_of(of)) {
            Some(named) if named == id => self.case(id, case),
            _ => Err(self.mismatch(path, &Term::Global(id))),
        }
    }

    /// A variable for each field of the case. One that the pattern leaves out has no name.
    fn variables(
        &self,
        pattern: Node<'s>,
        case: (Id, usize),
    ) -> Result<Vec<Option<(&'s str, Term)>>, Diagnostic> {
        let mut variables = vec![None; self.cases(case.0)[case.1].fields.len()];
        for taken in fields(pattern, "field") {
            let name = field(taken, "name");
            let (number, ty) = self.member(case, name)?;
            if variables[number].is_some() {
                return Err(self.source.duplicate(name));
            }
            let variable = taken.child_by_field_name("binding").unwrap_or(name);
            let text = self.source.text_of(variable);
            if variables.iter().flatten().any(|(other, _)| *other == text) {
                return Err(self.source.duplicate(variable));
            }
            variables[number] = Some((text, ty));
        }
        Ok(variables)
    }

    fn missing_arm(&self, node: Node, id: Id, arms: &[Option<Term>]) -> Diagnostic {
        let missing = (0..arms.len()).filter(|case| arms[*case].is_none());
        let missing = missing.map(|case| format!("`{}`", self.name_of_case((id, case))));
        let missing: Vec<String> = missing.collect();
        let message = format!("no arm takes {}", missing.join(", "));
        self.source.report("missing-arm", node, message)
    }
}

//
// Operators
//

impl<'s> Elaborator<'s> {
    fn unary(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let operator = self.source.text_of(field(node, "operator"));
        let operand = field(node, "operand");
        match (operator, operand.kind()) {
            ("-", kind::INT) => self.integer(node, &format!("-{}", self.source.text_of(operand))),
            _ => self.operate(node, operator, &[operand]),
        }
    }

    fn binary(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let (left, right) = (field(node, "left"), field(node, "right"));
        match self.source.text_of(field(node, "operator")) {
            "and" => self.connect(false, left, right),
            "or" => self.connect(true, left, right),
            ">" => self.operate(node, "<", &[right, left]),
            ">=" => self.operate(node, "<=", &[right, left]),
            "!=" => {
                let (equal, _) = self.operate(node, "==", &[left, right])?;
                let (not, ty) = operator("!", 1, Builtin::Bool).unwrap();
                Ok((Term::Operate(not, vec![equal]), Term::Builtin(ty)))
            }
            operator => self.operate(node, operator, &[left, right]),
        }
    }

    /// `and` is settled by a left side that is `false`, and `or` by one that is `true`.
    fn connect(
        &mut self,
        settling: bool,
        left: Node<'s>,
        right: Node<'s>,
    ) -> Result<Typed, Diagnostic> {
        let bool = Term::Builtin(Builtin::Bool);
        let subject = self.check(left, &bool)?;
        let right = self.under([None], |inner| inner.check(right, &bool))?;
        Ok(match settling {
            false => choice(subject, Term::Bool(false), right, bool),
            true => choice(subject, right, Term::Bool(true), bool),
        })
    }

    /// The first operand's type says which row of `primitives` the operator is, and so what the others must be.
    fn operate(
        &mut self,
        node: Node<'s>,
        symbol: &str,
        operands: &[Node<'s>],
    ) -> Result<Typed, Diagnostic> {
        let (first, operand_type) = self.infer(operands[0])?;
        let Term::Builtin(builtin) = operand_type else {
            return Err(self.source.not_yet(node));
        };
        let Some((operator, ty)) = operator(symbol, operands.len(), builtin) else {
            let written = self.source.text_of(field(node, "operator"));
            let message = format!(
                "`{written}` does not take `{}`",
                self.name_of_type(&operand_type)
            );
            return Err(self.source.report("type-mismatch", operands[0], message));
        };
        let rest = operands[1..].iter();
        let rest = rest.map(|operand| self.check(*operand, &operand_type));
        let operands: Result<Vec<Term>, Diagnostic> = [Ok(first)].into_iter().chain(rest).collect();
        Ok((Term::Operate(operator, operands?), Term::Builtin(ty)))
    }
}

/// The row for a symbol that takes this many operands of this type, and the type of its result.
fn operator(symbol: &str, count: usize, operand: Builtin) -> Option<(Operator, Builtin)> {
    let index = PRIMITIVES
        .iter()
        .position(|row| row.operator == symbol && row.operands == vec![operand; count])?;
    Some((Operator(index), PRIMITIVES[index].result))
}

//
// The syntax tree
//

fn is_a(binding: Node, kind: &str) -> bool {
    field(binding, "value").kind() == kind
}

//
// Diagnostics
//

impl<'s> Elaborator<'s> {
    fn mismatch(&self, node: Node, expected: &Term) -> Diagnostic {
        let (written, expected) = (self.source.text_of(node), self.name_of_type(expected));
        let message = format!("`{written}` is not of type `{expected}`");
        self.source.report("type-mismatch", node, message)
    }

    fn cannot_infer(&self, node: Node) -> Diagnostic {
        let written = self.source.text_of(node);
        let message = format!("nothing says of which type `{written}` is");
        self.source.report("cannot-infer", node, message)
    }

    fn unknown_field(&self, case: (Id, usize), name: Node) -> Diagnostic {
        let (of, name_text) = (self.name_of_case(case), self.source.text_of(name));
        let message = format!("`{of}` has no field `{name_text}`");
        self.source.report("unknown-field", name, message)
    }

    fn may_be_empty(&self, id: Id, result: &Term) -> Diagnostic {
        let (name, ty) = (self.name_of(id), self.name_of_type(result));
        let message = format!("nothing says that `{name}` ends, and `{ty}` has no value");
        let node = field(field(self.bindings[id.0], "value"), "result");
        self.source.report("may-be-empty", node, message)
    }

    fn unknown_name(&self, node: Node) -> Diagnostic {
        let message = format!("nothing here is named `{}`", self.source.text_of(node));
        self.source.report("unknown-name", node, message)
    }

    fn name_of_case(&self, (id, case): (Id, usize)) -> String {
        let name = self.name_of(id);
        match is_a(self.bindings[id.0], kind::STRUCT) {
            true => name.to_string(),
            false => format!("{name}.{}", self.cases(id)[case].name),
        }
    }

    fn name_of_type(&self, ty: &Term) -> &'s str {
        match ty {
            Term::Builtin(Builtin::I32) => "i32",
            Term::Builtin(Builtin::Bool) => "bool",
            Term::Global(id) => self.name_of(*id),
            _ => unreachable!("this is not the type of an expression"),
        }
    }
}

fn cycle(source: &Source, node: Node, constant: &str, names: &[&str]) -> Diagnostic {
    let others = names.iter().filter(|name| **name != constant);
    let others: Vec<String> = others.map(|name| format!("`{name}`")).collect();
    let cycle = match others.is_empty() {
        true => String::new(),
        false => format!(", in a cycle with {}", others.join(", ")),
    };
    let message = format!("the constant `{constant}` needs itself{cycle}");
    source.report("definition-cycle", node, message)
}
