use tree_sitter::Node;

use crate::core::Term;
use crate::report::Diagnostic;
use crate::scope::Form;
use crate::syntax::{Source, fields, kind};
use crate::value::Value;

//
// Public API
//

/// What a call needs to know of a function.
#[derive(Clone)]
pub struct Signature<'s> {
    /// Those of every pack, each after those that its type names, and its type under them.
    pub parameters: Vec<(Parameter<'s>, Term)>,
    /// Under all of the parameters.
    pub result: Term,
}

impl Signature<'_> {
    /// Whether every fact in it is read.
    pub fn is_whole(&self) -> bool {
        let mut taken = self.parameters.iter().map(|(_, ty)| ty);
        self.result != unread() && taken.all(|ty| *ty != unread())
    }

    /// A function that asks for a handler is a program.
    pub fn form(&self) -> Form {
        let mut parameters = self.parameters.iter();
        match parameters.any(|(it, _)| it.pack == Pack::Handlers) {
            true => Form::Run,
            false => Form::Value,
        }
    }

    /// Where each parameter of the round pack is among them all, in the order written.
    pub fn round(&self) -> Vec<usize> {
        let place = |number| {
            let mut packs = self.parameters.iter().map(|(parameter, _)| parameter.pack);
            packs.position(|pack| pack == Pack::Round(number))
        };
        (0..).map_while(place).collect()
    }

    pub fn taken(&self) -> Vec<Term> {
        self.parameters.iter().map(|(_, ty)| ty.clone()).collect()
    }

    /// A fact that it asks for, or the one that it gives, about what it takes in a call.
    pub fn about(&self, fact: &Term, given: &[Term]) -> Term {
        let taken = self.taken()[..given.len()].to_vec();
        let of_any = Term::Lambda(taken, Box::new(fact.clone()));
        Term::Call(Box::new(of_any), given.to_vec())
    }

    pub fn ty(&self) -> Term {
        let result = self.form().ty(self.result.clone());
        Term::Fn(self.taken(), Box::new(result))
    }
}

/// What stands for a fact until it is read, which takes the signatures of others. No fact is about a type.
pub fn unread() -> Term {
    Term::came(Term::Type, true)
}

/// A parameter as it is written.
#[derive(Clone, Copy)]
pub struct Parameter<'s> {
    pub pack: Pack,
    /// Or `_`, which no expression can say.
    pub name: &'s str,
    pub node: Node<'s>,
    pub ty: Node<'s>,
}

/// How a call fills a parameter.
#[derive(Clone, Copy, PartialEq)]
pub enum Pack {
    /// With the argument of this number that it writes.
    Round(usize),
    /// With what the caller was handed.
    Handlers,
    /// With what the types around it say.
    Inferred,
}

/// The variables of a function's parameters, given the arguments of those before some parameter. Only a type is known.
pub fn bound_types(arguments: &[Option<Value>]) -> impl Fn(usize) -> Value {
    |index| {
        let argument = arguments[arguments.len() - 1 - index].clone();
        argument.expect("a type names only types")
    }
}

/// The parameters of a function, or of an `impl`, each after those that its type names, and else in the order written.
pub fn parameters<'s>(
    source: &'s Source,
    function: Node<'s>,
) -> Result<Vec<Parameter<'s>>, Diagnostic> {
    let pack = |name| {
        let pack = function.child_by_field_name(name);
        pack.map_or(vec![], |pack| fields(pack, "param"))
    };
    let round = pack("round").into_iter().enumerate();
    let round = round.map(|(number, node)| (Pack::Round(number), node));
    let handlers = pack("handlers").into_iter();
    let inferred = pack("inferred").into_iter();
    let packs = round
        .chain(handlers.map(|node| (Pack::Handlers, node)))
        .chain(inferred.map(|node| (Pack::Inferred, node)));
    let mut written: Vec<Parameter> = Vec::new();
    for (pack, node) in packs {
        let Some(ty) = node.child_by_field_name("type") else {
            return Err(source.not_yet(node));
        };
        let named = node.child_by_field_name("name");
        let name = named.map_or("_", |name| source.text_of(name));
        let is_taken = name != "_" && written.iter().any(|other| other.name == name);
        if let Some(named) = named.filter(|_| is_taken) {
            return Err(source.duplicate(named));
        }
        written.push(Parameter {
            pack,
            name,
            node,
            ty,
        });
    }
    let mut ordered: Vec<Parameter> = Vec::new();
    while let Some(first) = written.first() {
        let waits = |it: &Parameter| {
            let names = names_in(source, it.ty);
            let mut others = written.iter().filter(|other| other.name != it.name);
            others.any(|other| names.contains(&other.name))
        };
        let Some(next) = written.iter().position(|it| !waits(it)) else {
            let message = format!("the type of `{}` names what names it", first.name);
            return Err(source.report("definition-cycle", first.node, message));
        };
        ordered.push(written.remove(next));
    }
    Ok(ordered)
}

fn names_in<'s>(source: &'s Source, node: Node) -> Vec<&'s str> {
    let children: Vec<Node> = node.children(&mut node.walk()).collect();
    match node.kind() {
        kind::NAME => vec![source.text_of(node)],
        _ => children
            .iter()
            .flat_map(|it| names_in(source, *it))
            .collect(),
    }
}
