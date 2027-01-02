use std::cell::Cell;
use std::collections::HashMap;

use tree_sitter::Node;

use crate::core::{BUILTIN_TYPES, Builtin, Definition, Definitions, Id, Term, What};
use crate::eval::{
    Extent, bound, evaluate, fields as field_types, read_back_each, work_out, written,
};
use crate::modules::{GIVEN, PRELUDE, imports};
use crate::report::Diagnostic;
use crate::scope::Scope;
use crate::signature::{Parameter, Signature};
use crate::syntax::{Source, field, fields, kind, path, unparenthesised};
use crate::unify::Unknown;
use crate::value::Value;

//
// Public API
//

/// What the elaborator knows of a program so far. It is only asked here: `elab` adds to it.
pub struct Known<'s> {
    /// The file of what is being elaborated.
    pub source: &'s Source,
    pub bindings: Vec<Binding<'s>>,
    /// What each module's own names are.
    names: HashMap<&'s str, HashMap<&'s str, Named>>,
    /// Those of functions and `impl`s, each at the index of its binding.
    pub signatures: Vec<Option<Signature<'s>>>,
    /// Each at the index of its binding, once it is elaborated.
    pub definitions: Vec<Option<Definition>>,
    /// The groups that a definition still being elaborated may join, the innermost last.
    pub open: Vec<Group>,
}

/// The definitions that are known so far to reach each other, or one alone.
pub struct Group {
    pub members: Vec<Id>,
    pub reaches_itself: bool,
}

/// A binding at the top of a file, and the file.
#[derive(Clone, Copy)]
pub struct Binding<'s> {
    pub source: &'s Source,
    pub node: Node<'s>,
}

/// A module is known by the last name of its path in the files that import it.
enum Named {
    Definition(Id),
    Module(String),
}

impl<'s> Known<'s> {
    /// The last module is the one that the compiler is given.
    pub fn before_any(modules: &'s [Source]) -> Result<Self, Diagnostic> {
        let (mut names, mut bindings) = (HashMap::new(), Vec::new());
        for source in modules {
            names.insert(&*source.module, names_of(source, bindings.len())?);
            let items = fields(source.tree.root_node(), "item").into_iter();
            bindings.extend(items.map(|node| Binding { source, node }));
        }
        Ok(Known {
            source: modules.last().unwrap(),
            names,
            signatures: bindings.iter().map(|_| None).collect(),
            definitions: bindings.iter().map(|_| None).collect(),
            open: Vec::new(),
            bindings,
        })
    }

    pub fn main(&self) -> Result<Id, Diagnostic> {
        let results = [Builtin::I32, Builtin::Unit].map(Term::Builtin);
        let is_main = |id: &Id| {
            let signature = self.signature(*id).filter(|_| !self.is_impl(*id));
            signature.is_some_and(|it| {
                let mut taken = it.parameters.iter().map(|(_, ty)| ty);
                let takes_only_handlers = taken.all(|ty| *ty == Term::Builtin(Builtin::Io));
                takes_only_handlers && results.contains(&it.result)
            })
        };
        let main = self.definition(GIVEN, "main");
        main.filter(is_main).ok_or_else(|| {
            let message = "a program has a function `main` that is given nothing but handlers, and gives an `i32` or `unit`";
            let node = main.map_or(self.source.tree.root_node(), |id| self.binding(id));
            self.source.report("missing-main", node, message.to_string())
        })
    }
}

//
// Names
//

/// The first definition of the file has the number `first`.
fn names_of(source: &Source, first: usize) -> Result<HashMap<&str, Named>, Diagnostic> {
    let modules = imports(source).into_iter();
    let modules = modules.map(|(path, module)| (path[path.len() - 1], Named::Module(module)));
    let items = fields(source.tree.root_node(), "item").into_iter();
    let items = items.zip(first..);
    let items = items.map(|(node, index)| (field(node, "name"), Named::Definition(Id(index))));
    let mut names = HashMap::new();
    for (name, named) in modules.chain(items) {
        if names.insert(source.text_of(name), named).is_some() {
            return Err(source.duplicate(name));
        }
    }
    Ok(names)
}

