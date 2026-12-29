use std::collections::HashMap;
use std::mem;

use tree_sitter::Node;

use crate::core::{Builtin, Definition, Group, Id, Operator, Program, Term};
use crate::primitives::PRIMITIVES;
use crate::report::Diagnostic;
use crate::syntax::{Source, kind};

//
// Public API
//

pub fn elaborate(source: &Source) -> Result<Program, Diagnostic> {
    let file = source.tree.root_node();
    if let Some(import) = file.child_by_field_name("import") {
        return Err(not_yet(source, import));
    }
    let bindings = fields(file, "item");
    let mut elaborator = Elaborator {
        source,
        ids: by_name(source, &bindings)?,
        signatures: signatures(source, &bindings)?,
        definitions: bindings.iter().map(|_| None).collect(),
        open: Vec::new(),
        groups: Vec::new(),
        scope: Vec::new(),
        bindings,
    };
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
            return Err(not_yet(source, *binding));
        }
        let name = field(*binding, "name");
        if named.insert(source.text_of(name), Id(index)).is_some() {
            return Err(duplicate(source, name));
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
    parameters: Vec<(&'s str, Builtin)>,
    result: Builtin,
}

fn signatures<'s>(
    source: &Source<'s>,
    bindings: &[Node<'s>],
) -> Result<HashMap<&'s str, Signature<'s>>, Diagnostic> {
    let functions = bindings.iter().filter(|binding| is_function(**binding));
    functions
        .map(|binding| {
            let name = source.text_of(field(*binding, "name"));
            Ok((name, signature(source, field(*binding, "value"))?))
        })
        .collect()
}

fn signature<'s>(source: &Source<'s>, function: Node<'s>) -> Result<Signature<'s>, Diagnostic> {
    let handlers = function.child_by_field_name("handlers");
    let inferred = function.child_by_field_name("inferred");
    if let Some(unsupported) = handlers.or(inferred) {
        return Err(not_yet(source, unsupported));
    }
    let mut parameters = Vec::new();
    for parameter in fields(field(function, "round"), "param") {
        let name = field(parameter, "name");
        let ty = type_named(source, field(parameter, "type"))?;
        let is_taken =
            |(other, _): &(&str, Builtin)| *other != "_" && *other == source.text_of(name);
        if parameters.iter().any(is_taken) {
            return Err(duplicate(source, name));
        }
        parameters.push((source.text_of(name), ty));
    }
    Ok(Signature {
        parameters,
        result: type_named(source, field(function, "result"))?,
    })
}

fn type_named(source: &Source, node: Node) -> Result<Builtin, Diagnostic> {
    match (node.kind(), source.text_of(node)) {
        (kind::NAME, "i32") => Ok(Builtin::I32),
        (kind::NAME, "bool") => Ok(Builtin::Bool),
        _ => Err(not_yet(source, node)),
    }
}

//
// Definitions: each is elaborated when something first names it, so that its group comes after those it uses. Naming
// one whose group is still open closes a cycle, which joins every group opened since into that one
//

struct Elaborator<'s> {
    source: &'s Source<'s>,
    bindings: Vec<Node<'s>>,
    ids: HashMap<&'s str, Id>,
    signatures: HashMap<&'s str, Signature<'s>>,
    /// Each at the index of its binding, once it is elaborated.
    definitions: Vec<Option<Definition>>,
    /// The groups that a definition still being elaborated may join, the innermost last.
    open: Vec<Group>,
    groups: Vec<Group>,
    /// The variables in scope, innermost last. One that no name reaches is `None`.
    scope: Vec<Option<(&'s str, Builtin)>>,
}

type Typed = (Term, Builtin);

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
        if signature.result != Builtin::I32 {
            let result = field(function, "result");
            return Err(mismatch(self.source, result, Builtin::I32));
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
        let definition = match self.signatures.get(name) {
            Some(signature) => self.function(id, signature.clone())?,
            None => self.constant(id)?,
        };
        self.scope = outer_scope;
        self.definitions[id.0] = Some(definition);
        let complete = self.open.pop_if(|group| group.members[0] == id);
        self.groups.extend(complete);
        Ok(())
    }

    /// Makes one group of the open ones from `start` on. A function may reach itself, and a constant may not.
    fn join(&mut self, start: usize, node: Node) -> Result<(), Diagnostic> {
        let joined = self.open.drain(start..);
        let members: Vec<Id> = joined.flat_map(|group| group.members).collect();
        let names: Vec<&str> = members.iter().map(|id| self.name_of(*id)).collect();
        let is_constant = |name: &&&str| !self.signatures.contains_key(**name);
        if let Some(constant) = names.iter().find(is_constant) {
            return Err(cycle(self.source, node, constant, &names));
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

    fn function(
        &mut self,
        id: Id,
        Signature { parameters, result }: Signature<'s>,
    ) -> Result<Definition, Diagnostic> {
        self.scope = parameters.iter().copied().map(Some).collect();
        let body = field(field(self.bindings[id.0], "value"), "body");
        let body = self.check(body, result)?;
        let types = || {
            parameters
                .iter()
                .map(|(_, ty)| Term::Builtin(*ty))
                .collect()
        };
        Ok(Definition {
            name: self.name_of(id).to_string(),
            ty: Term::Fn(types(), Box::new(Term::Builtin(result))),
            value: Term::Lambda(types(), Box::new(body)),
        })
    }

    fn constant(&mut self, id: Id) -> Result<Definition, Diagnostic> {
        let (value, ty) = self.bound_value(self.bindings[id.0])?;
        Ok(Definition {
            name: self.name_of(id).to_string(),
            ty: Term::Builtin(ty),
            value,
        })
    }

    /// The value of `name := value;` or `name: Type := value;`, at the top of a file or in a block.
    fn bound_value(&mut self, binding: Node<'s>) -> Result<Typed, Diagnostic> {
        let stated = binding.child_by_field_name("type");
        let stated = stated.map(|ty| type_named(self.source, ty)).transpose()?;
        self.term(field(binding, "value"), stated)
    }
}

//
// Terms
//

impl<'s> Elaborator<'s> {
    fn infer(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        self.term(node, None)
    }

    fn check(&mut self, node: Node<'s>, expected: Builtin) -> Result<Term, Diagnostic> {
        self.term(node, Some(expected)).map(|(term, _)| term)
    }

    /// A term and its type. What is expected goes down to the innermost expression that gives the value, so that a
    /// mismatch is reported there.
    fn term(&mut self, node: Node<'s>, expected: Option<Builtin>) -> Result<Typed, Diagnostic> {
        let (term, ty) = match node.kind() {
            kind::INT => self.integer(node, self.source.text_of(node))?,
            kind::BOOL => (
                Term::Bool(self.source.text_of(node) == "true"),
                Builtin::Bool,
            ),
            kind::NAME => self.name(node)?,
            kind::UNARY => self.unary(node)?,
            kind::BINARY => self.binary(node)?,
            kind::IF => self.if_else(node, expected)?,
            kind::BLOCK => self.block(node, &fields(node, "statement"), expected)?,
            kind::CALL => self.call(node)?,
            _ => return Err(not_yet(self.source, node)),
        };
        match expected {
            Some(expected) if expected != ty => Err(mismatch(self.source, node, expected)),
            _ => Ok((term, ty)),
        }
    }

    fn integer(&self, node: Node, text: &str) -> Result<Typed, Diagnostic> {
        match text.parse::<i32>() {
            Ok(number) => Ok((Term::Number(number.into(), Builtin::I32), Builtin::I32)),
            Err(_) => Err(mismatch(self.source, node, Builtin::I32)),
        }
    }

    fn name(&mut self, node: Node<'s>) -> Result<Typed, Diagnostic> {
        let name = self.source.text_of(node);
        if let Some(local) = self.local(name) {
            return Ok(local);
        }
        match self.ids.get(name) {
            Some(_) if self.signatures.contains_key(name) => Err(not_yet(self.source, node)),
            Some(_) => {
                let id = self.global(node)?;
                let Some(Term::Builtin(ty)) = self.definitions[id.0].as_ref().map(|it| &it.ty)
                else {
                    unreachable!("a constant is elaborated when it is named")
                };
                Ok((Term::Global(id), *ty))
            }
            None => {
                let message = format!("nothing here is named `{name}`");
                Err(self.source.report("unknown-name", node, message))
            }
        }
    }

    fn local(&self, name: &str) -> Option<Typed> {
        let mut outward = self.scope.iter().rev().enumerate();
        outward.find_map(|(index, variable)| match variable {
            Some((other, ty)) if *other == name => Some((Term::Local(index), *ty)),
            _ => None,
        })
    }

    /// An arm is under the fact that the test came out its way.
    fn if_else(&mut self, node: Node<'s>, expected: Option<Builtin>) -> Result<Typed, Diagnostic> {
        let subject = self.check(field(node, "condition"), Builtin::Bool)?;
        let consequence = field(node, "consequence");
        let (yes, ty) = self.under(None, |inner| inner.term(consequence, expected))?;
        let alternative = field(node, "alternative");
        let no = self.under(None, |inner| inner.check(alternative, ty))?;
        let matched = Term::Match {
            subject: Box::new(subject),
            arms: vec![no, yes],
            result: Box::new(Term::Builtin(ty)),
        };
        Ok((matched, ty))
    }

    /// The value of a block from these of its statements on.
    fn block(
        &mut self,
        block: Node<'s>,
        statements: &[Node<'s>],
        expected: Option<Builtin>,
    ) -> Result<Typed, Diagnostic> {
        let Some((first, rest)) = statements.split_first() else {
            let result = block.child_by_field_name("result");
            return self.term(result.ok_or_else(|| not_yet(self.source, block))?, expected);
        };
        let (name, (value, value_type)) = match first.kind() {
            kind::LOCAL => (Some(field(*first, "name")), self.bound_value(*first)?),
            kind::DISCARD => (None, self.infer(field(*first, "value"))?),
            _ => return Err(not_yet(self.source, *first)),
        };
        let variable = name.map(|name| (self.source.text_of(name), value_type));
        let (body, ty) = self.under(variable, |inner| inner.block(block, rest, expected))?;
        let bound = Term::Let {
            ty: Box::new(Term::Builtin(value_type)),
            value: Box::new(value),
            body: Box::new(body),
        };
        Ok((bound, ty))
    }

    fn under<T>(
        &mut self,
        variable: Option<(&'s str, Builtin)>,
        elaborate: impl FnOnce(&mut Self) -> Result<T, Diagnostic>,
    ) -> Result<T, Diagnostic> {
        self.scope.push(variable);
        let elaborated = elaborate(self)?;
        self.scope.pop();
        Ok(elaborated)
    }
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
            return Err(not_yet(self.source, node));
        };
        let arguments = fields(field(node, "arguments"), "argument");
        let (wanted, written) = (parameters.len(), arguments.len());
        if written != wanted {
            let message = format!("the number of arguments of `{name}` is {wanted}, not {written}");
            return Err(self.source.report("argument-count", node, message));
        }
        let arguments = arguments.iter().zip(&parameters);
        let arguments = arguments.map(|(argument, (_, ty))| self.check(*argument, *ty));
        let arguments = arguments.collect::<Result<_, _>>()?;
        let id = self.global(function)?;
        Ok((Term::Call(id, arguments), result))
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
                Ok((Term::Operate(not, vec![equal]), ty))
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
        let subject = self.check(left, Builtin::Bool)?;
        let right = self.under(None, |inner| inner.check(right, Builtin::Bool))?;
        let mut arms = vec![Term::Bool(settling), right];
        if settling {
            arms.reverse();
        }
        let connected = Term::Match {
            subject: Box::new(subject),
            arms,
            result: Box::new(Term::Builtin(Builtin::Bool)),
        };
        Ok((connected, Builtin::Bool))
    }

    /// The first operand's type says which row of `primitives` the operator is, and so what the others must be.
    fn operate(
        &mut self,
        node: Node<'s>,
        symbol: &str,
        operands: &[Node<'s>],
    ) -> Result<Typed, Diagnostic> {
        let (first, operand_type) = self.infer(operands[0])?;
        let Some((operator, ty)) = operator(symbol, operands.len(), operand_type) else {
            let written = self.source.text_of(field(node, "operator"));
            let message = format!("`{written}` does not take {}", described(operand_type));
            return Err(self.source.report("type-mismatch", operands[0], message));
        };
        let rest = operands[1..].iter();
        let rest = rest.map(|operand| self.check(*operand, operand_type));
        let operands: Result<Vec<Term>, Diagnostic> = [Ok(first)].into_iter().chain(rest).collect();
        Ok((Term::Operate(operator, operands?), ty))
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

fn is_function(binding: Node) -> bool {
    field(binding, "value").kind() == kind::FUNCTION
}

fn field<'t>(node: Node<'t>, name: &str) -> Node<'t> {
    node.child_by_field_name(name).unwrap()
}

fn fields<'t>(node: Node<'t>, name: &str) -> Vec<Node<'t>> {
    node.children_by_field_name(name, &mut node.walk())
        .collect()
}

//
// Diagnostics
//

fn mismatch(source: &Source, node: Node, expected: Builtin) -> Diagnostic {
    let message = format!("`{}` is not {}", source.text_of(node), described(expected));
    source.report("type-mismatch", node, message)
}

fn described(ty: Builtin) -> &'static str {
    match ty {
        Builtin::I32 => "an `i32`",
        Builtin::Bool => "a `bool`",
    }
}

fn duplicate(source: &Source, name: Node) -> Diagnostic {
    let message = format!("`{}` is already defined", source.text_of(name));
    source.report("duplicate-name", name, message)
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

fn not_yet(source: &Source, node: Node) -> Diagnostic {
    let message = format!("the compiler does not handle this `{}` yet", node.kind());
    source.report("not-yet", node, message)
}
