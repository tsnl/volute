use tree_sitter::Node;

use crate::core::{Builtin, Id, Term};
use crate::eval::{Extent, evaluate, fields as field_types, read_back_each};
use crate::known::{Group, Known};
use crate::prove::Prover;
use crate::report::Diagnostic;
use crate::scope::{Form, Learned, Operand, Scope, Typed, Variable};
use crate::search::Search;
use crate::signature::{Pack, Parameter, Signature, bound_types};
use crate::syntax::{kind, path};
use crate::unify::Unknowns;
use crate::value::Value;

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
            return Err(self.known.cycle(node, *needed, &members));
        }
        self.known.open.push(Group {
            members,
            reaches_itself: true,
        });
        Ok(())
    }

    /// A value of the type that the function gives, under its parameters. Nothing is in scope yet.
    pub fn witness(&mut self, id: Id, signature: &Signature<'s>) -> Result<Term, Diagnostic> {
        for (parameter, stated) in &signature.parameters {
            self.enter_parameter(parameter, stated);
        }
        let result = self.value_of(&signature.result);
        let found = self.known.witness(&result, &mut self.scope, &[]);
        found.ok_or_else(|| self.known.may_be_empty(id, &result))
    }
}

//
// Types, and the variables that have them
//

impl<'s> Elaborator<'s> {
    pub fn value_of(&self, ty: &Term) -> Value {
        evaluate(&self.known, ty, &|index| self.scope.variable(index))
    }

