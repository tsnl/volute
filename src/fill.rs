use std::collections::HashMap;

use tree_sitter::Node;

use crate::core::{Builtin, Definitions, Id, Term};
use crate::eval::{evaluate, fields as field_types, written};
use crate::known::{Group, Known};
use crate::prove::Here;
use crate::report::Diagnostic;
use crate::scope::{Body, Scope, Typed};
use crate::search::Search;
use crate::signature::{Pack, Parameter, Signature, bound_types};
use crate::syntax::{field, kind, path};
use crate::unify::Unknowns;

//
// Public API
//

/// What goes through the tree, and all that it knows on the way. What is here is told what the parts of an
/// expression are, and goes into none: `walk` does.
pub struct Elaborator<'s> {
    pub known: Known<'s>,
    pub groups: Vec<Vec<Id>>,
    pub scope: Scope<'s>,
    pub unknowns: Unknowns<'s>,
    /// This goes through the tree of a definition. It is `walk`'s.
    define: Define<'s>,
}

type Define<'s> = fn(&mut Elaborator<'s>, Id) -> Result<(), Diagnostic>;

impl<'s> Elaborator<'s> {
    pub fn new(known: Known<'s>, define: Define<'s>) -> Self {
        Elaborator {
            known,
            groups: Vec::new(),
            scope: Scope::default(),
            unknowns: Unknowns::default(),
            define,
        }
    }

    pub fn text(&self, node: Node) -> &'s str {
        self.known.source.text_of(node)
    }

    pub fn error<T>(
        &self,
        id: &'static str,
        node: Node,
        message: impl Into<String>,
    ) -> Result<T, Diagnostic> {
        Err(self.known.source.report(id, node, message.into()))
    }

    pub fn not_yet<T>(&self, node: Node) -> Result<T, Diagnostic> {
        Err(self.known.source.not_yet(node))
    }

    /// This node names the definition, or search finds it there.
    pub fn reach(&mut self, id: Id, node: Node<'s>) -> Result<(), Diagnostic> {
        let is_member = |group: &Group| group.members.contains(&id);
        match self.known.open.iter().position(is_member) {
            Some(start) => self.join(start, node),
            None if self.known.definitions[id.0].is_none() => (self.define)(self, id),
            None => Ok(()),
        }
    }

    /// Makes one group of the open ones from `start` on. Only structs and enums, and functions that give values, may
    /// reach themselves. And no fact that a function asks for or gives may be about that function.
    fn join(&mut self, start: usize, node: Node) -> Result<(), Diagnostic> {
        let joined = self.known.open.drain(start..);
        let members: Vec<Id> = joined.flat_map(|group| group.members).collect();
        let is_unread = |id| self.known.signature(id).is_some_and(|it| !it.is_whole());
        let needs_a_value = |id: &&Id| {
            let is_second_name = self.known.gives_a_type(**id) && self.known.data(**id).is_none();
            self.known.is_constant(**id) || is_second_name || is_unread(**id)
        };
        if let Some(needed) = members.iter().find(needs_a_value) {
            let names = members
                .iter()
                .map(|id| format!("`{}`", self.known.name(*id)));
            let (names, needed) = (names.collect::<Vec<_>>(), self.known.name(*needed));
            let message = match names.len() {
                1 => format!("`{needed}` needs itself"),
                _ => format!(
                    "`{needed}` needs itself, in a cycle of {}",
                    names.join(", ")
                ),
            };
            return self.error("definition-cycle", node, message);
        }
        self.known.open.push(Group {
            members,
            reaches_itself: true,
        });
        Ok(())
    }

    /// A value of the type that the function gives, under its parameters. Nothing is in scope yet.
    pub fn witness(&mut self, id: Id, signature: &Signature<'s>) -> Result<Term, Diagnostic> {
        self.scope.count = signature.parameters.len();
        for (number, (parameter, ty)) in signature.parameters.iter().enumerate() {
            self.enter_parameter(number, parameter, ty);
        }
        let result = self.value_of(&signature.result);
        let found = self.known.witness(&result, &mut self.scope, &[]);
        let node = self.known.value(id).child_by_field_name("result");
        let node = node.unwrap_or_else(|| field(self.known.binding(id), "type"));
        let name = self.known.name(id);
        let message = format!("nothing says that `{name}` ends, or that its type has a value");
        found.map_or_else(|| self.error("may-be-empty", node, message), Ok)
    }
}

