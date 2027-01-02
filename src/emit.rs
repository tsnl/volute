use std::iter::{once, repeat};
use std::ops::Range;

use crate::ir::{self, DataId, FunctionId, Local, Program, Statement, Type, Value};
use crate::layout::{Form, Layouts, layouts, ranges};
use crate::wasm::{Function, Global, Import, Instr, Module, ValType};

//
// Public API
//

/// The host's functions are numbered first, then the program's, and then the one that starts it.
pub fn emit(program: &Program) -> Module {
    let layouts = layouts(&program.types);
    let of_constant = |id: &FunctionId| layouts.leaves(program.functions[id.0].result).len();
    let constants = program.constants.iter().map(of_constant);
    let bare = bare_cases(program, &layouts);
    let given = program.functions.iter().map(|it| references(it, &layouts));
    let held = given.map(|it| it.len()).max().unwrap_or(0);
    let counts = once(program.texts.len()).chain(constants);
    let emitter = Emitter {
        program,
        globals: ranges(counts.chain([bare.len(), held])),
        layouts,
        bare,
    };
    let defined = program.functions.iter().map(|it| emitter.defined(it));
    Module {
        structs: emitter.layouts.structs(),
        imports: program.hosts.iter().map(|it| emitter.import(it)).collect(),
        texts: program.texts.clone(),
        globals: emitter.globals(),
        functions: defined.chain([emitter.start()]).collect(),
        main: program.hosts.len() + program.functions.len(),
    }
}

/// What every function is written from.
struct Emitter<'p> {
    program: &'p Program,
    layouts: Layouts<'p>,
    /// The enums' cases without fields. All values of one are alike, so there is one, in a global.
    bare: Vec<(DataId, usize)>,
    /// Which are the texts, which are the leaves of each constant, which are the bare cases, and which hold references.
    globals: Vec<Range<usize>>,
}

