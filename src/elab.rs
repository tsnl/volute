use std::path::Path;

use tree_sitter::Node;

use crate::core::{Builtin, Id, Program, Term};
use crate::fill::Elaborator;
use crate::known::{Binding, Known, function_type};
use crate::report::Diagnostic;
use crate::scope::Scope;
use crate::signature::{self, Pack, Parameter, Signature};
use crate::syntax::{self, Source, field, kind};
use crate::value::Value;

//
// Public API
//

/// The program's definitions come after the prelude's.
pub fn elaborate(source: &Source) -> Result<Program, Diagnostic> {
    let prelude = syntax::parse(Path::new("prelude.volute"), PRELUDE)?;
    let known = Known::before_any(&prelude, source)?;
    let mut elaborator = Elaborator::new(known, Elaborator::define, Elaborator::read_facts);
    elaborator.read_signatures()?;
    for index in 0..elaborator.known.bindings.len() {
        if elaborator.known.definitions[index].is_none() {
            elaborator.define(Id(index))?;
        }
    }
    Ok(Program {
        main: elaborator.known.main()?,
        definitions: elaborator.known.definitions.into_iter().flatten().collect(),
        groups: elaborator.groups,
    })
}

const PRELUDE: &str = include_str!("../prelude.volute");

//
// Signatures: what a call needs to know of a function, known before any body is elaborated
//

impl<'s> Elaborator<'s> {
    /// Those that give types come first, since the others name what they give.
    fn read_signatures(&mut self) -> Result<(), Diagnostic> {
        let own = self.known.source;
        let ids = (0..self.known.bindings.len()).map(Id);
        let (of_types, others): (Vec<_>, Vec<_>) = ids.partition(|id| self.known.gives_a_type(*id));
        for id in of_types.into_iter().chain(others) {
            let Binding { source, node } = self.known.bindings[id.0];
            self.known.source = source;
            let signature = match function_type(node) {
                Some(function) => self.signature(function)?,
                None if self.known.is_impl(id) => self.signature_of_impl(id)?,
                None => continue,
            };
            self.scope = Scope::default();
            self.known.signatures[id.0] = Some(signature);
        }
        self.known.source = own;
        Ok(())
    }

    fn signature(&mut self, function: Node<'s>) -> Result<Signature<'s>, Diagnostic> {
        let source = self.known.source;
        let is_named = ![kind::FUNCTION, kind::FN].contains(&function.kind());
        let result = field(function, "result");
        let gives_a_type = self.known.is_type_of_types(source, result);
        let mut others = ["handlers", "inferred"].iter();
        let others = others.find_map(|pack| function.child_by_field_name(pack));
        let unsupported = others.filter(|_| gives_a_type);
        if let Some(unsupported) = unsupported.or(is_named.then_some(function)) {
            return Err(source.not_yet(unsupported));
        }
        let parameters = self.parameters(function, gives_a_type)?;
        let result = match gives_a_type {
            true => Value::Type,
            false => self.type_of_value(result)?,
        };
        let result = self.scope.read_back(&result);
        Ok(signature_of(parameters, result))
    }

    /// An `impl` is a function from what it asks for to the instance, also where it asks for nothing.
    fn signature_of_impl(&mut self, id: Id) -> Result<Signature<'s>, Diagnostic> {
        let binding = self.known.binding(id);
        let parameters = self.parameters(binding, false)?;
        let stated = field(binding, "type");
        let ty = self.ty(stated)?;
        let ty = self.value_of(&ty);
        if !self.known.is_instance_type(&ty) {
            return Err(self.known.not_a_class(stated, &ty));
        }
        if !self.known.may_give(id, &ty) {
            return Err(self.known.foreign_impl(stated, &ty));
        }
        for (place, (parameter, stated)) in parameters.iter().enumerate() {
            let variable = Value::Variable(place, parameter.name.into());
            if *stated == Term::Type && !ty.any(&|part| *part == variable) {
                return Err(self.known.not_in_the_result(parameter, id));
            }
        }
        let result = self.scope.read_back(&ty);
        Ok(signature_of(parameters, result))
    }

    /// Leaves the parameters in scope. What a fact says is read later.
    fn parameters(
        &mut self,
        function: Node<'s>,
        only_types: bool,
    ) -> Result<Vec<(Parameter<'s>, Term)>, Diagnostic> {
        let mut parameters = Vec::new();
        for parameter in signature::parameters(self.known.source, function)? {
            let is_type = self.known.says_a_type(parameter.ty, &self.scope);
            let stated = match parameter.pack {
                Pack::Inferred if !is_type => Term::Fact(Box::new(Term::Bool(true)), true),
                Pack::Round(_) if !is_type => {
                    return Err(self.known.mismatch(parameter.ty, &Value::Type));
                }
                _ => {
                    let ty = self.parameter_type(&parameter, only_types)?;
                    self.scope.read_back(&ty)
                }
            };
            self.enter_parameter(&parameter, &stated);
            parameters.push((parameter, stated));
        }
        Ok(parameters)
    }

    fn parameter_type(
        &mut self,
        parameter: &Parameter<'s>,
        only_types: bool,
    ) -> Result<Value, Diagnostic> {
        let node = parameter.ty;
        if parameter.pack == Pack::Handlers {
            return self.handler_type(node);
        }
        if self.known.is_type_of_types(self.known.source, node) {
            return Ok(Value::Type);
        }
        let ty = self.ty(node)?;
        let ty = self.value_of(&ty);
        if only_types {
            return Err(self.known.source.not_yet(node));
        }
        if !self.known.is_instance_type(&ty) {
            self.known.runs(node, &ty)?;
            if parameter.pack == Pack::Inferred {
                return Err(self.known.source.not_yet(node));
            }
        }
        Ok(ty)
    }

    fn handler_type(&mut self, node: Node<'s>) -> Result<Value, Diagnostic> {
        match self.known.source.text_of(node) {
            "IO" if self.known.named("IO").is_none() => Ok(Value::Builtin(Builtin::Io)),
            _ => {
                let _ = self.ty(node)?;
                Err(self.known.source.not_yet(node))
            }
        }
    }
}

fn signature_of<'s>(parameters: Vec<(Parameter<'s>, Term)>, result: Term) -> Signature<'s> {
    let mut stated = parameters.iter().map(|(_, stated)| stated);
    let is_whole = !stated.any(|it| matches!(it, Term::Fact(..)));
    Signature {
        parameters,
        result,
        is_whole,
    }
}