//
// Types, and the variables that have them
//

impl<'s> Elaborator<'s> {
    pub fn value_of(&self, ty: &Term) -> Term {
        evaluate(&self.known, ty, &|_| None)
    }

    /// Search finds the instances that a function asks it for, and proofs start from the facts.
    pub fn enter_parameter(&mut self, number: usize, parameter: &Parameter<'s>, ty: &Term) {
        let _ = (self.scope).add_parameter(number, parameter.name, ty.clone());
        match ty {
            Term::Same(_) => self.scope.learn(ty.clone()),
            Term::Data(..) if parameter.pack == Pack::Inferred => self.scope.offered.push(number),
            _ => {}
        }
    }

    /// The definition that this path names, where no local hides it.
    pub fn named(&self, path: &[Node]) -> Option<Id> {
        let named = self.known.named(self.known.source, path);
        named.filter(|_| !self.is_local(path[0]))
    }

    /// Whether this is a name alone, or one that is reached through its module.
    pub fn is_name(&self, node: Node) -> bool {
        let is_name = self.known.is_name(self.known.source, node);
        is_name && (node.kind() == kind::NAME || !self.is_local(path(node)[0]))
    }

    pub fn is_local(&self, name: Node) -> bool {
        self.scope.local(self.known.source.text_of(name)).is_some()
    }

    /// The struct or the enum that this path names.
    pub fn data_at(&self, path: &[Node]) -> Option<Id> {
        self.named(path).filter(|id| self.known.data(*id).is_some())
    }

    /// Elaborates a term under these variables, with all that it binds in front of it.
    pub fn under(
        &mut self,
        variables: impl IntoIterator<Item = (&'s str, Term)>,
        elaborate: impl FnOnce(&mut Self) -> Result<Typed, Diagnostic>,
    ) -> Result<Body, Diagnostic> {
        let outer = self.scope.enter();
        let variables = variables.into_iter();
        let count = variables.map(|(name, ty)| self.scope.add(name, ty)).count();
        let typed = elaborate(self)?;
        Ok(self.scope.leave(outer, count, typed))
    }

    /// The type, once it is made one with what is expected.
    pub fn expect(
        &mut self,
        node: Node,
        expected: Option<&Term>,
        ty: &Term,
    ) -> Result<Term, Diagnostic> {
        match expected {
            Some(expected) if !self.unknowns.unify(expected, ty) => {
                let expected = self.unknowns.solved(expected);
                Err(self.known.mismatch(node, &expected))
            }
            _ => Ok(self.unknowns.solved(ty)),
        }
    }

    /// What a statement leaves out, the statement says.
    pub fn settled<T>(
        &mut self,
        elaborate: impl FnOnce(&mut Self) -> Result<T, Diagnostic>,
    ) -> Result<T, Diagnostic> {
        let before = self.unknowns.count();
        let settled = elaborate(self)?;
        match self.unknowns.unsolved(before) {
            Some(unknown) => Err(self.known.unsolved(unknown)),
            None => Ok(settled),
        }
    }

    /// Whether a function may stand here, or a struct of functions. The program that runs has neither, so one is only
    /// written in an `impl`, or named where its type is asked for.
    pub fn is_known_there(&self, node: Node, expected: Option<&Term>) -> bool {
        let is_asked_for = |ty| self.known.holds_a_function(&self.unknowns.solved(ty));
        let may_be_one = self.is_name(node) || node.kind() == kind::FIELD_FUNCTION;
        may_be_one && expected.is_some_and(is_asked_for)
    }
}

//
// Calls: what no one wrote
//

impl<'s> Elaborator<'s> {
    /// The call of a function with what it takes: the types, what is `given` for the others of the round pack, and what
    /// no one wrote.
    pub fn applied(
        &mut self,
        node: Node<'s>,
        id: Id,
        signature: &Signature<'s>,
        types: &[Option<Term>],
        mut given: HashMap<usize, Term>,
    ) -> Result<Term, Diagnostic> {
        let io = Term::Builtin(Builtin::Io);
        let mut arguments = Vec::new();
        for (place, (parameter, ty)) in signature.parameters.iter().enumerate() {
            arguments.push(match (&types[place], parameter.pack) {
                (Some(ty), _) => ty.clone(),
                (None, Pack::Round(number)) => given.remove(&number).unwrap(),
                (None, Pack::Handlers) => self.scope.nearest(|ty| *ty == io).unwrap(),
                (None, Pack::Inferred) if matches!(ty, Term::Same(_)) => {
                    self.proof(node, id, &arguments)?
                }
                (None, Pack::Inferred) => {
                    let ty = evaluate(&self.known, ty, &bound_types(&types[..place]));
                    self.found(node, |search| search.instance(&ty))?
                }
            });
        }
        Ok(match self.known.data(id) {
            Some(_) => Term::Data(id, arguments.into()),
            None => Term::Call(Term::Global(id).into(), arguments.into()),
        })
    }

