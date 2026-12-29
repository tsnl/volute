use crate::core::{BUILTIN_TYPES, Definitions, Id, Term, What};
use crate::value::Value;

//
// Public API
//

/// What a type or an instance is, once each function in it is applied. `variable` gives the value of the variable at an
/// index. This ends, since no type is defined through itself, and an instance is not looked into.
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
        Term::Fn(taken, result) => {
            let under =
                |before: usize, ty| evaluate(definitions, ty, &|index| variable(index - before));
            let types = taken
                .iter()
                .enumerate()
                .map(|(before, ty)| under(before, ty));
            Value::Fn(types.collect(), Box::new(under(taken.len(), result)))
        }
        Term::Call(function, given) => {
            let given = given.iter().map(|it| evaluate(definitions, it, variable));
            apply(definitions, function.global(), &given.collect::<Vec<_>>())
        }
        _ => unreachable!("this is not known while compiling"),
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
        Value::Fn(taken, result) => {
            let result = read_back(result, depth + taken.len());
            Term::Fn(read_back_each(taken, depth), Box::new(result))
        }
        Value::Data(id, arguments) if arguments.is_empty() => Term::Global(*id),
        Value::Data(id, arguments) | Value::Instance(id, arguments) => {
            let arguments = arguments.iter().map(|it| read_back(it, depth));
            Term::Call(Box::new(Term::Global(*id)), arguments.collect())
        }
        Value::Variable(before, _) => Term::Local(depth - 1 - before),
        Value::Unknown(number) => Term::Unknown {
            number: *number,
            depth,
        },
    }
}

/// The types of variables that are bound one after another, each under those before it.
pub fn read_back_each(types: &[Value], depth: usize) -> Vec<Term> {
    let types = types.iter().enumerate();
    types
        .map(|(before, ty)| read_back(ty, depth + before))
        .collect()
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
        Value::Fn(taken, result) => {
            let (taken, result) = (listed(definitions, taken), type_name(definitions, result));
            format!("Fn ({taken}) {result}")
        }
        Value::Data(id, arguments) | Value::Instance(id, arguments) => {
            match (definitions.name(*id), arguments.is_empty()) {
                (name, true) => name.to_string(),
                (name, false) => format!("{name}({})", listed(definitions, arguments)),
            }
        }
        Value::Variable(_, name) => name.to_string(),
        Value::Unknown(_) => "_".to_string(),
    }
}

fn listed(definitions: &impl Definitions, types: &[Value]) -> String {
    let types = types.iter().map(|it| type_name(definitions, it));
    types.collect::<Vec<_>>().join(", ")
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
            Term::Lambda(_, body) if matches!(**body, Term::Make(..)) => {
                Value::Instance(id, arguments.to_vec())
            }
            Term::Lambda(_, body) => evaluate(definitions, body, &bound(arguments)),
            constant => evaluate(definitions, constant, &bound(&[])),
        },
        What::Primitive { .. } | What::Extern { .. } => unreachable!("this gives no type"),
    }
}
