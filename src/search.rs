use tree_sitter::Node;

use crate::core::{Id, Term};
use crate::eval::{evaluate, written};
use crate::known::Known;
use crate::report::Diagnostic;
use crate::scope::Scope;
use crate::signature::{Signature, bound_types};
use crate::unify::Unknowns;
use crate::value::Value;

//
// Public API
//

/// Finds instances by their types alone. Nothing here is trusted: what is found is written into core as an argument,
/// whose type the kernel checks.
pub struct Search<'k, 's> {
    known: &'k Known<'s>,
    scope: &'k Scope<'s>,
    unknowns: &'k mut Unknowns<'s>,
    /// What asks.
    node: Node<'s>,
    /// The `impl`s whose own parameters are being filled, each with the type that it was chosen for.
    path: Vec<(Id, Value)>,
    /// Every `impl` that the instances found so far are made of.
    pub used: Vec<Id>,
}

impl<'k, 's> Search<'k, 's> {
    pub fn new(
        known: &'k Known<'s>,
        scope: &'k Scope<'s>,
        unknowns: &'k mut Unknowns<'s>,
        node: Node<'s>,
    ) -> Self {
        Search {
            known,
            scope,
            unknowns,
            node,
            path: Vec::new(),
            used: Vec::new(),
        }
    }

    /// The one offer that fits. Which it is follows from the type that it gives, and what it asks for in turn is looked
    /// for afterwards: if that is not found, no other offer is tried.
    pub fn instance(&mut self, wanted: &Value) -> Result<Term, Diagnostic> {
        match self.fitting(wanted)[..] {
            [] => Err(self.no_instance(wanted)),
            [Offer::Parameter(place)] => {
                let _ = self.unknowns.unify(&self.type_of_parameter(place), wanted);
                Ok(Term::Local(self.scope.variables.len() - 1 - place))
            }
            [Offer::Impl(id)] => self.apply(id, wanted),
            ref several => Err(self.overlapping(wanted, several)),
        }
    }

    pub fn has_offer(&mut self, wanted: &Value) -> bool {
        !self.fitting(wanted).is_empty()
    }

    /// The instance that an `impl` makes for a type, with what it asks for found. A fact that it asks for stands where
    /// its proof is to be.
    pub fn apply(&mut self, id: Id, wanted: &Value) -> Result<Term, Diagnostic> {
        let (signature, types) = self.open(id);
        let given = evaluate(self.known, &signature.result, &bound_types(&types));
        if !self.unknowns.unify(&given, wanted) {
            return Err(self.known.mismatch(self.node, wanted));
        }
        let wanted = self.unknowns.solved(wanted);
        self.ends(id, &wanted)?;
        self.path.push((id, wanted));
        let mut arguments = Vec::new();
        for (place, (_, ty)) in signature.parameters.iter().enumerate() {
            arguments.push(match (&types[place], ty) {
                (Some(ty), _) => self.scope.read_back(ty),
                (None, Term::Fact(..)) => ty.clone(),
                (None, ty) => {
                    let ty = evaluate(self.known, ty, &bound_types(&types[..place]));
                    self.instance(&ty)?
                }
            });
        }
        self.path.pop();
        self.used.push(id);
        Ok(Term::Call(Box::new(Term::Global(id)), arguments))
    }
}

//
// What is offered: the instance parameters in scope, and every `impl` of the program and the prelude
//

#[derive(Clone, Copy)]
enum Offer {
    /// By how many variables were in scope before it.
    Parameter(usize),
    Impl(Id),
}

impl<'k, 's> Search<'k, 's> {
    /// The nearest parameter that fits hides everything else, unless it would have to say what is unknown.
    fn fitting(&mut self, wanted: &Value) -> Vec<Offer> {
        let nearest = self.scope.offered.iter().rev();
        let nearest = nearest.map(|place| Offer::Parameter(*place));
        let impls = self.known.impls().map(Offer::Impl);
        let mut fitting: Vec<Offer> = nearest.chain(impls).collect();
        fitting.retain(|it| self.fits(*it, wanted));
        if let Some(Offer::Parameter(_)) = fitting.first()
            && self.unknowns.unsolved_in(wanted).is_none()
        {
            fitting.truncate(1);
        }
        fitting
    }

    fn fits(&mut self, offer: Offer, wanted: &Value) -> bool {
        let before = self.unknowns.count();
        let given = match offer {
            Offer::Parameter(place) => self.type_of_parameter(place),
            Offer::Impl(id) => {
                let (signature, types) = self.open(id);
                evaluate(self.known, &signature.result, &bound_types(&types))
            }
        };
        self.unknowns.could_unify(&given, wanted, before)
    }

    fn type_of_parameter(&self, place: usize) -> Value {
        let parameter = self.scope.variables[place].as_ref();
        parameter.expect("a parameter has a type").1.clone()
    }

    /// What an `impl` takes, with an unknown for each type.
    fn open(&mut self, id: Id) -> (&'k Signature<'s>, Vec<Option<Value>>) {
        let signature = self.known.signature(id).expect("an `impl` has one");
        (signature, self.unknowns.of(signature, self.node))
    }
}

//
// Diagnostics
//

impl Search<'_, '_> {
    /// An `impl` that is asked for again while its own parameters are filled must be asked for a smaller type, or the
    /// search might never end.
    fn ends(&self, id: Id, wanted: &Value) -> Result<(), Diagnostic> {
        let mut path = self.path.iter();
        let is_larger = |(other, ty): &&(Id, Value)| *other == id && ty.size() <= wanted.size();
        let Some((_, before)) = path.find(is_larger) else {
            return Ok(());
        };
        if let Some(unknown) = self.unknowns.unsolved_in(wanted) {
            return Err(self.known.unsolved(unknown));
        }
        let [before, after] = [before, wanted].map(|ty| written(self.known, ty));
        let name = self.known.name_of(id);
        let message = format!(
            "the search has no end: for `{before}`, `{name}` asks for `{after}`, and so on"
        );
        Err(self.report("endless-search", message))
    }

    fn no_instance(&self, wanted: &Value) -> Diagnostic {
        let wanted = written(self.known, &self.unknowns.solved(wanted));
        let asking = self.path.last().map(|(id, _)| self.known.name_of(*id));
        let asking = asking.map_or(String::new(), |name| format!(", which `{name}` asks for"));
        self.report("no-instance", format!("no `impl` gives `{wanted}`{asking}"))
    }

    /// With a type still unknown, several may fit where one would if it were known.
    fn overlapping(&self, wanted: &Value, offers: &[Offer]) -> Diagnostic {
        if let Some(unknown) = self.unknowns.unsolved_in(wanted) {
            return self.known.unsolved(unknown);
        }
        let names = offers.iter().filter_map(|offer| match offer {
            Offer::Impl(id) => Some(format!("`{}`", self.known.name_of(*id))),
            Offer::Parameter(_) => None,
        });
        let names = names.collect::<Vec<_>>().join(" and ");
        let wanted = written(self.known, &self.unknowns.solved(wanted));
        self.report(
            "overlapping-impls",
            format!("each of {names} gives `{wanted}`"),
        )
    }

    fn report(&self, id: &'static str, message: String) -> Diagnostic {
        self.known.source.report(id, self.node, message)
    }
}
