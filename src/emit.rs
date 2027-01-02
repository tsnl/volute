use std::ops::Range;

use crate::helpers::{HELPERS, helpers};
use crate::ir::{self, DataId, FunctionId, Local, Program, Statement, Type, Value};
use crate::layout::{Form, Layouts, layouts, ranges};
use crate::primitives::Code;
use crate::wasm::{Function, Global, Import, Instr, Module, ValType};

//
// Public API
//

pub fn emit(program: &Program) -> Module {
    let layouts = layouts(&program.types);
    let functions = program.functions.iter();
    let hosts = functions.clone().filter(|it| is_hosts(it)).count();
    let results = program
        .constants
        .iter()
        .map(|id| program.functions[id.0].result);
    let constants: Vec<Vec<ValType>> = results.map(|ty| layouts.leaves(ty)).collect();
    let emitter = Emitter {
        program,
        constants: ranges(constants.iter().map(Vec::len)),
        bare: bare_cases(program, &layouts),
        layouts,
        hosts,
        functions: numbers(program, hosts),
    };
    let defined = functions.clone().filter_map(|it| emitter.defined(it));
    let own = helpers().into_iter().chain(defined);
    let own: Vec<Function> = own.chain([emitter.start()]).collect();
    Module {
        structs: emitter.layouts.structs(),
        imports: functions.filter_map(|it| emitter.import(it)).collect(),
        texts: program.texts.clone(),
        globals: emitter.globals(constants.concat()),
        main: hosts + own.len() - 1,
        functions: own,
    }
}

/// What every function is written from.
struct Emitter<'p> {
    program: &'p Program,
    layouts: Layouts<'p>,
    /// Which globals after the texts are the leaves of each constant.
    constants: Vec<Range<usize>>,
    /// The enums' cases without fields. All values of one are alike, so there is one, in a global after the constants.
    bare: Vec<(DataId, usize)>,
    /// How many functions are the host's.
    hosts: usize,
    /// The number of each function.
    functions: Vec<usize>,
}

//
// Globals: the texts, then the constants, and then the bare cases
//

fn bare_cases(program: &Program, layouts: &Layouts) -> Vec<(DataId, usize)> {
    let types = (0..).map(DataId).zip(&program.types);
    let references = types.filter(|(id, _)| matches!(layouts.form(*id), Form::Reference(_)));
    let cases = references.flat_map(|(id, cases)| {
        let cases = cases.iter().enumerate();
        let bare = cases.filter(|(_, fields)| fields.is_empty());
        bare.map(move |(case, _)| (id, case))
    });
    cases.collect()
}

impl Emitter<'_> {
    /// A constant is null or 0 until `start` has computed it.
    fn globals(&self, constants: Vec<ValType>) -> Vec<Global> {
        let constants = constants.into_iter().map(|ty| {
            let nothing_yet = match ty {
                ValType::I32 => Instr::I32Const(0),
                ValType::Extern => Instr::NullExtern,
                ValType::Ref(number) => Instr::NullRef(number),
            };
            let value = vec![nothing_yet];
            Global { ty, value }
        });
        let bare = self.bare.iter().map(|(id, case)| Global {
            ty: self.layouts.leaves(Type::Data(*id))[0],
            value: self.made(*id, *case, vec![]),
        });
        constants.chain(bare).collect()
    }

    fn constant(&self, number: usize) -> impl DoubleEndedIterator<Item = usize> {
        let texts = self.program.texts.len();
        self.constants[number].clone().map(move |it| texts + it)
    }

    fn bare(&self, id: DataId, case: usize) -> Option<usize> {
        let constants = self.constants.last().map_or(0, |last| last.end);
        let place = self.bare.iter().position(|it| *it == (id, case));
        place.map(|place| self.program.texts.len() + constants + place)
    }

    /// A value of a case, made of the leaves of its fields.
    fn made(&self, id: DataId, case: usize, fields: Vec<Instr>) -> Vec<Instr> {
        let tag = Instr::I32Const(case as i32);
        match self.layouts.form(id) {
            Form::Fields => fields,
            Form::Tag => vec![tag],
            Form::Reference(number) => {
                let make = Instr::StructNew(number + 1 + case);
                [vec![tag], fields, vec![make]].concat()
            }
        }
    }

    /// Computes each constant, and then calls `main`.
    fn start(&self) -> Function {
        let constants = self.program.constants.iter().enumerate();
        let compute = constants.flat_map(|(number, id)| {
            let store = self.constant(number).rev().map(Instr::GlobalSet);
            [self.call(*id)].into_iter().chain(store)
        });
        let main = self.program.main;
        Function {
            parameters: vec![],
            results: self.layouts.leaves(self.program.functions[main.0].result),
            locals: vec![],
            body: compute.chain([self.call(main)]).collect(),
        }
    }
}

