use std::collections::BTreeSet;

use crate::ir::{Block, Body, Function, Local, Program, Statement, Value};
use crate::layout::Layouts;
use crate::primitives::Code;

//
// Public API
//

/// Writes where each box gains a holder and where it loses one, so that it is freed as soon as nothing needs it (Reinking,
/// Xie, de Moura and Leijen, "Perceus: garbage free reference counting with reuse", 2021; this is its first form, without
/// the reuse). A function owns what it is passed, and is counted from its own body alone.
pub fn count(program: Program, layouts: &Layouts) -> Program {
    let functions = program.functions.into_iter();
    Program {
        functions: functions.map(|it| function(it, layouts)).collect(),
        ..program
    }
}

fn function(function: Function, layouts: &Layouts) -> Function {
    let Body::Block(block) = function.body else {
        return function;
    };
    let locals = function.locals.iter();
    let counting = Counting {
        is_counted: locals.map(|ty| layouts.is_counted(*ty)).collect(),
    };
    let owned = counting.of_counted((0..function.parameters).map(Local));
    let (block, needed) = counting.block(block, &Needed::new());
    Function {
        body: Body::Block(releasing(&owned, &needed, block)),
        ..function
    }
}

//
// What each form does with the locals that it names
//

struct Uses<'v> {
    /// Each goes on into what is made here, or to the function that is called. A local may be here twice.
    consumed: &'v [Local],
    /// It is only looked into.
    read: Option<Local>,
    /// Whether the value is part of what something else holds, or else is made here, for whoever takes it.
    is_shared: bool,
}

fn uses(value: &Value) -> Uses<'_> {
    let made_of = |consumed| Uses {
        consumed,
        read: None,
        is_shared: false,
    };
    let part_of = |held: &Local| Uses {
        consumed: &[],
        read: Some(*held),
        is_shared: true,
    };
    match value {
        Value::Number(_) | Value::Text(_) | Value::Unit => made_of(&[]),
        Value::Copy(from) => made_of(std::slice::from_ref(from)),
        Value::Make(_, parts) | Value::Call(_, parts) => made_of(parts),
        Value::Operate(primitive, operands) => match primitive.code {
            Code::Box | Code::Inline(_) | Code::Call(_) => made_of(operands),
            Code::Unbox => part_of(&operands[0]),
        },
        Value::Field(subject, ..) | Value::Tag(subject) => part_of(subject),
        Value::Constant(_) => Uses {
            consumed: &[],
            read: None,
            is_shared: true,
        },
    }
}

//
// The walk, from the last statement of a block to its first
//

/// The counted locals that a later statement uses. Each is held once from here to there.
type Needed = BTreeSet<Local>;

struct Counting {
    /// Whether each local may hold a box. The others have no counts, and are never needed.
    is_counted: Vec<bool>,
}

impl Counting {
    /// `needed` is what is needed after the block. It gives what is needed before it.
    fn block(&self, block: Block, needed: &Needed) -> (Block, Needed) {
        let mut needed = needed.clone();
        let backward = block.into_iter().rev();
        let backward = backward.map(|statement| self.statement(statement, &mut needed));
        let backward: Vec<Block> = backward.collect();
        let counted = backward.into_iter().rev().flatten().collect();
        (counted, needed)
    }

    /// The statement, with the counts to change before it and after it. `needed` goes from what is needed after to what
    /// is before. Nothing comes after a `Return` or a `Tail`.
    fn statement(&self, statement: Statement, needed: &mut Needed) -> Block {
        match statement {
            Statement::Let(local, value) => {
                let uses = uses(&value);
                let after = [
                    self.bound(local, uses.is_shared, needed),
                    self.read(uses.read, needed),
                ];
                let before = self.consumed(uses.consumed, needed).into_iter();
                let bound = before.chain([Statement::Let(local, value)]);
                bound.chain(after.into_iter().flatten()).collect()
            }
            Statement::Switch(number, taken, blocks) => {
                let blocks = self.blocks(blocks, needed);
                vec![Statement::Switch(number, taken, blocks)]
            }
            Statement::Return(local) => {
                *needed = self.of_counted([local]);
                vec![Statement::Return(local)]
            }
            Statement::Tail(function, arguments) => {
                needed.clear();
                let before = self.consumed(&arguments, needed).into_iter();
                before
                    .chain([Statement::Tail(function, arguments)])
                    .collect()
            }
            Statement::Retain(_) | Statement::Release(_) => unreachable!("this pass adds them"),
        }
    }

    /// What is made here is held already, and what is shared is held by something else.
    fn bound(&self, local: Local, is_shared: bool, needed: &mut Needed) -> Option<Statement> {
        let is_needed = needed.remove(&local);
        let change = match (is_needed, is_shared) {
            (true, true) => Some(Statement::Retain(local)),
            (false, false) => Some(Statement::Release(local)),
            (true, false) | (false, true) => None,
        };
        change.filter(|_| self.is_counted[local.0])
    }

    /// Something holds a local while it is read, and lets it go if that was the last use.
    fn read(&self, local: Option<Local>, needed: &mut Needed) -> Option<Statement> {
        let is_last = |local: &Local| self.is_counted[local.0] && needed.insert(*local);
        local.filter(is_last).map(Statement::Release)
    }

    /// The last use of a local takes it, and any other gets a hold of its own.
    fn consumed(&self, locals: &[Local], needed: &mut Needed) -> Vec<Statement> {
        let counted = locals.iter().rev().filter(|it| self.is_counted[it.0]);
        let kept = counted.filter(|local| !needed.insert(**local));
        kept.map(|local| Statement::Retain(*local)).collect()
    }

    /// One of the blocks runs, and releases first what only others need. Where there is none, nothing after is reached.
    fn blocks(&self, blocks: Vec<Block>, needed: &mut Needed) -> Vec<Block> {
        let counted = blocks.into_iter().map(|block| self.block(block, needed));
        let counted: Vec<(Block, Needed)> = counted.collect();
        if !counted.is_empty() {
            *needed = counted.iter().flat_map(|(_, own)| own).copied().collect();
        }
        let counted = counted.into_iter();
        counted
            .map(|(block, own)| releasing(needed, &own, block))
            .collect()
    }

    fn of_counted(&self, locals: impl IntoIterator<Item = Local>) -> Needed {
        let locals = locals.into_iter();
        locals.filter(|local| self.is_counted[local.0]).collect()
    }
}

/// The block, once it has released what is held and it does not need.
fn releasing(held: &Needed, needed: &Needed, block: Block) -> Block {
    let released = held
        .difference(needed)
        .map(|local| Statement::Release(*local));
    released.chain(block).collect()
}