impl<'s> Known<'s> {
    /// The definition that a path names in a file, `area` or `shapes.area`. A file's own names hide the prelude's.
    pub fn named(&self, source: &Source, path: &[Node]) -> Option<Id> {
        match source.texts_of(path)[..] {
            [name] if self.is_free(source, name) => self.definition(PRELUDE, name),
            [name] => self.definition(&source.module, name),
            [module, name] => self.definition(self.module(source, module)?, name),
            _ => None,
        }
    }

    /// The module that a file imports by this name.
    fn module(&self, source: &Source, name: &str) -> Option<&str> {
        match self.names[&*source.module].get(name) {
            Some(Named::Module(module)) => Some(module),
            _ => None,
        }
    }

    fn definition(&self, module: &str, name: &str) -> Option<Id> {
        match self.names[module].get(name) {
            Some(Named::Definition(id)) => Some(*id),
            _ => None,
        }
    }

    /// Whether this is a name alone, or one that is reached through its module.
    pub fn is_name(&self, source: &Source, node: Node) -> bool {
        match path(node)[..] {
            [_] => true,
            [module, _] => self.module(source, source.text_of(module)).is_some(),
            _ => false,
        }
    }

    /// Whether the file has no use of its own for this name.
    pub fn is_free(&self, source: &Source, name: &str) -> bool {
        !self.names[&*source.module].contains_key(name)
    }

    /// The prelude's own, whatever a program names so.
    pub fn in_the_prelude(&self, name: &str) -> Id {
        self.definition(PRELUDE, name).unwrap()
    }

    pub fn signature(&self, id: Id) -> Option<&Signature<'s>> {
        self.signatures[id.0].as_ref()
    }

    pub fn is_of_the_prelude(&self, id: Id) -> bool {
        self.bindings[id.0].source.module == PRELUDE
    }

    /// The name as the file being elaborated writes it, once it imports the module.
    pub fn name_of(&self, id: Id) -> String {
        let Binding { source, node } = self.bindings[id.0];
        let name = source.text_of(field(node, "name"));
        match [PRELUDE, &self.source.module].contains(&&*source.module) {
            true => name.to_string(),
            false => {
                let module = source.path.file_stem().unwrap();
                format!("{}.{name}", module.display())
            }
        }
    }

    /// Whether the definition is still being elaborated, or one that reaches it and is reached from it is.
    pub fn is_open(&self, id: Id) -> bool {
        let mut open = self.open.iter().flat_map(|group| &group.members);
        open.any(|member| *member == id)
    }

    pub fn binding(&self, id: Id) -> Node<'s> {
        self.bindings[id.0].node
    }

    /// What a construction makes in an `impl` is functions, so it needs none of their results.
    pub fn is_constant(&self, id: Id) -> bool {
        let is_made = [kind::RECORD, kind::CONSTRUCTION].contains(&self.value(id).kind());
        let is_known = self.is_impl(id) && is_made;
        function_type(self.binding(id)).is_none() && self.data(id).is_none() && !is_known
    }

    pub fn is_impl(&self, id: Id) -> bool {
        self.binding(id).kind() == kind::IMPL
    }

    /// Those whose signature is read. The others are not there yet for the types in signatures.
    pub fn impls(&self) -> impl Iterator<Item = Id> {
        let ids = (0..self.bindings.len()).map(Id);
        ids.filter(|id| self.is_impl(*id) && self.signature(*id).is_some())
    }

    pub fn value(&self, id: Id) -> Node<'s> {
        field(self.binding(id), "value")
    }
}

/// Where a function states its packs and its result.
pub fn function_type(binding: Node) -> Option<Node> {
    Some(field(binding, "value")).filter(|it| it.kind() == kind::FUNCTION)
}