//
// Functions: the host's come first, then the helpers, and then the program's
//

fn is_hosts(function: &ir::Function) -> bool {
    matches!(function.body, ir::Body::Host { .. })
}

fn numbers(program: &Program, hosts: usize) -> Vec<usize> {
    let functions = program.functions.iter();
    let numbers = functions.scan([hosts + HELPERS, 0], |next, function| {
        let next = &mut next[usize::from(is_hosts(function))];
        *next += 1;
        Some(*next - 1)
    });
    numbers.collect()
}

impl Emitter<'_> {
    fn call(&self, function: FunctionId) -> Instr {
        Instr::Call(self.functions[function.0])
    }

    fn import(&self, function: &ir::Function) -> Option<Import> {
        let ir::Body::Host { module, name } = &function.body else {
            return None;
        };
        Some(Import {
            module: module.clone(),
            name: name.clone(),
            parameters: self.layouts.leaves_of_each(&function.locals),
            results: self.layouts.leaves(function.result),
        })
    }

    /// Parameters are the first locals here too. Every path through the body returns, which WebAssembly's validator
    /// does not see where the paths are the arms of an `if`: the last instruction tells it.
    fn defined(&self, function: &ir::Function) -> Option<Function> {
        let ir::Body::Block(block) = &function.body else {
            return None;
        };
        let locals = function.locals.iter();
        let counts = locals.map(|ty| self.layouts.leaves(*ty).len());
        let body = Body {
            emitter: self,
            types: &function.locals,
            leaves: ranges(counts),
        };
        let (parameters, locals) = function.locals.split_at(function.parameters);
        Some(Function {
            parameters: self.layouts.leaves_of_each(parameters),
            results: self.layouts.leaves(function.result),
            locals: self.layouts.leaves_of_each(locals),
            body: [body.block(block), vec![Instr::Unreachable]].concat(),
        })
    }
}

/// A value on the stack is its leaves, the first deepest. So one is stored last leaf first.
struct Body<'p> {
    emitter: &'p Emitter<'p>,
    types: &'p [Type],
    /// Which of WebAssembly's locals are the leaves of each local.
    leaves: Vec<Range<usize>>,
}

