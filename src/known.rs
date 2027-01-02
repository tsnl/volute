use std::cell::Cell;
use std::collections::{HashMap, HashSet};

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
    /// The nodes of the syntax trees that are a step, and those that are one or have one in them.
    steps: HashSet<usize>,
    with_steps: HashSet<usize>,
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
        let mut known = Known {
            source: modules.last().unwrap(),
            names,
            steps: HashSet::new(),
            with_steps: HashSet::new(),
            signatures: bindings.iter().map(|_| None).collect(),
            definitions: bindings.iter().map(|_| None).collect(),
            open: Vec::new(),
            bindings,
        };
        for binding in known.bindings.clone() {
            known.find_steps(binding, &mut Vec::new());
        }
        Ok(known)
    }

    pub fn main(&self) -> Result<Id, Diagnostic> {
        let main = self.definition(GIVEN, "main");
        let main = main.filter(|id| !self.is_impl(*id));
        let Some((main, signature)) = main.and_then(|id| Some((id, self.signature(id)?))) else {
            let message = "no function `main` is defined".to_string();
            let file = self.source.tree.root_node();
            return Err(self.source.report("missing-main", file, message));
        };
        let function = function_type(self.binding(main)).unwrap();
        let mut packs = ["round", "inferred"]
            .iter()
            .filter_map(|pack| function.child_by_field_name(pack));
        if let Some(parameter) = packs.find_map(|pack| pack.child_by_field_name("param")) {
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
// Steps
//

impl<'s> Known<'s> {
    pub fn is_step(&self, node: Node) -> bool {
        self.steps.contains(&node.id())
    }

    pub fn has_step(&self, node: Node) -> bool {
        self.with_steps.contains(&node.id())
    }

    /// `locals` are the parameters in scope. A program may be named as one of them, and other locals are not called.
    fn find_steps(&mut self, Binding { source, node }: Binding<'s>, locals: &mut Vec<&'s str>) {
        let outside = locals.len();
        let children: Vec<Node> = node.children(&mut node.walk()).collect();
        for node in children.iter().copied() {
            self.find_steps(Binding { source, node }, locals);
            let parameters = fields(node, "param").into_iter();
            let named = parameters.filter_map(|it| it.child_by_field_name("name"));
            locals.extend(named.map(|name| source.text_of(name)));
        }
        locals.truncate(outside);
        if self.calls_a_program(source, node, locals) {
            self.steps.insert(node.id());
        }
        if self.is_step(node) || children.iter().any(|it| self.has_step(*it)) {
            self.with_steps.insert(node.id());
        }
    }

    fn calls_a_program(&self, source: &Source, node: Node, locals: &[&str]) -> bool {
        let called = node.child_by_field_name("function");
        let called = called.filter(|_| node.kind() == kind::CALL);
        let path = called.map_or(vec![], path);
        let is_local = |name: &Node| locals.contains(&source.text_of(*name));
        let id = self.named(source, &path);
        let id = id.filter(|_| !path.first().is_some_and(is_local));
        let function = id.and_then(|id| function_type(self.binding(id)));
        function.is_some_and(|it| it.child_by_field_name("handlers").is_some())
    }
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

    /// Whether this is written for a type, where it may also be for a fact. A number is for no fact.
    pub fn says_a_type(&self, node: Node<'s>, scope: &Scope) -> bool {
        let (mut source, mut node, mut scope) = (self.source, node, Some(scope));
        // One that is only a name of another says what that does. Those in a cycle are reported when they are defined.
        for _ in 0..self.bindings.len() {
            node = unparenthesised(node);
            let head = match node.kind() {
                kind::CALL => field(node, "function"),
                kind::FIELD if !self.is_name(source, node) => field(node, "receiver"),
                kind::IF => {
                    node = field(node, "consequence");
                    continue;
                }
                _ => node,
            };
            if !self.is_name(source, head) {
                return [kind::FN, kind::STRUCT, kind::ENUM, kind::INT].contains(&node.kind());
            }
            let path = path(head);
            if let Some((_, ty)) = scope.and_then(|it| it.local(source.text_of(path[0]))) {
                return ty == Value::Type;
            }
            let Some(id) = self.named(source, &path) else {
                return true;
            };
            let binding = self.binding(id);
            if function_type(binding).is_some() {
                return self.gives_a_type(id);
            }
            (source, scope) = (self.bindings[id.0].source, None);
            if let Some(stated) = binding.child_by_field_name("type") {
                return self.is_type_of_types(source, stated);
            }
            node = self.value(id);
        }
        true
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

    fn is_box(&self, id: Id) -> bool {
        id == self.in_the_prelude("Arc")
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
            .ok_or_else(|| self.unknown_field(id, case, name))
    }

    /// The definition of the type, which must be a struct or an enum, whichever is asked for.
    pub fn data_of(&self, ty: &Value, wanted: &str, node: Node) -> Result<Id, Diagnostic> {
        let is_wanted =
            |id| !self.is_box(id) && self.data(id).is_some_and(|it| it.kind() == wanted);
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
    /// first case whose fields all have one. A type that this is `inside` of has none yet. To the kernel a box is what
    /// it holds, so a value of either is one of the other.
    pub fn witness(&self, ty: &Value, scope: &mut Scope, inside: &[Value]) -> Option<Term> {
        let ty = self.unboxed(ty);
        // A fact in scope is no proof of another.
        let is_one = |other: &Value| *ty != Value::Fact && self.unboxed(other) == ty;
        if let Some(variable) = scope.nearest(is_one) {
            return Some(variable.term);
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
                field_types(self, self.unboxed(&of), 0).swap_remove(*number)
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

    fn unboxed<'v>(&self, ty: &'v Value) -> &'v Value {
        match ty {
            Value::Data(id, held) if self.is_box(*id) => self.unboxed(&held[0]),
            ty => ty,
        }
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

    pub fn no_test(&self, statement: Node) -> Diagnostic {
        let message = format!(
            "`{}` states that two values are one, and is no value itself: `==` tests it, and `:=` names a value",
            self.source.text_of(statement)
        );
        self.source.report("type-mismatch", statement, message)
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

    /// `why` says what came of looking for the proof.
    pub fn unproved(&self, node: Node, id: Id, fact: &Parameter, why: &str) -> Diagnostic {
        let (name, source) = (self.name_of(id), self.bindings[id.0].source);
        let fact = source.text_of(fact.ty);
        let message = format!("`{name}` asks for `{fact}`, {why}");
        self.source.report("unproved-fact", node, message)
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

    pub fn unshown(&self, node: Node, why: &str) -> Diagnostic {
        let message = format!("a fact is to be shown, {why}");
        self.source.report("unproved-fact", node, message)
    }

    pub fn unstated(&self, node: Node) -> Diagnostic {
        let call = self.source.text_of(node);
        let message = format!("nothing states the fact that the arm or block with `{call}` shows");
        self.source.report("cannot-infer", node, message)
    }

    pub fn not_a_class(&self, stated: Node, ty: &Value) -> Diagnostic {
        let message = format!("`{}` is not a typeclass", written(self, ty));
        self.source.report("type-mismatch", stated, message)
    }

    pub fn foreign_impl(&self, stated: Node, class: &Value) -> Diagnostic {
        let its_own = match self.is_of_the_prelude(class.data().0) {
            true => "the type of an operand",
            false => "a type that it takes",
        };
        let message = format!(
            "an `impl` of `{}` belongs in the module of its class or of {its_own}",
            written(self, class)
        );
        self.source.report("foreign-impl", stated, message)
    }

    pub fn not_in_the_result(&self, parameter: &Parameter, id: Id) -> Diagnostic {
        let (name, of) = (parameter.name, self.name_of(id));
        let message = format!("no use of `{of}` says what `{name}` is, which its type leaves out");
        self.source.report("cannot-infer", parameter.node, message)
    }

    /// `class` is what an instance would have to be, of an operator's class.
    pub fn no_operator(&self, node: Node, class: &Value) -> Diagnostic {
        let symbol = self.source.text_of(field(node, "operator"));
        let (_, arguments) = class.data();
        let operands = arguments.iter().take(2);
        let mut operands: Vec<_> = operands
            .map(|ty| format!("`{}`", written(self, ty)))
            .collect();
        operands.dedup();
        let (operands, class) = (operands.join(" and "), written(self, class));
        let message = format!("`{symbol}` does not take {operands}: no `impl` gives `{class}`");
        self.source.report("no-instance", node, message)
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

    pub fn not_applied(&self, node: Node, id: Id) -> Diagnostic {
        if !self.gives_a_type(id) {
            return self.source.not_yet(node);
        }
        let name = self.name_of(id);
        let message = format!("`{name}` is not a type until it is given its arguments");
        self.source.report("type-mismatch", node, message)
    }

    pub fn unknown_name(&self, path: &[Node]) -> Diagnostic {
        let (source, names) = (self.source, self.source.texts_of(path));
        let is_module = self.module(source, names[0]).is_some();
        let unknown = |node, message| source.report("unknown-name", node, message);
        let mismatch = |message| source.report("type-mismatch", path[0], message);
        match names[..] {
            [module, name] if is_module => {
                unknown(path[1], format!("nothing in `{module}` is named `{name}`"))
            }
            [module] if is_module => {
                mismatch(format!("`{module}` is a module: write `{module}.name`"))
            }
            ["Type"] => source.not_yet(path[0]),
            ["IO"] => mismatch("`IO` is a handler's type, which only `[...]` asks for".to_string()),
            ["extern"] => {
                mismatch("`extern` is called, and its call is a function's whole body".to_string())
            }
            _ => unknown(
                path[0],
                format!("nothing here is named `{}`", names.join(".")),
            ),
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
        let (name, ty) = (self.name_of(id), written(self, result));
        let why = match result {
            Value::Fact => "so it proves nothing".to_string(),
            _ => format!("and `{ty}` has no value"),
        };
        let message = format!("nothing says that `{name}` ends, {why}");
        let result = self.value(id).child_by_field_name("result");
        let node = result.unwrap_or_else(|| field(self.binding(id), "type"));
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
        let case = &self.source.text[of.end_byte()..node.end_byte()];
        let message = format!("write `{name}{case}`, not `{written}`");
        self.source.report("type-mismatch", node, message)
    }

    /// The type of a field of `id` has `held` in it.
    pub fn changed_parameters(&self, stated: Node, id: Id, held: &Value) -> Diagnostic {
        let (name, held) = (self.name_of(id), written(self, held));
        let message = format!(
            "`{name}` holds `{held}`: a type holds itself, or one that holds it back, only at its own parameters"
        );
        self.source.report("changed-parameters", stated, message)
    }

    /// Two types name each other, though what one says of the other may come to nothing of it.
    pub fn unlike_parameters(&self, id: Id, group: &Group) -> Diagnostic {
        let [name, first] = [id, group.members[0]].map(|id| self.name_of(id));
        let message =
            format!("`{first}` and `{name}` name each other, so they take the same parameters");
        let node = field(self.binding(id), "name");
        self.source.report("changed-parameters", node, message)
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
        let name = self.name_of(needed);
        // A function may reach itself, but not in a fact that it asks for or gives.
        let message = match self.signature(needed) {
            Some(it) if !it.is_whole() => {
                format!("a fact in the type of `{name}` needs `{name}` itself{cycle}")
            }
            _ => format!("`{name}` needs itself{cycle}"),
        };
        self.source.report("definition-cycle", node, message)
    }

    pub fn name_of_case(&self, id: Id, case: usize) -> String {
        let (of, case) = (self.name_of(id), &self.cases(id)[case].name);
        match self.data(id).map(|it| it.kind()) {
            Some(kind::ENUM) => format!("{of}.{case}"),
            _ => of,
        }
    }
}
