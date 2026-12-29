use crate::core::{BUILTIN_TYPES, Definitions, Id, Term, What};
use crate::value::Value;

//
// Public API
//

/// What a type is, once each function in it is applied. `variable` gives the value of the variable at an index. This
/// ends, since no type is defined through itself.
pub fn evaluate(
    definitions: &impl Definitions,
    ty: &Term,
    variable: &dyn Fn(usize) -> Value,
) -> Value {
    match ty {
        Term::Type => Value::Type,
        Term::Builtin(builtin) => Value::Builtin(*builtin),
        Term::Local(index) => variable(*index),
        Term::Global(id) => apply(definitions, *id, &[]),
        Term::Call(id, given) => {
            let given = given.iter().map(|it| evaluate(definitions, it, variable));
            apply(definitions, *id, &given.collect::<Vec<_>>())
        }
        _ => unreachable!("this is not a type"),
    }
}

/// The variables whose values these are, the outermost first.
pub fn bound(values: &[Value]) -> impl Fn(usize) -> Value {
    |index| values[values.len() - 1 - index].clone()
}

/// The term that evaluates to this value under `depth` variables, and names only variables, structs, enums and what no
/// program defines.
pub fn read_back(value: &Value, depth: usize) -> Term {
    match value {
        Value::Type => Term::Type,
        Value::Builtin(builtin) => Term::Builtin(*builtin),
        Value::Data(id, arguments) if arguments.is_empty() => Term::Global(*id),
        Value::Data(id, arguments) => {
            let arguments = arguments.iter().map(|it| read_back(it, depth));
            Term::Call(*id, arguments.collect())
        }
        Value::Variable(before, _) => Term::Local(depth - 1 - before),
        Value::Unknown(number) => Term::Unknown {
            number: *number,
            depth,
        },
    }
}

/// The type as a program writes it, with `_` for what is unknown.
pub fn type_name(definitions: &impl Definitions, ty: &Value) -> String {
    match ty {
        Value::Type => "Type".to_string(),
        Value::Builtin(builtin) => {
            let mut types = BUILTIN_TYPES.iter();
            let found = types.find(|(_, other)| other == builtin);
            found.expect("no value is a handler").0.to_string()
        }
        Value::Data(id, arguments) if arguments.is_empty() => definitions.name(*id).to_string(),
        Value::Data(id, arguments) => {
            let arguments = arguments.iter().map(|it| type_name(definitions, it));
            let arguments: Vec<String> = arguments.collect();
            format!("{}({})", definitions.name(*id), arguments.join(", "))
        }
        Value::Variable(_, name) => name.to_string(),
        Value::Unknown(_) => "_".to_string(),
    }
}

/// The types of the fields of a case, in a struct or an enum at its arguments.
pub fn fields(definitions: &impl Definitions, of: &Value, case: usize) -> Vec<Value> {
    let (id, arguments) = of.data();
    let fields = definitions.cases(id)[case].fields.iter();
    fields
        .map(|field| evaluate(definitions, &field.ty, &bound(arguments)))
        .collect()
}

//
// Application
//

fn apply(definitions: &impl Definitions, id: Id, arguments: &[Value]) -> Value {
    match definitions.what(id) {
        What::Data { .. } => Value::Data(id, arguments.to_vec()),
        What::Value { value, .. } => match value {
            Term::Lambda(_, body) => evaluate(definitions, body, &bound(arguments)),
            constant => evaluate(definitions, constant, &bound(&[])),
        },
        What::Extern { .. } => unreachable!("the host gives no type"),
    }
}
