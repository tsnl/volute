use crate::core::{Definitions, Id, Term, What};
use crate::value::Value;

//
// Public API
//

/// What a type is, once each function in it is applied. The arguments are the values of the variables in scope, the
/// outermost first. This ends, since no type is defined through itself.
pub fn evaluate(definitions: &impl Definitions, ty: &Term, arguments: &[Value]) -> Value {
    match ty {
        Term::Type => Value::Type,
        Term::Builtin(builtin) => Value::Builtin(*builtin),
        Term::Local(index) => arguments[arguments.len() - 1 - index].clone(),
        Term::Global(id) => apply(definitions, *id, Vec::new()),
        Term::Call(id, given) => {
            let given = given.iter().map(|it| evaluate(definitions, it, arguments));
            apply(definitions, *id, given.collect())
        }
        _ => unreachable!("this is not a type"),
    }
}

/// The term that evaluates to this value and names only structs, enums and what no program defines.
pub fn read_back(value: &Value) -> Term {
    match value {
        Value::Type => Term::Type,
        Value::Builtin(builtin) => Term::Builtin(*builtin),
        Value::Data(id, arguments) if arguments.is_empty() => Term::Global(*id),
        Value::Data(id, arguments) => Term::Call(*id, arguments.iter().map(read_back).collect()),
    }
}

/// The types of the fields of a case, in a struct or an enum at its arguments.
pub fn fields(definitions: &impl Definitions, of: &Value, case: usize) -> Vec<Value> {
    let (id, arguments) = of.data();
    let fields = definitions.cases(id)[case].fields.iter();
    fields
        .map(|field| evaluate(definitions, &field.ty, arguments))
        .collect()
}

//
// Application
//

fn apply(definitions: &impl Definitions, id: Id, arguments: Vec<Value>) -> Value {
    match definitions.what(id) {
        What::Data { .. } => Value::Data(id, arguments),
        What::Value { value, .. } => match value {
            Term::Lambda(_, body) => evaluate(definitions, body, &arguments),
            constant => evaluate(definitions, constant, &[]),
        },
        What::Extern { .. } => unreachable!("the host gives no type"),
    }
}
