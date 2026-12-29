//
// A WebAssembly module
//

pub struct Module {
    pub functions: Vec<Function>,
    pub exports: Vec<Export>,
}

pub struct Function {
    pub results: Vec<ValType>,
    pub locals: Vec<ValType>,
    pub body: Vec<Instr>,
}

pub struct Export {
    pub name: &'static str,
    pub function: usize,
}

#[derive(Clone, Copy)]
pub enum ValType {
    I32 = 0x7F,
}

pub enum Instr {
    LocalGet(usize),
    LocalSet(usize),
    I32Const(i32),
}

//
// Its bytes: a header, then sections in the order of their numbers
//

pub fn encode(module: &Module) -> Vec<u8> {
    let type_indices: Vec<usize> = (0..module.functions.len()).collect();
    [
        b"\0asm\x01\0\0\0".to_vec(),
        section(1, vector(&module.functions, signature)),
        section(3, vector(&type_indices, |index| unsigned(*index as u64))),
        section(7, vector(&module.exports, export)),
        section(10, vector(&module.functions, code)),
    ]
    .concat()
}

fn signature(function: &Function) -> Vec<u8> {
    let results = vector(&function.results, |ty| vec![*ty as u8]);
    [vec![0x60, 0], results].concat()
}

fn export(export: &Export) -> Vec<u8> {
    let function = unsigned(export.function as u64);
    [sized(export.name.into()), vec![0x00], function].concat()
}

fn code(function: &Function) -> Vec<u8> {
    let locals = vector(&function.locals, |ty| vec![1, *ty as u8]);
    let body: Vec<u8> = function.body.iter().flat_map(instruction).collect();
    sized([locals, body, vec![END]].concat())
}

const END: u8 = 0x0B;

fn instruction(instruction: &Instr) -> Vec<u8> {
    let (code, operand) = match *instruction {
        Instr::LocalGet(local) => (0x20, unsigned(local as u64)),
        Instr::LocalSet(local) => (0x21, unsigned(local as u64)),
        Instr::I32Const(number) => (0x41, signed(number.into())),
    };
    [vec![code], operand].concat()
}

//
// Sections, vectors, and numbers in LEB128: seven bits to a byte, the lowest first, and the high bit set on every
// byte but the last
//

fn section(number: u8, content: Vec<u8>) -> Vec<u8> {
    [vec![number], sized(content)].concat()
}

fn vector<T>(items: &[T], encode: impl Fn(&T) -> Vec<u8>) -> Vec<u8> {
    let count = unsigned(items.len() as u64);
    count
        .into_iter()
        .chain(items.iter().flat_map(encode))
        .collect()
}

fn sized(content: Vec<u8>) -> Vec<u8> {
    [unsigned(content.len() as u64), content].concat()
}

fn unsigned(number: u64) -> Vec<u8> {
    let (low, rest) = (number as u8 & 0x7F, number >> 7);
    match rest {
        0 => vec![low],
        _ => [vec![low | 0x80], unsigned(rest)].concat(),
    }
}

/// The last byte's second-highest bit is the number's sign.
fn signed(number: i64) -> Vec<u8> {
    let (low, rest) = (number as u8 & 0x7F, number >> 6);
    match rest {
        0 | -1 => vec![low],
        _ => [vec![low | 0x80], signed(number >> 7)].concat(),
    }
}
