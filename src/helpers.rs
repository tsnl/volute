//! The functions that are the same in every module: division where no instruction gives an answer for every operand.
//! `i32.div_s` traps on a zero divisor, and on the least number over -1, whose quotient does not fit; `i32.rem_s` on a
//! zero divisor alone.

use crate::wasm::{Function, Instr, ValType};

//
// Public API
//

/// The functions, in their order.
#[derive(Clone, Copy)]
pub enum Helper {
    Quotient,
    Remainder,
}

pub const HELPERS: usize = 2;

pub fn helpers() -> [Function; HELPERS] {
    [quotient(), remainder()]
}

//
// Each test that ends with an answer, and then the instruction
//

const DIVIDEND: Instr = Instr::LocalGet(0);
const DIVISOR: Instr = Instr::LocalGet(1);

fn quotient() -> Function {
    let least_over_minus_one = [Instr::I32Const(0), DIVIDEND, Instr::I32Sub];
    let body = [
        when_divisor_is(0, &[Instr::I32Const(0)]),
        when_divisor_is(-1, &least_over_minus_one),
        vec![DIVIDEND, DIVISOR, Instr::I32DivS],
    ];
    divided(body.concat())
}

fn remainder() -> Function {
    let by_zero = when_divisor_is(0, &[DIVIDEND]);
    divided([by_zero, vec![DIVIDEND, DIVISOR, Instr::I32RemS]].concat())
}

fn divided(body: Vec<Instr>) -> Function {
    Function {
        parameters: vec![ValType::I32, ValType::I32],
        results: vec![ValType::I32],
        locals: vec![],
        body,
    }
}

fn when_divisor_is(number: i32, answer: &[Instr]) -> Vec<Instr> {
    let test = [DIVISOR, Instr::I32Const(number), Instr::I32Eq, Instr::If];
    [&test, answer, &[Instr::Return, Instr::End]].concat()
}
