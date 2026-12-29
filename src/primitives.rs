//! What the compiler itself supplies. A row says one operation twice, once for the kernel and once for the machine,
//! and nothing but the programs in `tests/programs` shows that the two agree.

use crate::core::Builtin::{self, Bool, I32};
use crate::wasm::Instr;
use Code::{Call, Inline};

//
// A row
//

pub struct Primitive {
    pub operator: &'static str,
    pub operands: &'static [Builtin],
    pub result: Builtin,
    /// The constant of the base that it is to the kernel.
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
    ($($operator:literal ($($operand:ident),*) $result:ident = $kernel:literal, $code:expr;)*) => {
        pub static PRIMITIVES: &[Primitive] = &[$(Primitive {
            operator: $operator,
            operands: &[$($operand),*],
            result: $result,
            kernel: $kernel,
            code: $code,
        }),*];
    };
}

primitives! {
    "+"  (I32, I32) I32  = "Volute.i32.add", Inline(&[Instr::I32Add]);
    "-"  (I32, I32) I32  = "Volute.i32.sub", Inline(&[Instr::I32Sub]);
    "*"  (I32, I32) I32  = "Volute.i32.mul", Inline(&[Instr::I32Mul]);
    "/"  (I32, I32) I32  = "Int32.div", Call(Helper::Quotient);
    "%"  (I32, I32) I32  = "Int32.mod", Call(Helper::Remainder);
    "-"  (I32)      I32  = "Int32.neg", Inline(&[Instr::I32Const(-1), Instr::I32Mul]);

    "<"  (I32, I32) Bool = "Volute.i32.lt", Inline(&[Instr::I32LtS]);
    "<=" (I32, I32) Bool = "Volute.i32.le", Inline(&[Instr::I32LeS]);
    "==" (I32, I32) Bool = "Volute.i32.eq", Inline(&[Instr::I32Eq]);

    "&"  (I32, I32) I32  = "Volute.i32.and", Inline(&[Instr::I32And]);
    "|"  (I32, I32) I32  = "Volute.i32.or",  Inline(&[Instr::I32Or]);
    "^"  (I32, I32) I32  = "Volute.i32.xor", Inline(&[Instr::I32Xor]);
    "~"  (I32)      I32  = "Volute.i32.not", Inline(&[Instr::I32Const(-1), Instr::I32Xor]);
    "<<" (I32, I32) I32  = "Volute.i32.shl", Inline(&[Instr::I32Shl]);
    ">>" (I32, I32) I32  = "Volute.i32.shr", Inline(&[Instr::I32ShrS]);

    "==" (Bool, Bool) Bool = "Volute.bool.eq", Inline(&[Instr::I32Eq]);
    "!"  (Bool)       Bool = "Bool.not",       Inline(&[Instr::I32Eqz]);
}
