use std::collections::{HashMap, HashSet};
use std::ptr;

use tree_sitter::Node;

use crate::core::{Builtin, Case, Definition, Id, Term, What};
use crate::report::Diagnostic;
use crate::scope::Form;
use crate::syntax::{Source, field, fields, kind};

//
// Public API
//

/// What the elaborator knows of a program so far. It is only asked here: `elab` adds to it.
pub struct Known<'s> {
    /// The file of what is being elaborated.
    pub source: &'s Source<'s>,
    pub bindings: Vec<Binding<'s>>,
    ids: HashMap<&'s str, Id>,
    /// The nodes of the syntax tree that are a step or have one in them.
    with_steps: HashSet<usize>,
    pub signatures: HashMap<&'s str, Signature<'s>>,
    /// Each at the index of its binding, once it is elaborated.
    pub definitions: Vec<Option<Definition>>,
}

/// A binding at the top of a file, and the file.
#[derive(Clone, Copy)]
pub struct Binding<'s> {
    pub source: &'s Source<'s>,
    pub node: Node<'s>,
}

#[derive(Clone)]
pub struct Signature<'s> {
    /// One that is not bound is named `_`, which no expression can say.
    pub parameters: Vec<(&'s str, Term)>,
    /// A function that has any is a program.
    pub handlers: Vec<(&'s str, Term)>,
    pub result: Term,
}

impl Signature<'_> {
    pub fn form(&self) -> Form {
        match self.handlers.is_empty() {
            true => Form::Value,
            false => Form::Run,
        }
    }

    /// The parameters' types, the handlers' after them.
    pub fn taken(&self) -> Vec<Term> {
        let taken = self.parameters.iter().chain(&self.handlers);
        taken.map(|(_, ty)| ty.clone()).collect()
    }

    pub fn ty(&self) -> Term {
        Term::Fn(self.taken(), Box::new(self.form().ty(&self.result)))
    }
}

impl<'s> Known<'s> {
    /// The program's definitions come after the prelude's, whose names it uses as its own.
    pub fn before_any(prelude: &'s Source<'s>, source: &'s Source<'s>) -> Result<Self, Diagnostic> {
        let bindings = [bindings(prelude)?, bindings(source)?].concat();
        let mut known = Known {
            source,
            ids: by_name(&bindings)?,
            with_steps: HashSet::new(),
            signatures: HashMap::new(),
            definitions: bindings.iter().map(|_| None).collect(),
            bindings,
        };
        for binding in known.bindings.clone() {
            known.source = binding.source;
            known.find_steps(binding.node);
        }
        known.source = source;
        Ok(known)
    }

    pub fn main(&self) -> Result<Id, Diagnostic> {
        let Some(signature) = self.signatures.get("main") else {
            let message = "no function `main` is defined".to_string();
            let file = self.source.tree.root_node();
            return Err(self.source.report("missing-main", file, message));
        };
        let main = self.ids["main"];
        let function = function_type(self.binding(main)).unwrap();
        if let Some(parameter) = field(function, "round").child_by_field_name("param") {
            let message = "nothing gives `main` an argument".to_string();
            return Err(self.source.report("main-parameter", parameter, message));
        }
        let results = [Builtin::I32, Builtin::Unit].map(Term::Builtin);
        if !results.contains(&signature.result) {
            let message = "`main` gives an `i32` or `unit`".to_string();
            let result = field(function, "result");
            return Err(self.source.report("type-mismatch", result, message));
        }
        Ok(main)
    }
}

//
// Names
//

fn bindings<'s>(source: &'s Source<'s>) -> Result<Vec<Binding<'s>>, Diagnostic> {
    let file = source.tree.root_node();
    let (import, items) = (file.child_by_field_name("import"), fields(file, "item"));
    let items = items.into_iter().map(|node| Binding { source, node });
    let other = items.clone().find(|it| it.node.kind() != kind::BINDING);
    match import.or(other.map(|it| it.node)) {
        Some(unsupported) => Err(source.not_yet(unsupported)),
        None => Ok(items.collect()),
    }
}

