//! What the compiler itself supplies. A row says one operation twice, once for the kernel and once for the machine,
//! and nothing but the programs in `tests/programs` shows that the two agree.

use crate::wasm::Instr;
use Code::{Call, Inline};

//
// A row
//

pub struct Primitive {
    /// What an extern of the prelude's from `"volute"` calls it. The extern states its type.
    pub name: &'static str,
    /// The constant of the base that it is to the kernel, which compares that constant's type with the one stated.
    pub kernel: &'static str,
    pub code: Code,
}

/// What to run once the operands are on the stack.
pub enum Code {
    Inline(&'static [Instr]),
    Call(Helper),
}

/// A function that `emit` writes, where no instruction gives an answer for every operand.
#[derive(Clone, Copy)]
pub enum Helper {
    Quotient,
    Remainder,
}

//
// The table
//

macro_rules! primitives {
    ($($name:literal = $kernel:literal, $code:expr;)*) => {
        pub static PRIMITIVES: &[Primitive] = &[$(Primitive {
            name: $name,
            kernel: $kernel,
            code: $code,
        }),*];
    };
}

primitives! {
    "i32.add" = "Volute.i32.add", Inline(&[Instr::I32Add]);
    "i32.sub" = "Volute.i32.sub", Inline(&[Instr::I32Sub]);
    "i32.mul" = "Volute.i32.mul", Inline(&[Instr::I32Mul]);
    "i32.quo" = "Int32.div", Call(Helper::Quotient);
    "i32.rem" = "Int32.mod", Call(Helper::Remainder);
    "i32.neg" = "Int32.neg", Inline(&[Instr::I32Const(-1), Instr::I32Mul]);

    "i32.lt" = "Volute.i32.lt", Inline(&[Instr::I32LtS]);
    "i32.le" = "Volute.i32.le", Inline(&[Instr::I32LeS]);
    "i32.eq" = "Volute.i32.eq", Inline(&[Instr::I32Eq]);

    "i32.and" = "Volute.i32.and", Inline(&[Instr::I32And]);
    "i32.or"  = "Volute.i32.or",  Inline(&[Instr::I32Or]);
    "i32.xor" = "Volute.i32.xor", Inline(&[Instr::I32Xor]);
    "i32.not" = "Volute.i32.not", Inline(&[Instr::I32Const(-1), Instr::I32Xor]);
    "i32.shl" = "Volute.i32.shl", Inline(&[Instr::I32Shl]);
    "i32.shr" = "Volute.i32.shr", Inline(&[Instr::I32ShrS]);

    "bool.eq"  = "Volute.bool.eq", Inline(&[Instr::I32Eq]);
    "bool.not" = "Bool.not",       Inline(&[Instr::I32Eqz]);
}