//
// Which definitions are types or give them, told from the syntax alone, since each is named before it is elaborated
//

pub fn builtin_type(name: &str) -> Option<Builtin> {
    let mut types = BUILTIN_TYPES.iter();
    types.find(|(other, _)| *other == name).map(|(_, it)| *it)
}

impl<'s> Known<'s> {
    /// The struct or the enum that this defines. Where it has parameters it is the body of a function.
    pub fn data(&self, id: Id) -> Option<Node<'s>> {
        let value = self.value(id);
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

    /// Whether this is written for a type, where it may also be for a fact: a name or a call of a type, and not a test.
    pub fn says_a_type(&self, node: Node<'s>, scope: &Scope) -> bool {
        let node = unparenthesised(node);
        let head = match node.kind() {
            kind::CALL => field(node, "function"),
            kind::FIELD if !self.is_name(self.source, node) => field(node, "receiver"),
            _ => node,
        };
        if !self.is_name(self.source, head) {
            return [kind::FN, kind::STRUCT, kind::ENUM, kind::INT].contains(&node.kind());
        }
        let path = path(head);
        if let Some((_, ty)) = scope.local(self.source.text_of(path[0])) {
            return ty == Value::Type;
        }
        let id = self.named(self.source, &path);
        let function = id.filter(|id| function_type(self.binding(*id)).is_some());
        function.is_none_or(|id| self.gives_a_type(id))
    }

    pub fn is_type_of_types(&self, source: &Source, node: Node) -> bool {
        source.text_of(node) == "Type" && self.is_free(source, "Type")
    }
}

//
// Types, and the values that they have
//

impl Definitions for Known<'_> {
    fn name(&self, id: Id) -> String {
        self.name_of(id)
    }

    fn round(&self, id: Id, _: usize) -> Vec<usize> {
        self.signature(id).unwrap().round()
    }

    fn what(&self, id: Id) -> &What {
        let definition = self.definitions[id.0].as_ref();
        &definition.expect("it is elaborated when it is named").what
    }

    /// One in a group that is not complete reaches itself, though it is not marked so yet: only what is being elaborated
    /// joins a group with it.
    fn is_opaque(&self, id: Id) -> bool {
        self.is_open(id) || self.what(id).is_opaque()
    }
}

impl<'s> Known<'s> {
    /// Whether the type is a typeclass at types of values that run.
    pub fn is_instance_type(&self, ty: &Value) -> bool {
        match ty {
            Value::Data(id, arguments) => {
                let is_struct = self.data(*id).is_some_and(|it| it.kind() == kind::STRUCT);
                is_struct
                    && self.is_class(*id)
                    && !arguments.iter().any(|it| self.holds_a_function(it))
            }
            _ => false,
        }
    }

    /// A module may give an instance of its own class, or of any at a type of its own. The type of an operator's result
    /// does not count, so that no module says what `n * 2` is for a type of another.
    pub fn may_give(&self, id: Id, class: &Value) -> bool {
        let module_of = |id: Id| &self.bindings[id.0].source.module;
        let is_own = |other: Id| module_of(other) == module_of(id);
        let names_its_own = |ty: &Value| matches!(ty, Value::Data(id, _) if is_own(*id));
        let (class, arguments) = class.data();
        let count = match self.is_of_the_prelude(class) {
            true => arguments.len().min(2),
            false => arguments.len(),
        };
        let mut counted = arguments[..count].iter();
        is_own(class) || counted.any(|ty| ty.any(&names_its_own))
    }

    /// Whether a value of this type would have a function in it, which nothing can hold when the program runs. A field
    /// is a function itself or holds none, so this need not look further than the type and its arguments.
    pub fn holds_a_function(&self, ty: &Value) -> bool {
        ty.any(&|part| match part {
            Value::Fn(..) => true,
            Value::Data(id, _) => self.is_class(*id),
            _ => false,
        })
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
            .map(|(number, field)| (number, evaluate(self, &field.ty, &bound(arguments))))
            .ok_or_else(|| {
                let message = format!("`{}` has no field `{text}`", self.name_of_case(id, case));
                self.source.report("unknown-field", name, message)
            })
    }

