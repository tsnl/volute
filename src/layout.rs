use std::ops::Range;

use crate::ir::{Struct, StructId, Type};
use crate::report::Diagnostic;
use crate::wasm::ValType;

//
// Public API
//

/// A type is its leaves: the numbers of the machine that a value of it is, one after another.
pub fn layouts(structs: &[Struct]) -> Result<Layouts, Diagnostic> {
    let mut layouts = Layouts(vec![Vec::new(); structs.len()]);
    for index in 0..structs.len() {
        layouts.enter(StructId(index), structs, &[])?;
    }
    Ok(layouts)
}

/// The leaves of each field of each struct. A struct has a field, so one without any is not laid out yet.
pub struct Layouts(Vec<Vec<Vec<ValType>>>);

impl Layouts {
    pub fn leaves(&self, ty: Type) -> Vec<ValType> {
        match ty {
            Type::I32 | Type::Bool => vec![ValType::I32],
            Type::Struct(id) => self.0[id.0].concat(),
        }
    }

    /// Which of a struct's leaves are those of the field of this number.
    pub fn field(&self, id: StructId, number: usize) -> Range<usize> {
        ranges(self.0[id.0].iter().map(Vec::len))[number].clone()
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
// The walk through the fields of each struct, depth first. A struct met inside itself would have no end to its leaves
//

impl Layouts {
    fn enter(
        &mut self,
        id: StructId,
        structs: &[Struct],
        outer: &[StructId],
    ) -> Result<(), Diagnostic> {
        if let Some(start) = outer.iter().position(|other| *other == id) {
            return Err(no_size(structs, &outer[start..]));
        }
        if !self.0[id.0].is_empty() {
            return Ok(());
        }
        let inside = [outer, &[id]].concat();
        let fields = &structs[id.0].fields;
        for field in fields {
            if let Type::Struct(held) = field {
                self.enter(*held, structs, &inside)?;
            }
        }
        self.0[id.0] = fields.iter().map(|field| self.leaves(*field)).collect();
        Ok(())
    }
}

fn no_size(structs: &[Struct], cycle: &[StructId]) -> Diagnostic {
    let first = &structs[cycle[0].0];
    let held = cycle[1..].iter().chain(&cycle[..1]);
    let held: Vec<String> = held
        .map(|id| format!("holds `{}`", structs[id.0].name))
        .collect();
    let chain = held.join(", which ");
    Diagnostic {
        id: "no-size",
        place: first.place.clone(),
        message: format!("`{}` has no size: it {chain}", first.name),
    }
}
