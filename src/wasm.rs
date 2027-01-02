use std::iter::once;

//
// A WebAssembly module
//

pub struct Module {
    /// They may hold each other.
    pub structs: Vec<Struct>,
    pub imports: Vec<Import>,
    /// The first globals. Each is the string that the host makes of these characters.
    pub texts: Vec<String>,
    /// The globals after those.
    pub globals: Vec<Global>,
    pub functions: Vec<Function>,
    /// The number of the function that the host calls.
    pub main: usize,
}

/// What a value is that the host keeps for as long as something holds it. Nothing changes its fields.
pub struct Struct {
    pub kind: Kind,
    pub fields: Vec<ValType>,
}

pub enum Kind {
    /// Others are cases of it, which begin with the same fields.
    Open,
    /// A case of the struct of this number.
    CaseOf(usize),
}

/// A function of the host's. It is numbered before the module's own.
pub struct Import {
    pub module: String,
    pub name: String,
    pub parameters: Vec<ValType>,
    pub results: Vec<ValType>,
}

pub struct Global {
    pub ty: ValType,
    /// What it is until something sets it.
    pub value: Vec<Instr>,
}

pub struct Function {
    pub parameters: Vec<ValType>,
    pub results: Vec<ValType>,
    pub locals: Vec<ValType>,
    pub body: Vec<Instr>,
}

