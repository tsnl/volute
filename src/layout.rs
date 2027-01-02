use std::iter::once;
use std::ops::Range;

use crate::ir::{Data, DataId, Type};
use crate::wasm::{Struct, ValType};

//
// Public API
//

/// A type is its leaves: the values of the machine that a value of it is, one after another. A text is a string of the
/// host's. What a struct or an enum is depends on its `Form`.
pub struct Layouts<'p> {
    types: &'p [Data],
    forms: Vec<Form>,
}

#[derive(Clone, Copy)]
pub enum Form {
    /// A struct is its fields.
    Fields,
    /// An enum whose cases have no fields is its tag, the number of the case.
    Tag,
    /// Any other enum is a reference to a struct of WebAssembly's, which the host keeps for as long as something holds it.
    /// The one of this number has the tag alone. Each case has one after it, which goes on with the case's fields.
    Reference(usize),
}

pub fn layouts(types: &[Data]) -> Layouts<'_> {
    let mut next = 0;
    let form = |(cases, is_fields): (&Data, bool)| {
        if is_fields {
            return Form::Fields;
        }
        if cases.iter().all(Vec::is_empty) {
            return Form::Tag;
        }
        let number = next;
        next += 1 + cases.len();
        Form::Reference(number)
    };
    let forms = types.iter().zip(are_fields(types)).map(form);
    Layouts {
        types,
        forms: forms.collect(),
    }
}

/// Whether each type is a struct whose fields come to an end. Those of one that holds itself with no enum in between do
/// not. It has no value either, so it may be anything. Each round finds the structs of those found before.
fn are_fields(types: &[Data]) -> Vec<bool> {
    (0..types.len()).fold(vec![false; types.len()], |found, _| {
        let ends = |field: &Type| match field {
            Type::Data(id) => types[id.0].len() != 1 || found[id.0],
            _ => true,
        };
        let ends = |cases: &Data| cases.len() == 1 && cases[0].iter().all(ends);
        types.iter().map(ends).collect()
    })
}

impl Layouts<'_> {
    pub fn form(&self, id: DataId) -> Form {
        self.forms[id.0]
    }

    pub fn leaves(&self, ty: Type) -> Vec<ValType> {
        match ty {
            Type::I32 | Type::Bool => vec![ValType::I32],
            Type::Text => vec![ValType::Extern],
            Type::Unit => vec![],
            Type::Data(id) => match self.form(id) {
                Form::Fields => self.leaves_of_each(&self.types[id.0][0]),
                Form::Tag => vec![ValType::I32],
                Form::Reference(number) => vec![ValType::Ref(number)],
            },
        }
    }

    pub fn leaves_of_each(&self, types: &[Type]) -> Vec<ValType> {
        types.iter().flat_map(|ty| self.leaves(*ty)).collect()
    }

    /// Which of the leaves of a case's fields the field of this number has.
    pub fn field(&self, id: DataId, case: usize, number: usize) -> Range<usize> {
        let fields = self.types[id.0][case].iter();
        ranges(fields.map(|field| self.leaves(*field).len()))[number].clone()
    }

    /// All structs of WebAssembly's, in the order of their numbers.
    pub fn structs(&self) -> Vec<Struct> {
        let tag = [ValType::I32];
        let of_a_type = |(form, cases): (&Form, &Data)| {
            let Form::Reference(number) = *form else {
                return vec![];
            };
            let structs = once((None, vec![]));
            let cases = cases
                .iter()
                .map(|it| (Some(number), self.leaves_of_each(it)));
            let structs = structs.chain(cases).map(|(case_of, leaves)| Struct {
                case_of,
                fields: [&tag[..], &leaves].concat(),
            });
            structs.collect()
        };
        self.forms
            .iter()
            .zip(self.types)
            .flat_map(of_a_type)
            .collect()
    }
}

/// Where each of these many things is, when they are put one after another.
pub fn ranges(counts: impl IntoIterator<Item = usize>) -> Vec<Range<usize>> {
    let mut end = 0;
    let after_the_last = |count| {
        end += count;
        end - count..end
    };
    counts.into_iter().map(after_the_last).collect()
}