//
// Globals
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
    /// All but the texts. Those that are set later are null or 0 until then.
    fn globals(&self) -> Vec<Global> {
        let constants = self.program.constants.iter();
        let constants = constants.map(|id| self.program.functions[id.0].result);
        let constants = constants.flat_map(|ty| self.layouts.leaves(ty));
        let constants = constants.map(nothing_yet);
        let bare = self.bare.iter().map(|(id, case)| Global {
            ty: self.layouts.leaves(Type::Data(*id))[0],
            value: self.made(*id, *case, vec![]),
        });
        let held = self.held().map(|_| nothing_yet(ValType::Extern));
        constants.chain(bare).chain(held).collect()
    }

    fn held(&self) -> Range<usize> {
        self.globals.last().unwrap().clone()
    }

    fn bare(&self, id: DataId, case: usize) -> Option<usize> {
        let first = self.globals[1 + self.program.constants.len()].start;
        let place = self.bare.iter().position(|it| *it == (id, case));
        place.map(|place| first + place)
    }

    /// Computes each constant, and then calls `main`.
    fn start(&self) -> Function {
        let constants = self.program.constants.iter().zip(&self.globals[1..]);
        let compute = constants.flat_map(|(id, globals)| {
            let store = globals.clone().rev().map(Instr::GlobalSet);
            once(self.call(*id)).chain(store)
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

fn nothing_yet(ty: ValType) -> Global {
    let nothing = match ty {
        ValType::I32 => Instr::I32Const(0),
        ValType::Extern => Instr::NullExtern,
        ValType::Ref(number) => Instr::NullRef(number),
    };
    let value = vec![nothing];
    Global { ty, value }
}

//
// Functions
//

/// The references that a function which asks the host for something is given, by their places among the leaves.
fn references(function: &ir::Function, layouts: &Layouts) -> Vec<usize> {
    let leaves = layouts.leaves_of_each(&function.locals[..function.parameters]);
    let leaves = leaves.into_iter().enumerate().filter(|_| function.asks);
    let references = leaves.filter(|(_, ty)| matches!(ty, ValType::Ref(_)));
    references.map(|(leaf, _)| leaf).collect()
}

impl Emitter<'_> {
    fn number(&self, function: FunctionId) -> usize {
        self.program.hosts.len() + function.0
    }

    fn call(&self, function: FunctionId) -> Instr {
        Instr::Call(self.number(function))
    }

    fn import(&self, host: &ir::Host) -> Import {
        Import {
            module: host.module.clone(),
            name: host.name.clone(),
            parameters: self.layouts.leaves_of_each(&host.parameters),
            results: self.layouts.leaves(host.result),
        }
    }

    /// Parameters are the first locals here too. Every path through the body returns, which WebAssembly's validator
    /// does not see where the paths are the arms of an `if`: the last instruction tells it.
    fn defined(&self, function: &ir::Function) -> Function {
        let locals = function.locals.iter();
        let body = Body {
            emitter: self,
            types: &function.locals,
            leaves: ranges(locals.map(|ty| self.layouts.leaves(*ty).len())),
            given: references(function, &self.layouts),
        };
        let (parameters, locals) = function.locals.split_at(function.parameters);
        let (begin, block) = (body.hold(&body.given), body.block(&function.body));
        Function {
            parameters: self.layouts.leaves_of_each(parameters),
            results: self.layouts.leaves(function.result),
            locals: self.layouts.leaves_of_each(locals),
            body: [begin, block, vec![Instr::Unreachable]].concat(),
        }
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
}

/// A value on the stack is its leaves, the first deepest. So one is stored last leaf first.
struct Body<'p> {
    emitter: &'p Emitter<'p>,
    types: &'p [Type],
    /// Which of WebAssembly's locals are the leaves of each local.
    leaves: Vec<Range<usize>>,
    /// Which of them are held while the function runs.
    given: Vec<usize>,
}

impl Body<'_> {
    /// The host looks last for what the stack holds, when it has stopped the program to collect, and would go through all of
    /// that then. So a function that asks it for something, and may wait, has what it was given in globals too, where the
    /// host finds it while the program runs.
    fn hold(&self, given: &[usize]) -> Vec<Instr> {
        let given = given
            .iter()
            .map(|leaf| vec![Instr::LocalGet(*leaf), Instr::AsExtern]);
        let values = given.chain(repeat(vec![Instr::NullExtern]));
        let held = self.emitter.held().filter(|_| !self.given.is_empty());
        let held = held.zip(values);
        held.flat_map(|(global, value)| [value, vec![Instr::GlobalSet(global)]].concat())
            .collect()
    }

    fn block(&self, statements: &[Statement]) -> Vec<Instr> {
        let statements = statements.iter();
        statements.flat_map(|it| self.statement(it)).collect()
    }

    fn statement(&self, statement: &Statement) -> Vec<Instr> {
        match statement {
            Statement::Let(local, value) => {
                let store = self.leaves[local.0].clone().rev().map(Instr::LocalSet);
                [self.compute(value, local), store.collect()].concat()
            }
            Statement::Switch(local, taken, blocks) => {
                let blocks = blocks.iter().map(|block| self.block(block)).collect();
                switch(&self.get(local), taken, blocks)
            }
            Statement::Return(local) => {
                [self.get(local), self.hold(&[]), vec![Instr::Return]].concat()
            }
            Statement::Tail(function, arguments) => {
                let call = Instr::ReturnCall(self.emitter.number(*function));
                [self.get_all(arguments), self.hold(&[]), vec![call]].concat()
            }
        }
    }

    /// The value that a local is to hold.
    fn compute(&self, value: &Value, local: &Local) -> Vec<Instr> {
        let Emitter {
            program, layouts, ..
        } = self.emitter;
        match value {
            Value::Number(bits) => vec![Instr::I32Const(*bits as i32)],
            Value::Text(number) => vec![Instr::GlobalGet(*number)],
            Value::Unit => vec![],
            Value::Copy(from) => self.get(from),
            Value::Operate(primitive, operands) => {
                let code = primitive.code.iter().flat_map(|it| match it {
                    Instr::LocalGet(number) => self.get(&operands[*number]),
                    it => vec![it.clone()],
                });
                code.collect()
            }
            Value::Call(function, arguments) => {
                let hold = match program.functions[function.0].asks {
                    true => self.hold(&self.given),
                    false => vec![],
                };
                let call = vec![self.emitter.call(*function)];
                [self.get_all(arguments), call, hold].concat()
            }
            Value::Ask(host, arguments) => {
                [self.get_all(arguments), vec![Instr::Call(*host)]].concat()
            }
            Value::Constant(number) => {
                let globals = self.emitter.globals[1 + number].clone();
                globals.map(Instr::GlobalGet).collect()
            }
            Value::Make(case, fields) => {
                let id = self.data(local);
                match self.emitter.bare(id, *case) {
                    Some(global) => vec![Instr::GlobalGet(global)],
                    None => self.emitter.made(id, *case, self.get_all(fields)),
                }
            }
            Value::Field(subject, case, number) => {
                let (id, subject) = (self.data(subject), self.get(subject));
                let leaves = layouts.field(id, *case, *number);
                let Form::Reference(number) = layouts.form(id) else {
                    return subject[leaves].to_vec();
                };
                let of_case = number + 1 + case;
                let gets = leaves.map(|leaf| {
                    let after_tag = Instr::StructGet(of_case, 1 + leaf);
                    [&subject[..], &[Instr::RefCast(of_case), after_tag]].concat()
                });
                gets.flatten().collect()
            }
            Value::Tag(subject) => match layouts.form(self.data(subject)) {
                Form::Reference(number) => {
                    [self.get(subject), vec![Instr::StructGet(number, 0)]].concat()
                }
                _ => self.get(subject),
            },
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
