//
// A WebAssembly module
//

pub struct Module {
    pub imports: Vec<Import>,
    pub functions: Vec<Function>,
    /// Each starts as zero.
    pub globals: Vec<ValType>,
    pub exports: Vec<Export>,
    /// What the memory starts with, at address 0. An address is an `i64`.
    pub data: Vec<u8>,
}

pub struct Import {
    pub module: String,
    pub name: String,
    pub parameters: Vec<ValType>,
    pub results: Vec<ValType>,
}

pub struct Function {
    pub parameters: Vec<ValType>,
    pub results: Vec<ValType>,
    pub locals: Vec<ValType>,
    pub body: Vec<Instr>,
}

pub enum Export {
    Function(&'static str, usize),
    Global(&'static str, usize),
    Memory(&'static str),
}

#[derive(Clone, Copy, PartialEq)]
pub enum ValType {
    I32 = 0x7F,
    I64 = 0x7E,
    F64 = 0x7C,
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
    /// Calls an import, by its number among the imports.
    CallImport(usize),
    /// A call that takes the place of the function that makes it, so that it uses no stack.
    ReturnCall(usize),
    LocalGet(usize),
    LocalSet(usize),
    GlobalGet(usize),
    GlobalSet(usize),
    /// These take an address, and what to store. Each goes this many bytes further.
    I32Load(usize),
    I32Load8U(usize),
    I64Load(usize),
    I32Store(usize),
    I32Store8(usize),
    I64Store(usize),
    /// How many pages there are.
    MemorySize,
    /// Adds this many pages, and gives how many there were, or -1 if there is no room.
    MemoryGrow,
    /// These change the number at an address in one step, and give what it was.
    I64AtomicRmwAdd,
    I64AtomicRmwSub,
    I32Const(i32),
    I64Const(i64),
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
    I64Eqz,
    I64Eq,
    I64LtS,
    I64GtU,
    I64Add,
    I64Sub,
    I64Shl,
    I64ShrU,
    I32WrapI64,
    I64ExtendI32U,
    F64ConvertI64U,
}

//
// Its bytes: a header, then sections in the order of their numbers
//

/// Imports are numbered before functions, and each of either has a type of its own, of the same number.
pub fn encode(module: &Module) -> Vec<u8> {
    let imported = module.imports.len();
    let imports: Vec<(usize, &Import)> = module.imports.iter().enumerate().collect();
    let functions: Vec<usize> = (imported..imported + module.functions.len()).collect();
    let of_imports = module
        .imports
        .iter()
        .map(|it| [&it.parameters, &it.results]);
    let of_functions = module
        .functions
        .iter()
        .map(|it| [&it.parameters, &it.results]);
    let signatures: Vec<[&Vec<ValType>; 2]> = of_imports.chain(of_functions).collect();
    [
        b"\0asm\x01\0\0\0".to_vec(),
        section(1, vector(&signatures, signature)),
        section(2, vector(&imports, |(number, it)| import(it, *number))),
        section(3, vector(&functions, |number| unsigned(*number as u64))),
        section(5, vector(&[module.data.len()], |length| memory(*length))),
        section(6, vector(&module.globals, global)),
        section(7, vector(&module.exports, |it| export(it, imported))),
        section(10, vector(&module.functions, |it| code(it, imported))),
        section(11, vector(&[&module.data], |data| segment(data))),
    ]
    .concat()
}

/// The parameters and the results.
fn signature(types: &[&Vec<ValType>; 2]) -> Vec<u8> {
    let [parameters, results] = types.map(|types| vector(types, |ty| vec![*ty as u8]));
    [vec![0x60], parameters, results].concat()
}

fn import(import: &Import, ty: usize) -> Vec<u8> {
    let [module, name] = [&import.module, &import.name].map(|text| sized(text.clone().into()));
    [module, name, vec![FUNCTION], unsigned(ty as u64)].concat()
}

/// Of as many pages as the data needs, with no most that it may grow to.
fn memory(data: usize) -> Vec<u8> {
    const OF_64_BITS: u8 = 0x04;
    let pages = data.div_ceil(PAGE) as u64;
    [vec![OF_64_BITS], unsigned(pages)].concat()
}

pub const PAGE: usize = 1 << 16;

fn global(ty: &ValType) -> Vec<u8> {
    let (is_mutable, zero) = (0x01, instruction(&zero(*ty), 0));
    [vec![*ty as u8, is_mutable], zero, vec![END]].concat()
}

pub fn zero(ty: ValType) -> Instr {
    match ty {
        ValType::I32 => Instr::I32Const(0),
        ValType::I64 => Instr::I64Const(0),
        ValType::F64 => unreachable!("only what crosses to the host is one"),
    }
}

fn export(export: &Export, imported: usize) -> Vec<u8> {
    let (name, kind, number) = match export {
        Export::Function(name, number) => (name, FUNCTION, imported + number),
        Export::Global(name, number) => (name, GLOBAL, *number),
        Export::Memory(name) => (name, MEMORY, 0),
    };
    let name = sized(name.as_bytes().to_vec());
    [name, vec![kind], unsigned(number as u64)].concat()
}

const FUNCTION: u8 = 0x00;
const MEMORY: u8 = 0x02;
const GLOBAL: u8 = 0x03;

fn code(function: &Function, imported: usize) -> Vec<u8> {
    let locals = vector(&function.locals, |ty| vec![1, *ty as u8]);
    let body = function.body.iter();
    let body = body.flat_map(|it| instruction(it, imported)).collect();
    sized([locals, body, vec![END]].concat())
}

fn segment(data: &[u8]) -> Vec<u8> {
    const AT_AN_ADDRESS: u8 = 0x00;
    let address = instruction(&Instr::I64Const(0), 0);
    [
        vec![AT_AN_ADDRESS],
        address,
        vec![END],
        sized(data.to_vec()),
    ]
    .concat()
}

/// The type of a `Block` or an `If` that leaves nothing on the stack.
const NO_RESULT: u8 = 0x40;

const END: u8 = 0x0B;

/// What every atomic instruction begins with.
const ATOMIC: u8 = 0xFE;

fn instruction(instruction: &Instr, imported: usize) -> Vec<u8> {
    let function = |number: &usize| unsigned((imported + number) as u64);
    // The address is a multiple of 2 to the power of `align`.
    let place = |align: u8, offset: &usize| [vec![align], unsigned(*offset as u64)].concat();
    let (code, operand) = match instruction {
        Instr::Unreachable => (0x00, vec![]),
        Instr::Block => (0x02, vec![NO_RESULT]),
        Instr::If => (0x04, vec![NO_RESULT]),
        Instr::Else => (0x05, vec![]),
        Instr::End => (END, vec![]),
        Instr::Br(depth) => (0x0C, unsigned(*depth as u64)),
        Instr::BrTable(depths) => {
            let depths = vector(depths, |depth| unsigned(*depth as u64));
            (0x0E, [depths, unsigned(0)].concat())
        }
        Instr::Return => (0x0F, vec![]),
        Instr::Call(number) => (0x10, function(number)),
        Instr::CallImport(number) => (0x10, unsigned(*number as u64)),
        Instr::ReturnCall(number) => (0x12, function(number)),
        Instr::LocalGet(local) => (0x20, unsigned(*local as u64)),
        Instr::LocalSet(local) => (0x21, unsigned(*local as u64)),
        Instr::GlobalGet(global) => (0x23, unsigned(*global as u64)),
        Instr::GlobalSet(global) => (0x24, unsigned(*global as u64)),
        Instr::I32Load(offset) => (0x28, place(2, offset)),
        Instr::I64Load(offset) => (0x29, place(3, offset)),
        Instr::I32Load8U(offset) => (0x2D, place(0, offset)),
        Instr::I32Store(offset) => (0x36, place(2, offset)),
        Instr::I64Store(offset) => (0x37, place(3, offset)),
        Instr::I32Store8(offset) => (0x3A, place(0, offset)),
        Instr::MemorySize => (0x3F, vec![0]),
        Instr::MemoryGrow => (0x40, vec![0]),
        Instr::I64AtomicRmwAdd => (ATOMIC, [vec![0x1F], place(3, &0)].concat()),
        Instr::I64AtomicRmwSub => (ATOMIC, [vec![0x26], place(3, &0)].concat()),
        Instr::I32Const(number) => (0x41, signed((*number).into())),
        Instr::I64Const(number) => (0x42, signed(*number)),
        Instr::I32Eqz => (0x45, vec![]),
        Instr::I32Eq => (0x46, vec![]),
        Instr::I32LtS => (0x48, vec![]),
        Instr::I32LeS => (0x4C, vec![]),
        Instr::I64Eqz => (0x50, vec![]),
        Instr::I64Eq => (0x51, vec![]),
        Instr::I64LtS => (0x53, vec![]),
        Instr::I64GtU => (0x56, vec![]),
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
        Instr::I64Add => (0x7C, vec![]),
        Instr::I64Sub => (0x7D, vec![]),
        Instr::I64Shl => (0x86, vec![]),
        Instr::I64ShrU => (0x88, vec![]),
        Instr::I32WrapI64 => (0xA7, vec![]),
        Instr::I64ExtendI32U => (0xAD, vec![]),
        Instr::F64ConvertI64U => (0xBA, vec![]),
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
