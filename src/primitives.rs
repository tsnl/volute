//! What the compiler itself supplies. A row says one operation three times: for the kernel, for the machine, and for the
//! compiler, which works statements out. The programs in `tests/programs` show that the first two agree, and
//! `tests/facts.rs` that the first and the last do.

use crate::wasm::Instr::{self, Else, End, I32Const, IfNumber, LocalGet, Number};
use crate::wasm::Numeric::*;

pub struct Primitive {
    /// What an extern of the compiler's own from `"volute"` calls it. The extern states its type. To the kernel it is the
    /// constant `Volute.` of this name in the base, whose type the kernel compares with that.
    pub name: &'static str,
    /// What the compiler works out by itself.
    pub operator: Option<Operator>,
    /// What is run, where the locals `A` and `B` are the operands.
    pub code: &'static [Instr],
}

pub struct Operator {
    /// How a message writes it.
    pub symbol: &'static str,
    /// What it gives for its operands, where a `bool` is 0 or 1. One that takes a single operand ignores the second.
    pub gives: fn(i32, i32) -> i32,
}

const A: Instr = LocalGet(0);
const B: Instr = LocalGet(1);

#[rustfmt::skip]
pub static PRIMITIVES: &[Primitive] = &[
    operator("i32.add", "+", i32::wrapping_add, &[A, B, Number(Add)]),
    operator("i32.sub", "-", i32::wrapping_sub, &[A, B, Number(Sub)]),
    operator("i32.mul", "*", i32::wrapping_mul, &[A, B, Number(Mul)]),
    operator("i32.quo", "/", |a, b| if b == 0 { 0 } else { a.wrapping_div(b) }, QUOTIENT),
    operator("i32.rem", "%", |a, b| if b == 0 { a } else { a.wrapping_rem(b) }, REMAINDER),
    operator("i32.neg", "-", |a, _| a.wrapping_neg(), &[I32Const(0), A, Number(Sub)]),

    operator("i32.lt", "<", |a, b| (a < b).into(), &[A, B, Number(LtS)]),
    operator("i32.le", "<=", |a, b| (a <= b).into(), &[A, B, Number(LeS)]),
    operator("i32.eq", "==", |a, b| (a == b).into(), &[A, B, Number(Eq)]),

    operator("i32.and", "&", |a, b| a & b, &[A, B, Number(And)]),
    operator("i32.or", "|", |a, b| a | b, &[A, B, Number(Or)]),
    operator("i32.xor", "^", |a, b| a ^ b, &[A, B, Number(Xor)]),
    operator("i32.not", "~", |a, _| !a, &[A, I32Const(-1), Number(Xor)]),
    operator("i32.shl", "<<", |a, b| a << (b & 31), &[A, B, Number(Shl)]),
    operator("i32.shr", ">>", |a, b| a >> (b & 31), &[A, B, Number(ShrS)]),

    operator("bool.eq", "==", |a, b| (a == b).into(), &[A, B, Number(Eq)]),
    operator("bool.not", "!", |a, _| (a == 0).into(), &[A, Number(Eqz)]),

    theorem("i32.le_of_lt"),
    theorem("i32.le_trans"),
    theorem("i32.same_of_le"),
    theorem("i32.zero_add"),
    theorem("i32.add_comm"),
    theorem("i32.add_assoc"),
];

/// Over 0 and over -1, where `i32.div_s` may trap, the quotient is the product.
#[rustfmt::skip]
const QUOTIENT: &[Instr] = &[
    B, I32Const(1), Number(Add), I32Const(2), Number(LtU),
    IfNumber, A, B, Number(Mul), Else, A, B, Number(DivS), End,
];
const REMAINDER: &[Instr] = &[B, Number(Eqz), IfNumber, A, Else, A, B, Number(RemS), End];

const fn operator(
    name: &'static str,
    symbol: &'static str,
    gives: fn(i32, i32) -> i32,
    code: &'static [Instr],
) -> Primitive {
    let operator = Some(Operator { symbol, gives });
    Primitive {
        name,
        operator,
        code,
    }
}

/// It is not run.
const fn theorem(name: &'static str) -> Primitive {
    Primitive {
        name,
        operator: None,
        code: &[],
    }
}
