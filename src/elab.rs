use tree_sitter::Node;

use crate::core::{Builtin, Id, Program, Term};
use crate::eval::written;
use crate::fill::Elaborator;
use crate::known::{Binding, Known, function_type};
use crate::report::Diagnostic;
use crate::scope::Scope;
use crate::signature::{self, Pack, Parameter, Signature, unread};
use crate::syntax::{Source, field, kind};
use crate::value::Value;

//
// Public API
//

/// The definitions of all the modules, of which the last is the program's own.
pub fn elaborate(modules: &[Source]) -> Result<Program, Diagnostic> {
    let known = Known::before_any(modules)?;
    let mut elaborator = Elaborator::new(known, Elaborator::define);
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
        let result = match self.known.says_a_type(result, &self.scope) {
            _ if gives_a_type => Term::Type,
            true => {
                let result = self.type_of_value(result)?;
                self.scope.read_back(&result)
            }
            // A run is of a type, which a fact is not to the kernel.
            false if function.child_by_field_name("handlers").is_some() => {
                return self.not_yet(result);
            }
            false => unread(),
        };
        Ok(Signature { parameters, result })
    }

    /// An `impl` is a function from what it asks for to the instance, also where it asks for nothing.
    fn signature_of_impl(&mut self, id: Id) -> Result<Signature<'s>, Diagnostic> {
        let binding = self.known.binding(id);
        let parameters = self.parameters(binding, false)?;
        let stated = field(binding, "type");
        let ty = self.ty(stated)?;
        let ty = self.value_of(&ty);
        if !self.known.is_instance_type(&ty) {
            let message = format!("`{}` is not a typeclass", written(&self.known, &ty));
            return self.error("type-mismatch", stated, message);
        }
        if !self.known.may_give(id, &ty) {
            let message = format!(
                "an `impl` of `{}` belongs in the module of its class, or of a type that it is for",
                written(&self.known, &ty)
            );
            return self.error("foreign-impl", stated, message);
        }
        for (place, (parameter, stated)) in parameters.iter().enumerate() {
            let variable = Value::Variable(place, parameter.name.into());
            if *stated == Term::Type && !ty.any(&|part| *part == variable) {
                let name = parameter.name;
                let message = format!("no use says what `{name}` is, which the type leaves out");
                return self.error("cannot-infer", parameter.node, message);
            }
        }
        let result = self.scope.read_back(&ty);
        Ok(Signature { parameters, result })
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
                Pack::Inferred if !is_type => unread(),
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
            return self.not_yet(node);
        }
        if !self.known.is_instance_type(&ty) {
            self.known.runs(node, &ty)?;
            if parameter.pack == Pack::Inferred {
                return self.not_yet(node);
            }
        }
        Ok(ty)
    }

    fn handler_type(&mut self, node: Node<'s>) -> Result<Value, Diagnostic> {
        let source = self.known.source;
        match source.text_of(node) {
            "IO" if self.known.is_free(source, "IO") => Ok(Value::Builtin(Builtin::Io)),
            _ => {
                let _ = self.ty(node)?;
                Err(source.not_yet(node))
            }
        }
    }
}
