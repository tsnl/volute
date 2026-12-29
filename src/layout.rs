use std::ops::Range;

use crate::ir::{ArcId, Data, DataId, Program, Type};
use crate::report::Diagnostic;
use crate::wasm::ValType;

//
// Public API
//

/// A type is its leaves: the numbers of the machine that a value of it is, one after another. Those of a struct are its
/// fields'. Those of an enum are a tag, the number of the case, and then the leaves that its cases share. A text is the
/// address of its bytes, how many there are, and the address of the block they are in, which is 0 for constant ones. A
/// box is the address of what it holds, however much that is.
pub fn layouts(program: &Program) -> Result<Layouts, Diagnostic> {
    let mut layouts = Layouts {
        data: vec![None; program.types.len()],
        arcs: program.arcs.clone(),
    };
    for index in 0..program.types.len() {
        layouts.enter(DataId(index), &program.types, &[])?;
    }
    Ok(layouts)
}

/// What each type is to the machine, in a function and in memory.
pub struct Layouts {
    data: Vec<Option<Layout>>,
    /// What each kind of box holds.
    arcs: Vec<Type>,
}

/// One of the numbers that a value is, by how many bytes it takes in memory. They are ordered by that.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Leaf {
    I8 = 1,
    I32 = 4,
    I64 = 8,
}

impl Leaf {
    /// What it is in a function.
    pub fn local(self) -> ValType {
        match self {
            Leaf::I8 | Leaf::I32 => ValType::I32,
            Leaf::I64 => ValType::I64,
        }
    }
}

/// How a value lies in memory, in bytes.
#[derive(Clone, Debug, PartialEq)]
pub struct Memory {
    pub size: usize,
    /// Its address is a multiple of this.
    pub align: usize,
    /// Where each of its leaves is.
    pub places: Vec<usize>,
}

impl Layouts {
    pub fn leaves(&self, ty: Type) -> Vec<Leaf> {
        match ty {
            Type::I32 => vec![Leaf::I32],
            Type::Bool => vec![Leaf::I8],
            Type::Text => vec![Leaf::I64; 3],
            Type::Unit => vec![],
            Type::Arc(_) => vec![Leaf::I64],
            Type::Data(id) => self.of(id).leaves.clone(),
        }
    }

    pub fn locals(&self, ty: Type) -> Vec<ValType> {
        self.leaves(ty).into_iter().map(Leaf::local).collect()
    }

    /// The leaves of a case's fields as those fields have them, before the case shares them with others.
    pub fn own(&self, id: DataId, case: usize) -> Vec<Leaf> {
        let fields = self.of(id).cases[case].iter();
        fields.flat_map(|field| self.leaves(*field)).collect()
    }

    /// A type of one case needs none, as a struct is.
    pub fn tag(&self, id: DataId) -> Vec<Leaf> {
        tag(&self.of(id).cases)
    }

    /// Which of the leaves of a case's fields are those of the field of this number.
    pub fn field(&self, id: DataId, case: usize, number: usize) -> Range<usize> {
        let fields = self.of(id).cases[case].iter();
        ranges(fields.map(|field| self.leaves(*field).len()))[number].clone()
    }

    pub fn memory(&self, ty: Type) -> Memory {
        match ty {
            Type::Data(id) => self.of(id).memory.clone(),
            ty => in_a_row(self.leaves(ty).into_iter().map(alone)),
        }
    }

    /// Whether a value of the type may hold a box, so that something counts who holds the value.
    pub fn is_counted(&self, ty: Type) -> bool {
        match ty {
            Type::Arc(_) => true,
            Type::Data(id) => self.of(id).is_counted,
            Type::I32 | Type::Bool | Type::Text | Type::Unit => false,
        }
    }