    /// Search finds the instances that a function asks it for, and proofs start from the facts.
    pub fn enter_parameter(&mut self, parameter: &Parameter<'s>, stated: &Term) {
        let ty = self.value_of(stated);
        if parameter.pack == Pack::Inferred && ![Value::Type, Value::Fact].contains(&ty) {
            self.scope.offered.push(self.scope.variables.len());
        }
        self.scope.variables.push(Some((parameter.name, ty)));
        if let Term::Fact(test, outcome) = stated {
            let test = (**test).clone();
            self.scope.learn(Learned::Came(test, *outcome));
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
        variables: impl IntoIterator<Item = Variable<'s>>,
        elaborate: impl FnOnce(&mut Self) -> Result<Typed, Diagnostic>,
    ) -> Result<Typed, Diagnostic> {
        let outer = self.scope.enter(variables);
        let (body, ty) = elaborate(self)?;
        Ok((self.scope.leave(outer, body, &ty), ty))
    }

    /// The value as what the form asks for.
    pub fn give(&self, form: Form, value: Term, ty: &Value) -> Term {
        form.give(value, self.scope.read_back(ty))
    }

    /// The type, once it is made one with what is expected.
    pub fn expect(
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

    /// What a statement leaves out, the statement says.
    pub fn settled(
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

    /// Whether a function may stand here, or a struct of functions. The program that runs has neither, so one is only
    /// written in an `impl`, or named where its type is asked for.
    pub fn is_known_there(&self, node: Node, expected: Option<&Value>) -> bool {
        let is_asked_for = |ty| self.known.holds_a_function(&self.unknowns.solved(ty));
        let may_be_one = self.is_name(node) || node.kind() == kind::FIELD_FUNCTION;
        may_be_one && expected.is_some_and(is_asked_for)
    }

    /// The type `of` is applied, or is a second name.
    pub fn second_name(&self, node: Node, of: Node, wanted: &str, (term, ty): Typed) -> Diagnostic {
        if ty != Value::Type {
            return self.known.mismatch(of, &Value::Type);
        }
        let named = self.value_of(&term);
        match self.known.data_of(&named, wanted, of) {
            Ok(id) => self.known.not_by_its_own_name(node, of, id),
            Err(other) => other,
        }
    }
}

//
// Calls: what no one wrote, and functions that are named and not called
//

impl<'s> Elaborator<'s> {
    /// The call of a function with what it takes: the types, what is `given` for the others of the round pack, and what
    /// no one wrote.
    pub fn applied(
        &mut self,
        node: Node<'s>,
        id: Id,
        signature: &Signature<'s>,
        types: &[Option<Value>],
        mut given: impl FnMut(&mut Self, usize) -> Result<Term, Diagnostic>,
    ) -> Result<Term, Diagnostic> {
        let io = Value::Builtin(Builtin::Io);
        let mut arguments = Vec::new();
        for (place, (parameter, ty)) in signature.parameters.iter().enumerate() {
            arguments.push(match (&types[place], parameter.pack) {
                (Some(ty), _) => self.scope.read_back(ty),
                (None, Pack::Round(number)) => given(self, number)?,
                (None, Pack::Handlers) => self.scope.nearest(|ty| *ty == io).unwrap().term,
                (None, Pack::Inferred) if matches!(ty, Term::Fact(..)) => {
                    self.proof(node, id, &arguments)?
                }
                (None, Pack::Inferred) => {
                    let ty = evaluate(&self.known, ty, &bound_types(&types[..place]));
                    self.found(node, |search| search.instance(&ty))?
                }
            });
        }
        Ok(Term::Call(Box::new(Term::Global(id)), arguments))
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

    /// What a call is given, under the variables bound since. The proofs in an instance are found again there.
    pub fn placed(&mut self, node: Node<'s>, operand: Operand) -> Result<Term, Diagnostic> {
        let is_further_in = self.scope.is_further_in(&operand);
        let term = self.scope.placed(operand);
        match is_further_in {
            true => self.with_proofs(node, term),
            false => Ok(term),
        }
    }

    /// The instance, once each `impl` in it is elaborated, with the proof of each fact that they ask for.
    fn with_proofs(&mut self, node: Node<'s>, instance: Term) -> Result<Term, Diagnostic> {
        let Term::Call(function, given) = instance else {
            return Ok(instance);
        };
        self.reach(function.global(), node)?;
        let mut arguments = Vec::new();
        for argument in given {
            arguments.push(match argument {
                // A proof of a part of a test binds the proof of the whole one in front.
                Term::Fact(..) | Term::Proof(_) | Term::Let { .. } => {
                    self.proof(node, function.global(), &arguments)?
                }
                argument => self.with_proofs(node, argument)?,
            });
        }
        Ok(Term::Call(function, arguments))
    }

    /// A function that is named where one of type `ty` is asked for: the function that passes on what it takes.
    pub fn passed_on(&mut self, node: Node<'s>, id: Id, ty: Value) -> Result<Typed, Diagnostic> {
        let Value::Fn(taken, result) = &ty else {
            unreachable!("a function is asked for")
        };
        let signature = self.known.signature(id).unwrap().clone();
        let places = signature.round();
        let takes_a_type = |place: &usize| signature.parameters[*place].1 == Term::Type;
        let is_program = matches!(signature.form(), Form::Run);
        if is_program || places.len() != taken.len() || places.iter().any(takes_a_type) {
            return Err(self.known.mismatch(node, &ty));
        }
        let variables = taken.iter().map(|ty| Some(("_", ty.clone())));
        let (body, _) = self.under(variables, |inner| {
            let types = inner.unknowns.of(&signature, node);
            let own = |place: usize| {
                let stated = &signature.parameters[place].1;
                evaluate(&inner.known, stated, &bound_types(&types[..place]))
            };
            let own = Value::Fn(
                places.iter().map(|place| own(*place)).collect(),
                Box::new(evaluate(
                    &inner.known,
                    &signature.result,
                    &bound_types(&types),
                )),
            );
            let _ = inner.expect(node, Some(&ty), &own)?;
            inner.reach(id, node)?;
            let given = |_: &mut Self, number| Ok(Term::Local(taken.len() - 1 - number));
            let call = inner.applied(node, id, &signature, &types, given)?;
            Ok((call, (**result).clone()))
        })?;
        let types = read_back_each(taken, self.scope.variables.len());
        Ok((Term::Lambda(types, Box::new(body)), ty))
    }
}

//
// Facts: what a lemma's call says, and the proofs that no one wrote
//

impl<'s> Elaborator<'s> {
    /// The value of a type that stands here. A fact stays as it is written: only `prove` works one out.
    pub fn stated(&self, node: Node<'s>, ty: &Term) -> Result<Value, Diagnostic> {
        match ty {
            Term::Fact(..) => self.said(node, ty, &self.scope.all()),
            ty => Ok(self.value_of(ty)),
        }
    }

    /// What a fact that is under a variable for each of these says of them, as that of a lemma does where it is called.
    pub fn said(&self, node: Node<'s>, fact: &Term, given: &[Term]) -> Result<Value, Diagnostic> {
        let test = self.prover(Extent::AsWritten).stated(fact, given);
        let too_much = "which says too much, with the proofs in it: name the value that it is about in a step before";
        let test = test.ok_or_else(|| self.known.unshown(node, too_much))?;
        Ok(Value::Holds(Box::new(test)))
    }

    /// The proof of a fact, from what is known here.
    pub fn search(&self, node: Node<'s>, goal: &Value) -> Result<Typed, Diagnostic> {
        let found = self.prove(&self.scope.read_back(goal), &self.scope.all());
        let found = found.map_err(|why| self.known.unshown(node, &why))?;
        Ok((found, goal.clone()))
    }

    /// The proof of the fact that a definition asks for after these arguments.
    fn proof(&self, node: Node<'s>, id: Id, arguments: &[Term]) -> Result<Term, Diagnostic> {
        let signature = self.known.signature(id).unwrap();
        let (parameter, fact) = &signature.parameters[arguments.len()];
        let found = self.prove(fact, arguments);
        found.map_err(|why| self.known.unproved(node, id, parameter, &why))
    }

    /// Looks for a test in the same words first, since there may be more to it than can be worked out.
    fn prove(&self, fact: &Term, arguments: &[Term]) -> Result<Term, String> {
        let proof = |extent| self.prover(extent).proof(fact, arguments);
        let found = proof(Extent::ByName).or_else(|_| proof(Extent::SameWords));
        found.or_else(|_| proof(Extent::All))
    }

    fn prover(&self, extent: Extent) -> Prover<'_, 's> {
        Prover {
            known: &self.known,
            scope: &self.scope,
            unknowns: &self.unknowns,
            extent,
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
        mut types: Vec<Value>,
        expected: Option<&Value>,
    ) -> Result<Typed, Diagnostic> {
        let (class, function) = self.class_of(symbol, operands.len());
        let wanted = match self.takes_one_type(class) {
            true => Value::Data(class, vec![types.swap_remove(0)]),
            false => {
                let with = |result| Value::Data(class, [&types[..], &[result]].concat());
                let expected = expected.map(|it| with(it.clone()));
                let expected = expected.filter(|it| self.has_offer(node, it));
                expected.unwrap_or_else(|| with(self.unknowns.add("the result", node)))
            }
        };
        if !self.has_offer(node, &wanted) {
            let wanted = self.unknowns.solved(&wanted);
            return Err(self.known.no_operator(node, &wanted));
        }
        let instance = self.found(node, |search| search.instance(&wanted))?;
        let wanted = self.unknowns.solved(&wanted);
        let types = field_types(&self.known, &wanted, 0);
        let Value::Fn(_, result) = &types[function] else {
            unreachable!("an operator is a function of its class")
        };
        let class = Box::new(self.scope.read_back(&wanted));
        let function = Term::Field(class, Box::new(instance), function);
        Ok((Term::Call(Box::new(function), operands), (**result).clone()))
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

    fn has_offer(&mut self, node: Node<'s>, wanted: &Value) -> bool {
        Search::new(&self.known, &self.scope, &mut self.unknowns, node).has_offer(wanted)
    }
}
