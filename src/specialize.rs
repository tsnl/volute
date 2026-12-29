use crate::core;
use crate::ir::{Block, Function, FunctionId, Local, Program, Statement, Type, Value};

//
// Public API
//

pub fn specialize(program: &core::Program) -> Program {
    Program {
        functions: program.definitions.iter().map(function).collect(),
        main: FunctionId(program.main.0),
    }
}

//
// Functions
//

fn function(definition: &core::Definition) -> Function {
    let mut body = Body::default();
    let result = body.term(&definition.value);
    body.block.push(Statement::Return(result));
    Function {
        locals: body.locals,
        result: run_time_type(&definition.ty),
        body: body.block,
    }
}

fn run_time_type(ty: &core::Term) -> Type {
    match ty {
        core::Term::Builtin(core::Builtin::I32) => Type::I32,
        core::Term::Number(..) => unreachable!("a number is not a type"),
    }
}

#[derive(Default)]
struct Body {
    locals: Vec<Type>,
    block: Block,
}

impl Body {
    fn term(&mut self, term: &core::Term) -> Local {
        match term {
            core::Term::Number(number, core::Builtin::I32) => {
                self.name(Type::I32, Value::Number(*number as u64))
            }
            core::Term::Builtin(_) => unreachable!("a type is not there at run time"),
        }
    }

    fn name(&mut self, ty: Type, value: Value) -> Local {
        let local = Local(self.locals.len());
        self.locals.push(ty);
        self.block.push(Statement::Let(local, value));
        local
    }
}