    /// An instance that search finds here.
    pub fn found(
        &mut self,
        node: Node<'s>,
        find: impl FnOnce(&mut Search<'_, 's>) -> Result<Term, Diagnostic>,
    ) -> Result<Term, Diagnostic> {
        let mut search = Search::new(&self.known, &self.scope, &mut self.unknowns, node);
        let instance = find(&mut search)?;
        self.with_proofs(node, instance)
    }

    /// The instance, once each `impl` in it is elaborated, with the proof of each fact that they ask for.
    fn with_proofs(&mut self, node: Node<'s>, instance: Term) -> Result<Term, Diagnostic> {
        let Term::Call(function, given) = instance else {
            return Ok(instance);
        };
        self.reach(function.global(), node)?;
        let mut arguments = Vec::new();
        for argument in given.iter() {
            arguments.push(match argument {
                Term::Same(_) => self.proof(node, function.global(), &arguments)?,
                argument => self.with_proofs(node, argument.clone())?,
            });
        }
        Ok(Term::Call(function, arguments.into()))
    }
}

//
// Facts: what a lemma's call says, and the proofs that no one wrote
//

impl<'s> Elaborator<'s> {
    /// The value of a type that stands here. A fact stays as it is written: only `prove` works one out.
    pub fn stated(&self, node: Node<'s>, ty: &Term) -> Result<Term, Diagnostic> {
        match ty {
            Term::Same(_) => self.said(node, ty),
            ty => Ok(self.value_of(ty)),
        }
    }

    pub fn said(&self, node: Node<'s>, fact: &Term) -> Result<Term, Diagnostic> {
        let said = self.here().said(fact);
        let message =
            "this fact is too long to write out: name the value that it is about in a step before";
        said.map_or_else(|| self.error("unproved-fact", node, message), Ok)
    }

    /// The proof of a fact, from what is known here.
    pub fn search(&self, node: Node<'s>, goal: &Term) -> Result<Typed, Diagnostic> {
        match self.here().proof(goal) {
            Ok(proof) => Ok((proof, goal.clone())),
            Err(why) => self.error(
                "unproved-fact",
                node,
                format!("a fact is to be shown, {why}"),
            ),
        }
    }

    /// The proof of the fact that a definition asks for after these arguments.
    fn proof(&self, node: Node<'s>, id: Id, arguments: &[Term]) -> Result<Term, Diagnostic> {
        let signature = self.known.signature(id).unwrap();
        let (parameter, fact) = &signature.parameters[arguments.len()];
        let fact = signature.about(fact, arguments);
        self.here().proof(&fact).or_else(|why| {
            let (name, source) = (self.known.name(id), self.known.bindings[id.0].source);
            let asked = source.text_of(parameter.ty);
            let message = format!("`{name}` asks for `{asked}`, {why}");
            self.error("unproved-fact", node, message)
        })
    }