fn by_name<'s>(bindings: &[Binding<'s>]) -> Result<HashMap<&'s str, Id>, Diagnostic> {
    let mut named = HashMap::new();
    for (index, Binding { source, node }) in bindings.iter().enumerate() {
        let name = field(*node, "name");
        if named.insert(source.text_of(name), Id(index)).is_some() {
            return Err(source.duplicate(name));
        }
    }
    Ok(named)
}

impl<'s> Known<'s> {
    /// The definition of this name. The prelude's are seen from every file, and a program's from its own.
    pub fn named(&self, name: &str) -> Option<Id> {
        let id = self.ids.get(name)?;
        let prelude = self.bindings[0].source;
        let mut seen = [prelude, self.source].into_iter();
        let is_seen = seen.any(|source| ptr::eq(source, self.bindings[id.0].source));
        is_seen.then_some(*id)
    }

    pub fn name_of(&self, id: Id) -> &'s str {
        let Binding { source, node } = self.bindings[id.0];
        source.text_of(field(node, "name"))
    }

    pub fn binding(&self, id: Id) -> Node<'s> {
        self.bindings[id.0].node
    }

    pub fn is_constant(&self, id: Id) -> bool {
        function_type(self.binding(id)).is_none() && !self.is_type(id)
    }

    pub fn is_type(&self, id: Id) -> bool {
        let binding = self.binding(id);
        is_a(binding, kind::STRUCT) || is_a(binding, kind::ENUM)
    }
}

pub fn is_a(binding: Node, kind: &str) -> bool {
    field(binding, "value").kind() == kind
}

/// Where a function, defined here or the host's, states its packs and its result.
pub fn function_type(binding: Node) -> Option<Node> {
    let value = field(binding, "value");
    match value.kind() {
        kind::FUNCTION => Some(value),
        kind::EXTERN => Some(field(value, "type")),
        _ => None,
    }
}

//
// Steps
//

impl<'s> Known<'s> {
    pub fn is_step(&self, node: Node) -> bool {
        let called = node.child_by_field_name("function");
        let called = called.filter(|_| node.kind() == kind::CALL);
        let id = called.and_then(|name| self.named(self.source.text_of(name)));
        let function = id.and_then(|id| function_type(self.binding(id)));
        function.is_some_and(|it| it.child_by_field_name("handlers").is_some())
    }

    pub fn has_step(&self, node: Node) -> bool {
        self.with_steps.contains(&node.id())
    }

    fn find_steps(&mut self, node: Node<'s>) {
        let children: Vec<Node> = node.children(&mut node.walk()).collect();
        for child in &children {
            self.find_steps(*child);
        }
        if self.is_step(node) || children.iter().any(|it| self.has_step(*it)) {
            self.with_steps.insert(node.id());
        }
    }
}

//
// Types, and the values that they have
//

impl<'s> Known<'s> {
    pub fn elaborated(&self, id: Id) -> Option<&What> {
        self.definitions[id.0].as_ref().map(|it| &it.what)
    }

    pub fn cases(&self, id: Id) -> &[Case] {
        match self.elaborated(id) {
            Some(What::Data { cases, .. }) => cases,
            _ => unreachable!("a type is elaborated when it is named"),
        }
    }

    /// The number of the case that this node names.
    pub fn case(&self, id: Id, name: Node) -> Result<usize, Diagnostic> {
        let text = self.source.text_of(name);
        let found = self.cases(id).iter().position(|case| case.name == text);
        found.ok_or_else(|| {
            let message = format!("`{}` has no case `{text}`", self.name_of(id));
            self.source.report("unknown-case", name, message)
        })
    }

    /// The number and the type of the field that this node names.
    pub fn member(&self, case: (Id, usize), name: Node) -> Result<(usize, Term), Diagnostic> {
        let text = self.source.text_of(name);
        let mut declared = self.cases(case.0)[case.1].fields.iter().enumerate();
        let found = declared.find(|(_, field)| field.name == text);
        found
            .map(|(number, field)| (number, field.ty.clone()))
            .ok_or_else(|| self.unknown_field(case, name))
    }