    /// The definition of the type, which must be a struct or an enum, whichever is asked for.
    pub fn data_of(&self, ty: &Value, wanted: &str, node: Node) -> Result<Id, Diagnostic> {
        let is_wanted = |id| self.data(id).is_some_and(|it| it.kind() == wanted);
        match ty {
            Value::Data(id, _) if is_wanted(*id) => Ok(*id),
            Value::Unknown(_) => Err(self.cannot_infer(node)),
            _ => {
                let wanted = if wanted == kind::STRUCT {
                    "a struct"
                } else {
                    "an enum"
                };
                let message = format!("`{}` is not {wanted}", written(self, ty));
                Err(self.source.report("type-mismatch", node, message))
            }
        }
    }

    /// A value of the type, for the kernel alone: a variable in scope, or else a function that gives one, or one of the
    /// first case whose fields all have one. A type that this is `inside` of has none yet.
    pub fn witness(&self, ty: &Value, scope: &mut Scope, inside: &[Value]) -> Option<Term> {
        // A fact in scope is no proof of another.
        let is_one = |other: &Value| *ty != Value::Fact && other == ty;
        if let Some(variable) = scope.nearest(is_one) {
            return Some(variable);
        }
        match ty {
            Value::Builtin(Builtin::I32) => Some(Term::Number(0, Builtin::I32)),
            Value::Builtin(Builtin::Bool) => Some(Term::Bool(false)),
            Value::Builtin(Builtin::Text) => Some(Term::Text(String::new())),
            Value::Builtin(Builtin::Unit) => Some(Term::Unit),
            Value::Data(..) if inside.contains(ty) => None,
            Value::Data(id, _) => {
                let inside = [inside, std::slice::from_ref(ty)].concat();
                let mut cases = 0..self.cases(*id).len();
                cases.find_map(|case| {
                    let fields = field_types(self, ty, case);
                    let of = Box::new(scope.read_back(ty));
                    let fields = fields
                        .iter()
                        .map(|field| self.witness(field, scope, &inside));
                    Some(Term::Make(of, case, fields.collect::<Option<_>>()?))
                })
            }
            Value::Fn(taken, result) => {
                let outside = scope.variables.len();
                let types = read_back_each(taken, outside);
                let taken = taken.iter().map(|ty| ("_", ty.clone()));
                scope.variables.extend(taken);
                let result = self.witness(result, scope, inside);
                scope.variables.truncate(outside);
                Some(Term::Lambda(types, Box::new(result?)))
            }
            Value::Variable(..) | Value::Fact => None,
            _ => unreachable!("no function gives this"),
        }
    }

    /// Whether a fact that the function asks for names this parameter. Until the function is complete it may call itself only on
    /// a part, so then nothing takes the place of what it is given.
    pub fn is_in_a_fact(&self, function: Id, number: usize) -> bool {
        let names = |(place, (_, ty)): (usize, &(Parameter, Term))| {
            if !matches!(ty, Term::Same(_)) {
                return false;
            }
            let variable = |index| Value::Variable(place - 1 - index, "".into());
            let is_it = |it: &Value| matches!(it, Value::Variable(place, _) if *place == number);
            let taken = Cell::new(0);
            let fact = work_out(self, Extent::AsWritten, &taken, |by| {
                by.value(ty, &variable)
            });
            fact.is_none_or(|fact| fact.any(&is_it))
        };
        let signature = self.signature(function).unwrap();
        self.is_open(function) || signature.parameters.iter().enumerate().any(names)
    }

