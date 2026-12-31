//! What the compiler itself supplies. A row says one operation three times: for the kernel, for the machine, and for the
//! compiler, which works statements out. The programs in `tests/programs` show that the first two agree, and
//! `tests/facts.rs` that the first and the last do.

use crate::helpers::Helper;
use crate::wasm::Instr;
use Code::{Call, Inline};

//
// A row
//

pub struct Primitive {
    /// What an extern of the compiler's own from `"volute"` calls it. The extern states its type.
    pub name: &'static str,
    pub operator: Option<Operator>,
    /// The constant of the base that it is to the kernel, which compares that constant's type with the one stated.
    pub kernel: &'static str,
    pub code: Code,
}

/// What the compiler works out by itself, on numbers.
pub struct Operator {
    /// How a message writes it.
    pub symbol: &'static str,
    /// What it gives for its operands, where a `bool` is 0 or 1. One that takes a single operand ignores the second.
    pub gives: fn(i32, i32) -> i32,
}

/// What it is to the machine: what to run once the operands are on the stack.
pub enum Code {
    Inline(&'static [Instr]),
    Call(Helper),
    /// Puts its operand in a block of memory of its own.
    Box,
    /// Reads what is in one.
    Unbox,
}

//
// The table
//

macro_rules! primitives {
    (@) => { None };
    (@ $symbol:literal $gives:expr) => { Some(Operator { symbol: $symbol, gives: $gives }) };
    ($($name:literal $($symbol:literal)? = $kernel:literal $(, $gives:expr)? => $code:expr;)*) => {
        pub static PRIMITIVES: &[Primitive] = &[$(Primitive {
            name: $name,
            operator: primitives!(@ $($symbol $gives)?),
            kernel: $kernel,
            code: $code,
        }),*];
    };
}

primitives! {
    "i32.add" "+" = "Volute.i32.add", i32::wrapping_add => Inline(&[Instr::I32Add]);
    "i32.sub" "-" = "Volute.i32.sub", i32::wrapping_sub => Inline(&[Instr::I32Sub]);
    "i32.mul" "*" = "Volute.i32.mul", i32::wrapping_mul => Inline(&[Instr::I32Mul]);
    "i32.quo" "/" = "Volute.i32.quo", |a, b| if b == 0 { 0 } else { a.wrapping_div(b) } => Call(Helper::Quotient);
    "i32.rem" "%" = "Volute.i32.rem", |a, b| if b == 0 { a } else { a.wrapping_rem(b) } => Call(Helper::Remainder);
    "i32.neg" "-" = "Volute.i32.neg", |a, _| a.wrapping_neg() => Inline(&[Instr::I32Const(-1), Instr::I32Mul]);

    "i32.lt" "<"  = "Volute.i32.lt", |a, b| (a < b).into() => Inline(&[Instr::I32LtS]);
    "i32.le" "<=" = "Volute.i32.le", |a, b| (a <= b).into() => Inline(&[Instr::I32LeS]);
    "i32.eq" "==" = "Volute.i32.eq", |a, b| (a == b).into() => Inline(&[Instr::I32Eq]);

    "i32.and" "&"  = "Volute.i32.and", |a, b| a & b => Inline(&[Instr::I32And]);
    "i32.or"  "|"  = "Volute.i32.or",  |a, b| a | b => Inline(&[Instr::I32Or]);
    "i32.xor" "^"  = "Volute.i32.xor", |a, b| a ^ b => Inline(&[Instr::I32Xor]);
    "i32.not" "~"  = "Volute.i32.not", |a, _| !a => Inline(&[Instr::I32Const(-1), Instr::I32Xor]);
    "i32.shl" "<<" = "Volute.i32.shl", |a, b| a << (b & 31) => Inline(&[Instr::I32Shl]);
    "i32.shr" ">>" = "Volute.i32.shr", |a, b| a >> (b & 31) => Inline(&[Instr::I32ShrS]);

    "bool.eq"  "==" = "Volute.bool.eq", |a, b| (a == b).into() => Inline(&[Instr::I32Eq]);
    "bool.not" "!"  = "Bool.not",       |a, _| (a == 0).into() => Inline(&[Instr::I32Eqz]);

    // Theorems, which are not run.
    "i32.le_of_lt" = "Volute.i32.le_of_lt" => Inline(&[]);
    "i32.le_trans" = "Volute.i32.le_trans" => Inline(&[]);
    "i32.same_of_le" = "Volute.i32.same_of_le" => Inline(&[]);
    "i32.zero_add" = "Volute.i32.zero_add" => Inline(&[]);
    "i32.add_comm" = "Volute.i32.add_comm" => Inline(&[]);
    "i32.add_assoc" = "Volute.i32.add_assoc" => Inline(&[]);

    "arc.new" = "Volute.arc.new" => Code::Box;
    "arc.get" = "Volute.arc.get" => Code::Unbox;
}