#[derive(Clone, Copy)]
pub enum ValType {
    I32,
    /// Something of the host's, or null.
    Extern,
    /// A struct of this number, or null.
    Ref(usize),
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
    NullExtern,
    NullRef(usize),
    /// Takes the fields of a struct of this number.
    StructNew(usize),
    /// Takes a struct of the first number, and gives the field of the second.
    StructGet(usize, usize),
    /// Takes a struct that has cases, which must be of the case of this number.
    RefCast(usize),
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

/// The first types are the structs, in one group. Each import and each function has a type of its own after them.
pub fn encode(module: &Module) -> Vec<u8> {
    let (structs, imports) = (module.structs.len(), module.imports.len());
    let of_imports = module
        .imports
        .iter()
        .map(|it| [&it.parameters, &it.results]);
    let of_functions = module
        .functions
        .iter()
        .map(|it| [&it.parameters, &it.results]);
    let signatures = of_imports.chain(of_functions).map(signature);
    let imported = (structs..).zip(&module.imports).map(import);
    let texts = module.texts.iter().map(|it| text(it));
    let functions = (structs + imports..).take(module.functions.len());
    [
        b"\0asm\x01\0\0\0".to_vec(),
        section(1, once(group(&module.structs)).chain(signatures)),
        section(2, imported.chain(texts)),
        section(3, functions.map(unsigned)),
        section(6, module.globals.iter().map(global)),
        section(7, once(export("main", module.main))),
        section(10, module.functions.iter().map(code)),
    ]
    .concat()
}

/// Structs that may hold each other.
fn group(structs: &[Struct]) -> Vec<u8> {
    [vec![0x4E], vector(structs.iter().map(structure))].concat()
}

fn structure(structure: &Struct) -> Vec<u8> {
    let kind = match structure.kind {
        Kind::Open => vec![0x50, 0],
        Kind::CaseOf(number) => [vec![0x4F, 1], unsigned(number)].concat(),
    };
    let fields = structure.fields.iter();
    let fields = fields.map(|ty| [val_type(*ty), vec![CONSTANT]].concat());
    [kind, vec![0x5F], vector(fields)].concat()
}

/// A global or a field that nothing changes.
const CONSTANT: u8 = 0x00;
const VARIABLE: u8 = 0x01;

/// The parameters and the results.
fn signature(types: [&Vec<ValType>; 2]) -> Vec<u8> {
    let [parameters, results] = types.map(|types| vector(types.iter().copied().map(val_type)));
    [vec![0x60], parameters, results].concat()
}

fn val_type(ty: ValType) -> Vec<u8> {
    match ty {
        ValType::I32 => vec![0x7F],
        ValType::Extern => vec![EXTERN],
        ValType::Ref(number) => [vec![0x63], signed(number as i64)].concat(),
    }
}

const EXTERN: u8 = 0x6F;

fn import((ty, import): (usize, &Import)) -> Vec<u8> {
    let [module, name] = [&import.module, &import.name].map(|it| name(it));
    [module, name, vec![FUNCTION], unsigned(ty)].concat()
}

/// The host is told that what is imported from this module is a string, and looks for it nowhere.
const TEXTS: &str = "volute";

fn text(text: &str) -> Vec<u8> {
    [name(TEXTS), name(text), vec![GLOBAL, EXTERN, CONSTANT]].concat()
}

fn export(exported: &str, function: usize) -> Vec<u8> {
    [name(exported), vec![FUNCTION], unsigned(function)].concat()
}

const FUNCTION: u8 = 0x00;
const GLOBAL: u8 = 0x03;

fn global(global: &Global) -> Vec<u8> {
    let value = instructions(&global.value);
    [val_type(global.ty), vec![VARIABLE], value].concat()
}

fn code(function: &Function) -> Vec<u8> {
    let locals = function.locals.iter();
    let locals = vector(locals.map(|ty| [vec![1], val_type(*ty)].concat()));
    sized([locals, instructions(&function.body)].concat())
}

fn instructions(body: &[Instr]) -> Vec<u8> {
    let body = body.iter().flat_map(instruction);
    body.chain([END]).collect()
}

const END: u8 = 0x0B;

/// The type of a `Block` or an `If` that leaves nothing on the stack.
const NO_RESULT: u8 = 0x40;

/// What every instruction on a struct begins with.
const STRUCT: u8 = 0xFB;

fn instruction(instruction: &Instr) -> Vec<u8> {
    let (code, operand) = match instruction {
        Instr::Unreachable => (0x00, vec![]),
        Instr::Block => (0x02, vec![NO_RESULT]),
        Instr::If => (0x04, vec![NO_RESULT]),
        Instr::Else => (0x05, vec![]),
        Instr::End => (END, vec![]),
        Instr::Br(depth) => (0x0C, unsigned(*depth)),
        Instr::BrTable(depths) => {
            let depths = vector(depths.iter().copied().map(unsigned));
            (0x0E, [depths, unsigned(0)].concat())
        }
        Instr::Return => (0x0F, vec![]),
        Instr::Call(function) => (0x10, unsigned(*function)),
        Instr::ReturnCall(function) => (0x12, unsigned(*function)),
        Instr::LocalGet(local) => (0x20, unsigned(*local)),
        Instr::LocalSet(local) => (0x21, unsigned(*local)),
        Instr::GlobalGet(global) => (0x23, unsigned(*global)),
        Instr::GlobalSet(global) => (0x24, unsigned(*global)),
        Instr::NullExtern => (0xD0, vec![EXTERN]),
        Instr::NullRef(number) => (0xD0, signed(*number as i64)),
        Instr::StructNew(number) => (STRUCT, [vec![0x00], unsigned(*number)].concat()),
        Instr::StructGet(number, field) => {
            let place = [unsigned(*number), unsigned(*field)].concat();
            (STRUCT, [vec![0x02], place].concat())
        }
        Instr::RefCast(number) => (STRUCT, [vec![0x16], signed(*number as i64)].concat()),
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

fn section(number: u8, items: impl Iterator<Item = Vec<u8>>) -> Vec<u8> {
    [vec![number], sized(vector(items))].concat()
}

fn vector(items: impl Iterator<Item = Vec<u8>>) -> Vec<u8> {
    let items: Vec<Vec<u8>> = items.collect();
    [unsigned(items.len()), items.concat()].concat()
}

fn name(text: &str) -> Vec<u8> {
    sized(text.as_bytes().to_vec())
}

fn sized(content: Vec<u8>) -> Vec<u8> {
    [unsigned(content.len()), content].concat()
}

fn unsigned(number: usize) -> Vec<u8> {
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