impl Body<'_> {
    fn block(&self, statements: &[Statement]) -> Vec<Instr> {
        let statements = statements.iter();
        statements.flat_map(|it| self.statement(it)).collect()
    }

    fn statement(&self, statement: &Statement) -> Vec<Instr> {
        match statement {
            Statement::Let(local, value) => {
                let store = self.leaves[local.0].clone().rev().map(Instr::LocalSet);
                let value = self.compute(value, local).into_iter();
                value.chain(store).collect()
            }
            Statement::Switch(local, taken, blocks) => {
                let blocks = blocks.iter().map(|block| self.block(block)).collect();
                switch(&self.get(local), taken, blocks)
            }
            Statement::Return(local) => [self.get(local), vec![Instr::Return]].concat(),
            Statement::Tail(function, arguments) => {
                let call = Instr::ReturnCall(self.emitter.functions[function.0]);
                [self.get_all(arguments), vec![call]].concat()
            }
        }
    }

    /// The value that a local is to hold.
    fn compute(&self, value: &Value, local: &Local) -> Vec<Instr> {
        match value {
            Value::Number(bits) => vec![Instr::I32Const(*bits as i32)],
            Value::Text(number) => vec![Instr::GlobalGet(*number)],
            Value::Unit => vec![],
            Value::Copy(from) => self.get(from),
            Value::Operate(primitive, operands) => {
                let operation = match primitive.code {
                    Code::Inline(instructions) => instructions.to_vec(),
                    Code::Call(helper) => vec![Instr::Call(self.emitter.hosts + helper as usize)],
                };
                [self.get_all(operands), operation].concat()
            }
            Value::Call(function, arguments) => {
                [self.get_all(arguments), vec![self.emitter.call(*function)]].concat()
            }
            Value::Constant(constant) => {
                let globals = self.emitter.constant(constant.0);
                globals.map(Instr::GlobalGet).collect()
            }
            Value::Make(case, fields) => {
                let id = self.data(local);
                match self.emitter.bare(id, *case) {
                    Some(global) => vec![Instr::GlobalGet(global)],
                    None => self.emitter.made(id, *case, self.get_all(fields)),
                }
            }
            Value::Field(subject, case, number) => self.field(subject, *case, *number),
            Value::Tag(subject) => match self.emitter.layouts.form(self.data(subject)) {
                Form::Reference(number) => {
                    [self.get(subject), vec![Instr::StructGet(number, 0)]].concat()
                }
                _ => self.get(subject),
            },
        }
    }

    fn field(&self, subject: &Local, case: usize, number: usize) -> Vec<Instr> {
        let (id, subject) = (self.data(subject), self.get(subject));
        let leaves = self.emitter.layouts.field(id, case, number);
        match self.emitter.layouts.form(id) {
            Form::Reference(number) => {
                let of_case = number + 1 + case;
                let subject = [subject, vec![Instr::RefCast(of_case)]].concat();
                let after_tag = leaves.map(|leaf| Instr::StructGet(of_case, 1 + leaf));
                let gets = after_tag.map(|get| [&subject[..], &[get]].concat());
                gets.flatten().collect()
            }
            _ => subject[leaves].to_vec(),
        }
    }

    fn data(&self, local: &Local) -> DataId {
        match self.types[local.0] {
            Type::Data(id) => id,
            _ => unreachable!("only a struct and an enum have cases"),
        }
    }

    fn get_all(&self, locals: &[Local]) -> Vec<Instr> {
        locals.iter().flat_map(|local| self.get(local)).collect()
    }

    fn get(&self, local: &Local) -> Vec<Instr> {
        let leaves = self.leaves[local.0].clone();
        leaves.map(Instr::LocalGet).collect()
    }
}

/// Runs the block that `taken` has for the number that `get` leaves on the stack.
fn switch(get: &[Instr], taken: &[usize], blocks: Vec<Vec<Instr>>) -> Vec<Instr> {
    match taken[..] {
        [zero, one] => [
            get,
            &[Instr::If],
            &blocks[one],
            &[Instr::Else],
            &blocks[zero],
            &[Instr::End],
        ]
        .concat(),
        _ => table(get, taken, blocks),
    }
}

/// A branch to a `Block` goes on after its `End`. There is a `Block` for each block to run, which stands after the
/// `End`, the first one's innermost, and one around them all, which each then leaves.
fn table(get: &[Instr], taken: &[usize], blocks: Vec<Vec<Instr>>) -> Vec<Instr> {
    let count = blocks.len();
    let run = |(number, block): (usize, Vec<Instr>)| {
        let leave = Instr::Br(count - 1 - number);
        [vec![Instr::End], block, vec![leave]].concat()
    };
    [
        vec![Instr::Block; count + 1],
        get.to_vec(),
        vec![Instr::BrTable(taken.to_vec())],
        blocks.into_iter().enumerate().flat_map(run).collect(),
        vec![Instr::End],
    ]
    .concat()
}
