use std::collections::{HashMap, HashSet};
use std::ptr;

use tree_sitter::Node;

use crate::core::{Builtin, Definition, Definitions, Id, Term, What};
use crate::eval::{evaluate, fields as field_types, read_back};
use crate::report::Diagnostic;
use crate::scope::Form;
use crate::syntax::{Source, field, fields, kind};
use crate::value::Value;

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
    pub parameters: Vec<(&'s str, Value)>,
    /// A function that has any is a program.
    pub handlers: Vec<(&'s str, Value)>,
    pub result: Value,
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
        taken.map(|(_, ty)| read_back(ty)).collect()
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
        let results = [Builtin::I32, Builtin::Unit].map(Value::Builtin);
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
        function_type(self.binding(id)).is_none() && self.data(id).is_none()
    }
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
// Which definitions are types or give them, told from the syntax alone, since each is named before it is elaborated
//

/// The types that need no definition.
const BUILTIN_TYPES: [(&str, Builtin); 4] = [
    ("i32", Builtin::I32),
    ("bool", Builtin::Bool),
    ("Text", Builtin::Text),
    ("unit", Builtin::Unit),
];

pub fn builtin_type(name: &str) -> Option<Builtin> {
    let mut types = BUILTIN_TYPES.iter();
    types.find(|(other, _)| *other == name).map(|(_, it)| *it)
}

impl<'s> Known<'s> {
    /// The struct or the enum that this defines. Where it has parameters it is the body of a function.
    pub fn data(&self, id: Id) -> Option<Node<'s>> {
        let value = field(self.binding(id), "value");
        let body = value.child_by_field_name("body");
        let value = body.filter(|_| self.gives_a_type(id)).unwrap_or(value);
        [kind::STRUCT, kind::ENUM]
            .contains(&value.kind())
            .then_some(value)
    }

    /// Whether this is a function whose result is a type.
    pub fn gives_a_type(&self, id: Id) -> bool {
        let Binding { source, node } = self.bindings[id.0];
        function_type(node).is_some_and(|it| self.is_type_of_types(source, field(it, "result")))
    }

    pub fn is_type_of_types(&self, source: &Source, node: Node) -> bool {
        source.text_of(node) == "Type" && !self.ids.contains_key("Type")
    }
}

//
// Types, and the values that they have
//

impl Definitions for Known<'_> {
    fn what(&self, id: Id) -> &What {
        let definition = self.definitions[id.0].as_ref();
        &definition.expect("it is elaborated when it is named").what
    }
}

impl<'s> Known<'s> {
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
    pub fn member(
        &self,
        of: &Value,
        case: usize,
        name: Node,
    ) -> Result<(usize, Value), Diagnostic> {
        let text = self.source.text_of(name);
        let (id, arguments) = of.data();
        let mut declared = self.cases(id)[case].fields.iter().enumerate();
        let found = declared.find(|(_, field)| field.name == text);
        found
            .map(|(number, field)| (number, evaluate(self, &field.ty, arguments)))
            .ok_or_else(|| self.unknown_field(id, case, name))
    }