    fn here(&self) -> Here<'_, 's> {
        Here {
            known: &self.known,
            scope: &self.scope,
            unknowns: &self.unknowns,
        }
    }
}

//
// Operators: each is a function of a class of the prelude's, but for `and` and `or`
//

/// The operator, how many operands it has, its class, and which of the class's functions it is.
const OPERATORS: [(&str, usize, &str, usize); 16] = [
    ("+", 2, "Add", 0),
    ("-", 2, "Sub", 0),
    ("*", 2, "Mul", 0),
    ("/", 2, "Quo", 0),
    ("%", 2, "Rem", 0),
    ("&", 2, "BitAnd", 0),
    ("|", 2, "BitOr", 0),
    ("^", 2, "BitXor", 0),
    ("<<", 2, "Shl", 0),
    (">>", 2, "Shr", 0),
    ("==", 2, "Eq", 0),
    ("<", 2, "Ord", 0),
    ("<=", 2, "Ord", 1),
    ("-", 1, "Neg", 0),
    ("!", 1, "Not", 0),
    ("~", 1, "BitNot", 0),
];

impl<'s> Elaborator<'s> {
    /// Calls the function that an operator is, of the instance for its operands' types. What is expected of the result
    /// takes part in the search where an instance gives it.
    pub fn call_operator(
        &mut self,
        node: Node<'s>,
        symbol: &str,
        operands: Vec<Term>,
        mut types: Vec<Term>,
        expected: Option<&Term>,
    ) -> Result<Typed, Diagnostic> {
        let (class, function) = self.class_of(symbol, operands.len());
        let wanted = match self.takes_one_type(class) {
            true => Term::Data(class, [types.swap_remove(0)].into()),
            false => {
                let with = |result| Term::Data(class, [&types[..], &[result]].concat().into());
                let expected = expected.map(|it| with(it.clone()));
                let expected = expected.filter(|it| self.has_offer(node, it));
                expected.unwrap_or_else(|| with(self.unknowns.add("the result", node)))
            }
        };
        if !self.has_offer(node, &wanted) {
            let wanted = self.unknowns.solved(&wanted);
            let (_, operands) = wanted.data();
            let operands = operands.iter().take(2);
            let mut operands: Vec<String> = operands
                .map(|ty| format!("`{}`", written(&self.known, ty)))
                .collect();
            operands.dedup();
            let (operands, class) = (operands.join(" and "), written(&self.known, &wanted));
            let symbol = self.text(field(node, "operator"));
            let message = format!("`{symbol}` does not take {operands}: no `impl` gives `{class}`");
            return self.error("no-instance", node, message);
        }
        let instance = self.found(node, |search| search.instance(&wanted))?;
        let wanted = self.unknowns.solved(&wanted);
        let types = field_types(&self.known, &wanted, 0);
        let Term::Fn(.., result) = &types[function] else {
            unreachable!("an operator is a function of its class")
        };
        let function = Term::Field(class, instance.into(), function);
        let call = Term::Call(function.into(), operands.into());
        Ok((call, (**result).clone()))
    }

    /// Its class, and which of the class's functions it is.
    pub fn class_of(&self, symbol: &str, operands: usize) -> (Id, usize) {
        let mut rows = OPERATORS.iter();
        let row = rows.find(|(other, count, ..)| (*other, *count) == (symbol, operands));
        let (.., class, function) = row.expect("each operator of the grammar has a row");
        (self.known.in_the_prelude(class), *function)
    }

    pub fn takes_one_type(&self, class: Id) -> bool {
        let class = self.known.signature(class);
        class.unwrap().parameters.len() == 1
    }

    fn has_offer(&mut self, node: Node<'s>, wanted: &Term) -> bool {
        Search::new(&self.known, &self.scope, &mut self.unknowns, node).has_offer(wanted)
    }
}
