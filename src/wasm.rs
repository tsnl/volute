//
// A WebAssembly module
//

pub struct Module {
    pub functions: Vec<Function>,
    /// Each starts as zero.
    pub globals: Vec<ValType>,
    pub exports: Vec<Export>,
}

pub struct Function {
    pub parameters: Vec<ValType>,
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

#[derive(Clone)]
pub enum Instr {
    Unreachable,
    Block,
    If,
    Else,
    End,
    /// Goes to the end of a `Block` or an `If` around it, with this many others in between.
    Br(usize),
    /// Takes a number and goes where the list says for it, or to the innermost if the list ends before.
    BrTable(Vec<usize>),
    Return,
    Call(usize),
    /// A call that takes the place of the function that makes it, so that it uses no stack.
    ReturnCall(usize),
    LocalGet(usize),
    LocalSet(usize),
    GlobalGet(usize),
    GlobalSet(usize),
    I32Const(i32),
    I32Eqz,
    I32Eq,
    I32LtS,
    I32LeS,
    I32Add,
    I32Sub,
    I32Mul,
    I32DivS,
    I32RemS,
    I32And,
    I32Or,
    I32Xor,
    I32Shl,
    I32ShrS,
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
        section(6, vector(&module.globals, global)),
        section(7, vector(&module.exports, export)),
        section(10, vector(&module.functions, code)),
    ]
    .concat()
}

fn signature(function: &Function) -> Vec<u8> {
    let types = |types: &[ValType]| vector(types, |ty| vec![*ty as u8]);
    [
        vec![0x60],
        types(&function.parameters),
        types(&function.results),
    ]
    .concat()
}

fn global(ty: &ValType) -> Vec<u8> {
    let (is_mutable, zero) = (0x01, instruction(&Instr::I32Const(0)));
    [vec![*ty as u8, is_mutable], zero, instruction(&Instr::End)].concat()
}

fn export(export: &Export) -> Vec<u8> {
    let function = unsigned(export.function as u64);
    [sized(export.name.into()), vec![0x00], function].concat()
}

fn code(function: &Function) -> Vec<u8> {
    let locals = vector(&function.locals, |ty| vec![1, *ty as u8]);
    let body = function.body.iter().chain([&Instr::End]);
    sized([locals, body.flat_map(instruction).collect()].concat())
}

/// The type of a `Block` or an `If` that leaves nothing on the stack.
const NO_RESULT: u8 = 0x40;

fn instruction(instruction: &Instr) -> Vec<u8> {
    let (code, operand) = match instruction {
        Instr::Unreachable => (0x00, vec![]),
        Instr::Block => (0x02, vec![NO_RESULT]),
        Instr::If => (0x04, vec![NO_RESULT]),
        Instr::Else => (0x05, vec![]),
        Instr::End => (0x0B, vec![]),
        Instr::Br(depth) => (0x0C, unsigned(*depth as u64)),
        Instr::BrTable(depths) => {
            let depths = vector(depths, |depth| unsigned(*depth as u64));
            (0x0E, [depths, unsigned(0)].concat())
        }
        Instr::Return => (0x0F, vec![]),
        Instr::Call(function) => (0x10, unsigned(*function as u64)),
        Instr::ReturnCall(function) => (0x12, unsigned(*function as u64)),
        Instr::LocalGet(local) => (0x20, unsigned(*local as u64)),
        Instr::LocalSet(local) => (0x21, unsigned(*local as u64)),
        Instr::GlobalGet(global) => (0x23, unsigned(*global as u64)),
        Instr::GlobalSet(global) => (0x24, unsigned(*global as u64)),
        Instr::I32Const(number) => (0x41, signed((*number).into())),
        Instr::I32Eqz => (0x45, vec![]),
        Instr::I32Eq => (0x46, vec![]),
        Instr::I32LtS => (0x48, vec![]),
        Instr::I32LeS => (0x4C, vec![]),
        Instr::I32Add => (0x6A, vec![]),
        Instr::I32Sub => (0x6B, vec![]),
        Instr::I32Mul => (0x6C, vec![]),
        Instr::I32DivS => (0x6D, vec![]),
        Instr::I32RemS => (0x6F, vec![]),
        Instr::I32And => (0x71, vec![]),
        Instr::I32Or => (0x72, vec![]),
        Instr::I32Xor => (0x73, vec![]),
        Instr::I32Shl => (0x74, vec![]),
        Instr::I32ShrS => (0x75, vec![]),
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