    fn of(&self, id: DataId) -> &Layout {
        self.data[id.0].as_ref().unwrap()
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
// Structs and enums: each is laid out after what its fields hold. A box takes no more room for what is in it, so a type
// may hold itself through one, and in no other way
//

#[derive(Clone)]
struct Layout {
    /// The types of each case's fields.
    cases: Vec<Vec<Type>>,
    leaves: Vec<Leaf>,
    memory: Memory,
    is_counted: bool,
}

impl Layouts {
    /// `path` are the types that this one is in, each a field of the one before.
    fn enter(&mut self, id: DataId, types: &[Data], path: &[DataId]) -> Result<(), Diagnostic> {
        if self.data[id.0].is_some() {
            return Ok(());
        }
        if let Some(start) = path.iter().position(|it| *it == id) {
            return Err(no_size(types, &path[start..]));
        }
        let (cases, path) = (&types[id.0].cases, [path, &[id]].concat());
        for field in cases.iter().flatten() {
            if let Type::Data(held) = field {
                self.enter(*held, types, &path)?;
            }
        }
        self.data[id.0] = Some(self.layout(cases));
        Ok(())
    }

    /// Every leaf has one place, whatever the case, so a value is read and written without a look at its tag. A type of
    /// one case is C's struct of its fields.
    fn layout(&self, cases: &[Vec<Type>]) -> Layout {
        let all = cases.iter().map(|fields| {
            let leaves = fields.iter().map(|field| self.leaves(*field));
            leaves.collect::<Vec<_>>().concat()
        });
        let leaves = [tag(cases), shared(&all.collect::<Vec<_>>())].concat();
        let memory = match cases {
            [fields] => in_a_row(fields.iter().map(|field| self.memory(*field))),
            _ => in_a_row(leaves.iter().copied().map(alone)),
        };
        let mut fields = cases.iter().flatten();
        Layout {
            cases: cases.to_vec(),
            leaves,
            memory,
            is_counted: fields.any(|field| self.is_counted(*field)),
        }
    }
}

fn tag(cases: &[Vec<Type>]) -> Vec<Leaf> {
    match cases.len() {
        1 => vec![],
        _ => vec![Leaf::I32],
    }
}

/// A leaf that cases share is as wide as the widest of theirs.
fn shared(cases: &[Vec<Leaf>]) -> Vec<Leaf> {
    let count = cases.iter().map(Vec::len).max().unwrap_or(0);
    let widest = |index: usize| cases.iter().filter_map(|it| it.get(index)).max();
    (0..count).map(|index| *widest(index).unwrap()).collect()
}

/// `path` are types of which each holds the next, and the last holds the first.
fn no_size(types: &[Data], path: &[DataId]) -> Diagnostic {
    let held = path[1..].iter().chain(&path[..1]);
    let held: Vec<String> = held
        .map(|id| format!("holds `{}`", types[id.0].name))
        .collect();
    let (first, chain) = (&types[path[0].0], held.join(", which "));
    let message = format!(
        "`{}` has no size: it {chain}, with no `Arc` in between",
        first.name
    );
    Diagnostic {
        id: "no-size",
        place: first.place.clone(),
        message,
    }
}

//
// Memory, as C lays out a struct
//

fn alone(leaf: Leaf) -> Memory {
    Memory {
        size: leaf as usize,
        align: leaf as usize,
        places: vec![0],
    }
}

/// Each part starts at the next multiple of its alignment. The whole has the largest of theirs, and a size that is a
/// multiple of it.
fn in_a_row(parts: impl Iterator<Item = Memory>) -> Memory {
    let (mut end, mut align, mut places) = (0usize, 1, Vec::new());
    for part in parts {
        let start = end.next_multiple_of(part.align);
        places.extend(part.places.iter().map(|place| start + place));
        end = start + part.size;
        align = align.max(part.align);
    }
    Memory {
        size: end.next_multiple_of(align),
        align,
        places,
    }
}

//
// In which order a release goes through a value
//

impl Layouts {
    /// The fields of a case that hold a box. The last is released by a tail call, and any other call holds a frame while
    /// it runs. So what may hold a value of the type itself comes last: a chain of them takes no stack.
    pub fn released(&self, id: DataId, case: usize) -> Vec<usize> {
        let fields = &self.of(id).cases[case];
        let counted = (0..fields.len()).filter(|number| self.is_counted(fields[*number]));
        let mut counted: Vec<usize> = counted.collect();
        counted.sort_by_key(|number| self.leads_to(fields[*number], id, &mut Vec::new()));
        counted
    }

    /// Whether a value of a type may hold one of `id`, in a box or not. `been` are the types that this has been through.
    fn leads_to(&self, ty: Type, id: DataId, been: &mut Vec<Type>) -> bool {
        if ty == Type::Data(id) {
            return true;
        }
        if been.contains(&ty) {
            return false;
        }
        been.push(ty);
        match ty {
            Type::Arc(ArcId(arc)) => self.leads_to(self.arcs[arc], id, been),
            Type::Data(other) => {
                let mut fields = self.of(other).cases.iter().flatten();
                fields.any(|field| self.leads_to(*field, id, been))
            }
            Type::I32 | Type::Bool | Type::Text | Type::Unit => false,
        }
    }
}