    /// The definition of the type, which must be a struct or an enum, whichever is asked for.
    pub fn data_of(&self, ty: &Value, wanted: &str, node: Node) -> Result<Id, Diagnostic> {
        let is_wanted = |id: Id| self.data(id).is_some_and(|it| it.kind() == wanted);
        match ty {
            Value::Data(id, _) if is_wanted(*id) => Ok(*id),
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

    /// A value of the type, of the first case whose fields all have one.
    pub fn witness(&self, ty: &Value) -> Option<Term> {
        match ty {
            Value::Builtin(Builtin::I32) => Some(Term::Number(0, Builtin::I32)),
            Value::Builtin(Builtin::Bool) => Some(Term::Bool(false)),
            Value::Builtin(Builtin::Text) => Some(Term::Text(String::new())),
            Value::Builtin(Builtin::Unit) => Some(Term::Unit),
            Value::Data(id, _) => {
                let mut cases = 0..self.cases(*id).len();
                cases.find_map(|case| {
                    let fields = field_types(self, ty, case);
                    let fields = fields.iter().map(|field| self.witness(field));
                    let of = Box::new(read_back(ty));
                    Some(Term::Make(of, case, fields.collect::<Option<_>>()?))
                })
            }
            Value::Type | Value::Builtin(Builtin::Io) => unreachable!("no function gives this"),
        }
    }
}

//
// Diagnostics
//

impl<'s> Known<'s> {
    pub fn mismatch(&self, node: Node, expected_type: &Value) -> Diagnostic {
        let (written, expected) = (self.source.text_of(node), self.name_of_type(expected_type));
        let message = match *expected_type {
            Value::Type => format!("`{written}` is not a type"),
            _ => format!("`{written}` is not of type `{expected}`"),
        };
        self.source.report("type-mismatch", node, message)
    }

    pub fn cannot_infer(&self, node: Node) -> Diagnostic {
        let written = self.source.text_of(node);
        let message = format!("nothing says of which type `{written}` is");
        self.source.report("cannot-infer", node, message)
    }

    pub fn not_applied(&self, node: Node, id: Id) -> Diagnostic {
        if !self.gives_a_type(id) {
            return self.source.not_yet(node);
        }
        let name = self.name_of(id);
        let message = format!("`{name}` is not a type until it is given its arguments");
        self.source.report("type-mismatch", node, message)
    }

    pub fn unknown_name(&self, node: Node) -> Diagnostic {
        match self.source.text_of(node) {
            "Type" => self.source.not_yet(node),
            "IO" => {
                let message = "`IO` is a handler's type, which only `[...]` asks for".to_string();
                self.source.report("type-mismatch", node, message)
            }
            name => {
                let message = format!("nothing here is named `{name}`");
                self.source.report("unknown-name", node, message)
            }
        }
    }

    pub fn takes_no_arguments(&self, call: Node, ty: Node) -> Diagnostic {
        let name = self.source.text_of(ty);
        let message = format!("`{name}` is a type already, and takes no arguments");
        self.source.report("type-mismatch", call, message)
    }

    pub fn unknown_field(&self, id: Id, case: usize, name: Node) -> Diagnostic {
        let (of, name_text) = (self.name_of_case(id, case), self.source.text_of(name));
        let message = format!("`{of}` has no field `{name_text}`");
        self.source.report("unknown-field", name, message)
    }

    pub fn missing_arm(&self, node: Node, id: Id, arms: &[Option<Term>]) -> Diagnostic {
        let missing = (0..arms.len()).filter(|case| arms[*case].is_none());
        let missing = missing.map(|case| format!("`{}`", self.name_of_case(id, case)));
        let missing: Vec<String> = missing.collect();
        let message = format!("no arm takes {}", missing.join(", "));
        self.source.report("missing-arm", node, message)
    }

    pub fn may_be_empty(&self, id: Id, result: &Value) -> Diagnostic {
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

    /// A construction and a pattern name `Option.Some`, and the arguments follow from where they stand. This one begins
    /// with a type `of` that is applied, or is a second name.
    pub fn not_by_its_own_name(&self, node: Node, of: Node, id: Id) -> Diagnostic {
        let (written, name) = (self.source.text_of(node), self.name_of(id));
        let case = &written[self.source.text_of(of).len()..];
        let message = format!("write `{name}{case}`, not `{written}`");
        self.source.report("type-mismatch", node, message)
    }

    /// `path` are types of which each names the next, and the last names the first.
    pub fn no_size(&self, path: &[Id]) -> Diagnostic {
        let held = path[1..].iter().chain(&path[..1]);
        let held: Vec<String> = held
            .map(|id| format!("holds `{}`", self.name_of(*id)))
            .collect();
        let (first, chain) = (self.name_of(path[0]), held.join(", which "));
        let Binding { source, node } = self.bindings[path[0].0];
        let message = format!("`{first}` has no size: it {chain}");
        source.report("no-size", field(node, "name"), message)
    }

    pub fn cycle(&self, node: Node, needed: Id, members: &[Id]) -> Diagnostic {
        let others = members.iter().filter(|id| **id != needed);
        let others: Vec<String> = others
            .map(|id| format!("`{}`", self.name_of(*id)))
            .collect();
        let cycle = match others.is_empty() {
            true => String::new(),
            false => format!(", in a cycle with {}", others.join(", ")),
        };
        let message = format!("`{}` needs itself{cycle}", self.name_of(needed));
        self.source.report("definition-cycle", node, message)
    }

    pub fn name_of_case(&self, id: Id, case: usize) -> String {
        let (of, case) = (self.name_of(id), &self.cases(id)[case].name);
        match self.data(id).map(|it| it.kind()) {
            Some(kind::ENUM) => format!("{of}.{case}"),
            _ => of.to_string(),
        }
    }

    pub fn name_of_type(&self, ty: &Value) -> String {
        match ty {
            Value::Type => "Type".to_string(),
            Value::Builtin(builtin) => {
                let mut types = BUILTIN_TYPES.iter();
                let found = types.find(|(_, other)| other == builtin);
                found.expect("no value is a handler").0.to_string()
            }
            Value::Data(id, arguments) if arguments.is_empty() => self.name_of(*id).to_string(),
            Value::Data(id, arguments) => {
                let arguments = arguments.iter().map(|it| self.name_of_type(it));
                let arguments: Vec<String> = arguments.collect();
                format!("{}({})", self.name_of(*id), arguments.join(", "))
            }
        }
    }
}