    /// The type of a value, where `variable` says that of each variable. What an arm binds has none here, nor has a type of
    /// types or a proof.
    pub fn type_of(&self, value: &Value, variable: &dyn Fn(usize) -> Value) -> Option<Value> {
        Some(match value {
            Value::Unknown(_) => Value::Type,
            Value::Variable(place, _) => variable(*place),
            Value::Number(_, ty) => Value::Builtin(*ty),
            Value::Bool(_) => Value::Builtin(Builtin::Bool),
            Value::Text(_) => Value::Builtin(Builtin::Text),
            Value::Unit => Value::Builtin(Builtin::Unit),
            Value::Make(of, ..) => (**of).clone(),
            Value::Match { result, .. } => (**result).clone(),
            Value::Field(_, of, number) => {
                let of = self.type_of(of, variable)?;
                field_types(self, &of, 0).swap_remove(*number)
            }
            Value::Call(function, given) => match &**function {
                Value::Function(id) => {
                    let result = &self.signature(*id).unwrap().result;
                    evaluate(self, result, &bound(given))
                }
                function => match self.type_of(function, variable)? {
                    Value::Fn(_, result) => *result,
                    _ => unreachable!("only a function is called"),
                },
            },
            _ => return None,
        })
    }
}

//
// Diagnostics
//

impl<'s> Known<'s> {
    pub fn mismatch(&self, node: Node, expected_type: &Value) -> Diagnostic {
        let (written, expected) = (self.source.text_of(node), written(self, expected_type));
        let message = match *expected_type {
            Value::Type => format!("`{written}` is not a type"),
            Value::Same(_) => format!("`{written}` shows no fact, and one is to be shown here"),
            Value::Unknown(_) => format!("`{written}` is no value, and one is to stand here"),
            _ => format!("`{written}` is not of type `{expected}`"),
        };
        self.source.report("type-mismatch", node, message)
    }

    /// No value of the running program has a function in it yet.
    pub fn runs(&self, node: Node, ty: &Value) -> Result<(), Diagnostic> {
        match self.holds_a_function(ty) {
            true => Err(self.source.not_yet(node)),
            false => Ok(()),
        }
    }

    /// `id` is `argument-count` or `parameter-count`.
    pub fn count(
        &self,
        id: &'static str,
        node: Node,
        function: Node,
        wanted: usize,
        count: usize,
    ) -> Result<(), Diagnostic> {
        if count == wanted {
            return Ok(());
        }
        let (name, what) = (
            self.source.text_of(function),
            &id[..id.len() - "-count".len()],
        );
        let message = format!("the number of {what}s of `{name}` is {wanted}, not {count}");
        Err(self.source.report(id, node, message))
    }

    /// Why a goal that looks plain is not worked out.
    pub fn note_on(&self, goal: &[Value]) -> String {
        let is_opaque = |it: &Value| matches!(it, Value::Function(id) if self.is_opaque(*id));
        let Some(Value::Function(id)) = goal.iter().find_map(|it| it.find(&is_opaque)) else {
            return String::new();
        };
        let name = self.name_of(*id);
        match self.is_open(*id) {
            true => format!("; `{name}` is not worked out before its definition is complete"),
            false => format!(
                "; `{name}` reaches itself, and is worked out only if it is a function that calls itself only by its name, at the same types, with a field from a `match` on a parameter in that parameter's place"
            ),
        }
    }

    pub fn cannot_infer(&self, node: Node) -> Diagnostic {
        let written = self.source.text_of(node);
        let message = format!("nothing says of which type `{written}` is");
        self.source.report("cannot-infer", node, message)
    }

    pub fn unsolved(&self, unknown: &Unknown) -> Diagnostic {
        let (parameter, written) = (unknown.parameter, self.source.text_of(unknown.node));
        let message = format!("nothing says what `{parameter}` is in `{written}`");
        self.source.report("cannot-infer", unknown.node, message)
    }

    pub fn name_of_case(&self, id: Id, case: usize) -> String {
        let (of, case) = (self.name_of(id), &self.cases(id)[case].name);
        match self.data(id).map(|it| it.kind()) {
            Some(kind::ENUM) => format!("{of}.{case}"),
            _ => of,
        }
    }
}
