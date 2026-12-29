use std::ops::Range;

use crate::ir::{Data, DataId, Type};
use crate::report::Diagnostic;
use crate::wasm::ValType;

//
// Public API
//

/// A type is its leaves: the numbers of the machine that a value of it is, one after another. Those of a struct are its
/// fields'. Those of an enum are a tag, the number of the case, and then the leaves that its cases share.
pub fn layouts(data: &[Data]) -> Result<Layouts, Diagnostic> {
    let mut layouts = Layouts(vec![None; data.len()]);
    for index in 0..data.len() {
        layouts.enter(DataId(index), data, &[])?;
    }
    Ok(layouts)
}

/// For each type that is laid out, the leaves of each field of each case.
pub struct Layouts(Vec<Option<Vec<Fields>>>);

type Fields = Vec<Vec<ValType>>;

impl Layouts {
    /// Every leaf is an `i32` so far, so the cases agree on each, and the longest has them all.
    pub fn leaves(&self, ty: Type) -> Vec<ValType> {
        match ty {
            Type::I32 | Type::Bool => vec![ValType::I32],
            Type::Data(id) => {
                let cases = self.cases(id).iter().map(|fields| fields.concat());
                let shared = cases.max_by_key(Vec::len).unwrap_or_default();
                [self.tag(id), shared].concat()
            }
        }
    }

    /// A type of one case needs none, as a struct is.
    pub fn tag(&self, id: DataId) -> Vec<ValType> {
        match self.cases(id).len() {
            1 => vec![],
            _ => vec![ValType::I32],
        }
    }

    /// Which of a type's leaves are those of the field of this number in this case.
    pub fn field(&self, id: DataId, case: usize, number: usize) -> Range<usize> {
        let tag = [self.tag(id).len()];
        let fields = self.cases(id)[case].iter().map(Vec::len);
        ranges(tag.into_iter().chain(fields))[1 + number].clone()
    }

    fn cases(&self, id: DataId) -> &[Fields] {
        self.0[id.0].as_ref().unwrap()
    }
}

/// Where each of these many things is, when they are put one after another.
pub fn ranges(counts: impl Iterator<Item = usize>) -> Vec<Range<usize>> {
    let mut end = 0;
    let after_the_last = |count| {
        end += count;
        end - count..end
    };
    counts.map(after_the_last).collect()
}

//
// The walk through the fields of each type, depth first. A type met inside itself would have no end to its leaves
//

impl Layouts {
    fn enter(&mut self, id: DataId, data: &[Data], outer: &[DataId]) -> Result<(), Diagnostic> {
        if let Some(start) = outer.iter().position(|other| *other == id) {
            return Err(no_size(data, &outer[start..]));
        }
        if self.0[id.0].is_some() {
            return Ok(());
        }
        let inside = [outer, &[id]].concat();
        let cases = &data[id.0].cases;
        for field in cases.iter().flatten() {
            if let Type::Data(held) = field {
                self.enter(*held, data, &inside)?;
            }
        }
        let leaves = |fields: &Vec<Type>| fields.iter().map(|field| self.leaves(*field)).collect();
        self.0[id.0] = Some(cases.iter().map(leaves).collect());
        Ok(())
    }
}

fn no_size(data: &[Data], cycle: &[DataId]) -> Diagnostic {
    let first = &data[cycle[0].0];
    let held = cycle[1..].iter().chain(&cycle[..1]);
    let held: Vec<String> = held
        .map(|id| format!("holds `{}`", data[id.0].name))
        .collect();
    let chain = held.join(", which ");
    Diagnostic {
        id: "no-size",
        place: first.place.clone(),
        message: format!("`{}` has no size: it {chain}", first.name),
    }
}
