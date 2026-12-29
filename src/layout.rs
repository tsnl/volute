use std::ops::Range;

use crate::ir::{Data, DataId, Type};
use crate::report::Diagnostic;
use crate::wasm::ValType;

//
// Public API
//

/// A type is its leaves: the numbers of the machine that a value of it is, one after another. Those of a struct are its
/// fields'. Those of an enum are a tag, the number of the case, and then the leaves that its cases share. A text is the
/// address of its bytes, how many there are, and the address of the block they are in, which is 0 for constant ones.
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
    /// A leaf that cases share is as wide as the widest of theirs.
    pub fn leaves(&self, ty: Type) -> Vec<ValType> {
        match ty {
            Type::I32 | Type::Bool => vec![ValType::I32],
            Type::Text => vec![ValType::I64; 3],
            Type::Unit => vec![],
            Type::Data(id) => {
                let cases: Vec<_> = self
                    .cases(id)
                    .iter()
                    .map(|fields| fields.concat())
                    .collect();
                let count = cases.iter().map(Vec::len).max().unwrap_or(0);
                let widest =
                    |index| match cases.iter().any(|it| it.get(index) == Some(&ValType::I64)) {
                        true => ValType::I64,
                        false => ValType::I32,
                    };
                [self.tag(id), (0..count).map(widest).collect()].concat()
            }
        }
    }

    /// The leaves of a case's fields as those fields have them, before the case shares them with others.
    pub fn own(&self, id: DataId, case: usize) -> Vec<ValType> {
        self.cases(id)[case].concat()
    }

    /// A type of one case needs none, as a struct is.
    pub fn tag(&self, id: DataId) -> Vec<ValType> {
        match self.cases(id).len() {
            1 => vec![],
            _ => vec![ValType::I32],
        }
    }

    /// Which of the leaves of a case's fields are those of the field of this number.
    pub fn field(&self, id: DataId, case: usize, number: usize) -> Range<usize> {
        ranges(self.cases(id)[case].iter().map(Vec::len))[number].clone()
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