    /// The definition of the type, which must be a struct or an enum, whichever is asked for.
    pub fn data_of(&self, ty: &Term, wanted: &str, node: Node) -> Result<Id, Diagnostic> {
        match ty {
            Term::Global(id) if is_a(self.binding(*id), wanted) => Ok(*id),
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

    /// A value of the type, of the first case whose fields all have one. A type met inside itself is held to have none,
    /// since a value of it would need another first.
    pub fn witness(&self, ty: &Term, outer: &[Id]) -> Option<Term> {
        match ty {
            Term::Builtin(Builtin::I32) => Some(Term::Number(0, Builtin::I32)),
            Term::Builtin(Builtin::Bool) => Some(Term::Bool(false)),
            Term::Builtin(Builtin::Text) => Some(Term::Text(String::new())),
            Term::Builtin(Builtin::Unit) => Some(Term::Unit),
            Term::Run(result) => Some(Term::SomeRun(result.clone())),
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
}

//
// Diagnostics
//

impl<'s> Known<'s> {
    pub fn mismatch(&self, node: Node, expected: &Term) -> Diagnostic {
        let (written, expected) = (self.source.text_of(node), self.name_of_type(expected));
        let message = format!("`{written}` is not of type `{expected}`");
        self.source.report("type-mismatch", node, message)
    }

    pub fn cannot_infer(&self, node: Node) -> Diagnostic {
        let written = self.source.text_of(node);
        let message = format!("nothing says of which type `{written}` is");
        self.source.report("cannot-infer", node, message)
    }

    pub fn unknown_name(&self, node: Node) -> Diagnostic {
        let message = format!("nothing here is named `{}`", self.source.text_of(node));
        self.source.report("unknown-name", node, message)
    }

    pub fn unknown_field(&self, case: (Id, usize), name: Node) -> Diagnostic {
        let (of, name_text) = (self.name_of_case(case), self.source.text_of(name));
        let message = format!("`{of}` has no field `{name_text}`");
        self.source.report("unknown-field", name, message)
    }

    pub fn missing_arm(&self, node: Node, id: Id, arms: &[Option<Term>]) -> Diagnostic {
        let missing = (0..arms.len()).filter(|case| arms[*case].is_none());
        let missing = missing.map(|case| format!("`{}`", self.name_of_case((id, case))));
        let missing: Vec<String> = missing.collect();
        let message = format!("no arm takes {}", missing.join(", "));
        self.source.report("missing-arm", node, message)
    }

    pub fn may_be_empty(&self, id: Id, result: &Term) -> Diagnostic {
        let (name, ty) = (self.name_of(id), self.name_of_type(result));
        let message = format!("nothing says that `{name}` ends, and `{ty}` has no value");
        let node = field(field(self.binding(id), "value"), "result");
        self.source.report("may-be-empty", node, message)
    }

    pub fn has_no_handler(&self, program: Node) -> Diagnostic {
        let name = self.source.text_of(program);
        let message =
            format!("`{name}` needs `IO`, so only a function with `[io: IO]` may call it");
        self.source.report("pure-calls-program", program, message)
    }

    pub fn name_of_case(&self, (id, case): (Id, usize)) -> String {
        let name = self.name_of(id);
        match is_a(self.binding(id), kind::STRUCT) {
            true => name.to_string(),
            false => format!("{name}.{}", self.cases(id)[case].name),
        }
    }

    pub fn name_of_type(&self, ty: &Term) -> &'s str {
        match ty {
            Term::Builtin(Builtin::I32) => "i32",
            Term::Builtin(Builtin::Bool) => "bool",
            Term::Builtin(Builtin::Text) => "Text",
            Term::Builtin(Builtin::Unit) => "unit",
            Term::Global(id) => self.name_of(*id),
            _ => unreachable!("this is not the type of an expression"),
        }
    }
}

pub fn cycle(source: &Source, node: Node, constant: &str, names: &[&str]) -> Diagnostic {
    let others = names.iter().filter(|name| **name != constant);
    let others: Vec<String> = others.map(|name| format!("`{name}`")).collect();
    let cycle = match others.is_empty() {
        true => String::new(),
        false => format!(", in a cycle with {}", others.join(", ")),
    };
    let message = format!("the constant `{constant}` needs itself{cycle}");
    source.report("definition-cycle", node, message)
}
