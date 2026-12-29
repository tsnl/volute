//! The recursor of a type is the one function on it that the kernel knows how to compute, and all others are made of
//! it. It takes an arm for each case, and an arm takes the case's fields and what the recursor gives for each part: a
//! field that is itself a value of the type. Types that hold each other share their arms.

use std::rc::Rc;

//
// Public API
//

/// A type and its cases, as closed terms. The type is a function of its parameters, and so is each case, which takes
/// its fields after them.
pub struct Data {
    pub name: String,
    pub ty: Term,
    pub cases: Vec<Case>,
}

pub struct Case {
    pub name: String,
    pub ty: Term,
}

pub struct Recursors {
    /// Whether any case has a part.
    pub is_recursive: bool,
    pub parameters: usize,
    /// One for each type of the group, and then for each container at what it holds of them.
    pub recursors: Vec<Recursor>,
    /// One for each type of the group.
    pub matches: Vec<Match>,
}

pub struct Recursor {
    pub name: String,
    pub ty: Term,
    pub rules: Vec<Rule>,
}

/// What a recursor gives for a value of a case: a function of all that the recursor takes, and then of the fields.
pub struct Rule {
    pub case: String,
    pub fields: usize,
    pub value: Term,
}

/// A function that takes an arm for each case of one type alone, and an arm takes the fields and no parts.
pub struct Match {
    pub ty: Term,
    pub value: Term,
}

/// The types of a group name each other and have the same parameters. A container is another group, of which a field may
/// apply a type to one of them, as in `children: Span(Tree)`.
pub fn recursors(group: &[Data], containers: &[Vec<Data>]) -> Recursors {
    let fresh = &mut Fresh(0);
    let (parameters, _) = fresh.open(&group[0].ty);
    let members = members(group, containers, &parameters, fresh);
    let mut arms: Vec<Vec<Arm>> = Vec::new();
    for member in &members {
        let of_a_case = |case| arm(member, case, &members, fresh);
        arms.push(member.cases.iter().map(of_a_case).collect());
    }
    let motives = members.iter().map(|member| &member.motive);
    let variables = arms.iter().flatten().map(|arm| &arm.variable);
    let taken = parameters.iter().chain(motives).chain(variables);
    let taken: Vec<Term> = taken.cloned().collect();
    let made = members.iter().zip(&arms);
    Recursors {
        is_recursive: arms.iter().flatten().any(|arm| !arm.parts.is_empty()),
        parameters: parameters.len(),
        recursors: made
            .map(|(member, arms)| recursor(member, arms, &taken, fresh))
            .collect(),
        matches: members[..group.len()]
            .iter()
            .map(|member| match_on(member, &parameters, &members, &arms, fresh))
            .collect(),
    }
}

/// `taken` is what every recursor of a group takes before its subject: the parameters, the motives and the arms.
fn recursor(member: &Member, arms: &[Arm], taken: &[Term], fresh: &mut Fresh) -> Recursor {
    let subject = fresh.variable(member.ty.clone());
    let result = call(&member.motive, slice(&subject));
    Recursor {
        name: member.recursor.clone(),
        ty: pi(&[taken, &[subject]].concat(), result),
        rules: arms.iter().map(|arm| rule(arm, taken)).collect(),
    }
}

fn rule(arm: &Arm, taken: &[Term]) -> Rule {
    let fields = &arm.case.fields;
    let results = arm.parts.iter().map(|part| {
        let given = [taken, slice(&part.value)].concat();
        lambda(
            &part.taken,
            call(&at_a_level(&part.member.recursor), &given),
        )
    });
    let given: Vec<Term> = fields.iter().cloned().chain(results).collect();
    Rule {
        case: arm.case.name.clone(),
        fields: fields.len(),
        value: lambda(&[taken, fields].concat(), call(&arm.variable, &given)),
    }
}

/// The recursor, where every other member gives the one value of the unit type, `PUnit`.
fn match_on(
    member: &Member,
    parameters: &[Term],
    members: &[Member],
    arms: &[Vec<Arm>],
    fresh: &mut Fresh,
) -> Match {
    let result = fresh.variable(Term::Sort(Level::Parameter));
    let result_of = |other: &Member| match other.ty == member.ty {
        true => result.clone(),
        false => at_a_level("PUnit"),
    };
    let cases = member.cases.iter();
    let own_arms: Vec<Term> = cases
        .map(|case| fresh.variable(pi(&case.fields, result.clone())))
        .collect();
    let subject = fresh.variable(member.ty.clone());

    let motive = |other: &Member| lambda(&[fresh.variable(other.ty.clone())], result_of(other));
    let mut given: Vec<Term> = members.iter().map(motive).collect();
    for (other, arms) in members.iter().zip(arms) {
        for (number, arm) in arms.iter().enumerate() {
            let parts = arm.parts.iter();
            let parts = parts.map(|it| fresh.variable(pi(&it.taken, result_of(it.member))));
            let taken: Vec<Term> = arm.case.fields.iter().cloned().chain(parts).collect();
            let value = match other.ty == member.ty {
                true => call(&own_arms[number], &arm.case.fields),
                false => at_a_level("PUnit.unit"),
            };
            given.push(lambda(&taken, value));
        }
    }

    let taken = [parameters, slice(&result), &own_arms, slice(&subject)].concat();
    let given = [parameters, &given, slice(&subject)].concat();
    let value = call(&at_a_level(&member.recursor), &given);
    Match {
        ty: pi(&taken, result),
        value: lambda(&taken, value),
    }
}

//
// What a recursor goes through, opened: parameters, fields, motives and arms are variables in scope
//

struct Member {
    ty: Term,
    recursor: String,
    /// A function from a value of the member to the type of what its recursor gives.
    motive: Term,
    cases: Vec<OpenCase>,
}

struct OpenCase {
    name: String,
    fields: Vec<Term>,
    /// The case applied to its fields.
    value: Term,
}

/// What a recursor takes for a case.
struct Arm<'m> {
    case: &'m OpenCase,
    parts: Vec<Part<'m>>,
    variable: Term,
}

/// A field that is a value of a member, or a function that gives one whatever it takes.
struct Part<'m> {
    member: &'m Member,
    taken: Vec<Term>,
    value: Term,
}

fn arm<'m>(
    member: &Member,
    case: &'m OpenCase,
    members: &'m [Member],
    fresh: &mut Fresh,
) -> Arm<'m> {
    let fields = case.fields.iter();
    let parts: Vec<Part> = fields
        .filter_map(|field| part(field, members, fresh))
        .collect();
    let result = |part: &Part| {
        let ty = call(&part.member.motive, slice(&part.value));
        fresh.variable(pi(&part.taken, ty))
    };
    let results: Vec<Term> = parts.iter().map(result).collect();
    let ty = call(&member.motive, slice(&case.value));
    let ty = pi(&[case.fields.as_slice(), &results].concat(), ty);
    Arm {
        case,
        parts,
        variable: fresh.variable(ty),
    }
}

fn part<'m>(field: &Term, members: &'m [Member], fresh: &mut Fresh) -> Option<Part<'m>> {
    let (taken, ty) = fresh.open(type_of(field));
    Some(Part {
        member: members.iter().find(|member| member.ty == ty)?,
        value: call(field, &taken),
        taken,
    })
}

/// The types of the group, and then those of each container that a field applies to one, also a field of such a container.
/// The kernel adds all the types of a container at once, in the order that they are declared in.
fn members(
    group: &[Data],
    containers: &[Vec<Data>],
    parameters: &[Term],
    fresh: &mut Fresh,
) -> Vec<Member> {
    let own = group.iter();
    let mut members: Vec<Member> = own
        .map(|data| member(data, parameters, format!("{}.rec", data.name), fresh))
        .collect();
    let mut next = 0;
    while next < members.len() {
        let cases = members[next].cases.iter();
        let fields: Vec<Term> = cases.flat_map(|case| case.fields.clone()).collect();
        for field in fields {
            let (_, ty) = fresh.open(type_of(&field));
            let (function, arguments) = uncall(&ty);
            let is_new = members.iter().all(|member| member.ty != ty);
            let holds_the_group = arguments.iter().any(|argument| mentions(argument, group));
            let is_named = |it: &&Vec<Data>| it.iter().any(|data| constant(&data.name) == function);
            let container = containers.iter().find(is_named);
            let container = container.filter(|_| is_new && holds_the_group);
            for data in container.into_iter().flatten() {
                let number = members.len() - group.len() + 1;
                let recursor = format!("{}.rec_{number}", group[0].name);
                members.push(member(data, &arguments, recursor, fresh));
            }
        }
        next += 1;
    }
    members
}

fn member(data: &Data, arguments: &[Term], recursor: String, fresh: &mut Fresh) -> Member {
    let ty = call(&constant(&data.name), arguments);
    let value = fresh.variable(ty.clone());
    let motive = fresh.variable(pi(&[value], Term::Sort(Level::Parameter)));
    let open_case = |case: &Case| {
        let (fields, _) = fresh.open(&applied(&case.ty, arguments));
        OpenCase {
            name: case.name.clone(),
            value: call(&call(&constant(&case.name), arguments), &fields),
            fields,
        }
    };
    Member {
        ty,
        recursor,
        motive,
        cases: data.cases.iter().map(open_case).collect(),
    }
}

fn mentions(term: &Term, group: &[Data]) -> bool {
    match term {
        Term::Constant(name, _) => group.iter().any(|data| data.name == *name),
        Term::Call(one, other) | Term::Pi(one, other) | Term::Lambda(one, other) => {
            mentions(one, group) || mentions(other, group)
        }
        Term::Bound(_) | Term::Variable(..) | Term::Sort(_) => false,
    }
}

//
// Kernel terms, locally nameless: a variable bound inside a term is a de Bruijn index, and one still in scope is a
// `Variable`, which `pi` and `lambda` bind (McBride and McKinna, "I am not a number, I am a free variable", 2004)
//

#[derive(Clone, PartialEq, Eq)]
pub enum Term {
    Bound(usize),
    /// Its number and its type.
    Variable(usize, Rc<Term>),
    Sort(Level),
    Constant(String, Vec<Level>),
    Call(Rc<Term>, Rc<Term>),
    Lambda(Rc<Term>, Rc<Term>),
    Pi(Rc<Term>, Rc<Term>),
}

/// The universe of a type. `One` is that of the types of values, and a declaration has one parameter at most.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Level {
    One,
    Parameter,
}

pub fn constant(name: &str) -> Term {
    Term::Constant(name.to_string(), Vec::new())
}

/// A constant that is declared at every level, at the declaration's own.
fn at_a_level(name: &str) -> Term {
    Term::Constant(name.to_string(), vec![Level::Parameter])
}

/// The type of a function whose result's type is the same for all arguments.
pub fn function(parameters: &[Term], result: Term) -> Term {
    parameters.iter().rfold(result, |result, ty| {
        Term::Pi(Rc::new(ty.clone()), Rc::new(result))
    })
}

/// A term where it stands under this many more binders.
pub fn under(term: &Term, binders: usize) -> Term {
    replace(term, 0, &|term, depth| match term {
        Term::Bound(index) if *index >= depth => Some(Term::Bound(index + binders)),
        _ => None,
    })
}

pub fn call(function: &Term, arguments: &[Term]) -> Term {
    arguments
        .iter()
        .fold(function.clone(), |function, argument| {
            Term::Call(Rc::new(function), Rc::new(argument.clone()))
        })
}

fn uncall(term: &Term) -> (Term, Vec<Term>) {
    match term {
        Term::Call(function, argument) => {
            let (function, mut arguments) = uncall(function);
            arguments.push((**argument).clone());
            (function, arguments)
        }
        _ => (term.clone(), Vec::new()),
    }
}

fn pi(variables: &[Term], body: Term) -> Term {
    bind(Term::Pi, variables, body)
}

fn lambda(variables: &[Term], body: Term) -> Term {
    bind(Term::Lambda, variables, body)
}

fn bind(binder: fn(Rc<Term>, Rc<Term>) -> Term, variables: &[Term], body: Term) -> Term {
    let bound = |term: &Term, count: usize| {
        replace(term, 0, &|term, depth| {
            let index = variables[..count].iter().position(|it| it == term)?;
            Some(Term::Bound(depth + count - 1 - index))
        })
    };
    let binders = variables.iter().enumerate();
    binders.rfold(bound(&body, variables.len()), |body, (index, variable)| {
        let ty = bound(type_of(variable), index);
        binder(Rc::new(ty), Rc::new(body))
    })
}

fn type_of(variable: &Term) -> &Term {
    match variable {
        Term::Variable(_, ty) => ty,
        _ => unreachable!("only a variable says its type"),
    }
}

/// What a function type gives for these arguments.
fn applied(ty: &Term, arguments: &[Term]) -> Term {
    arguments.iter().fold(ty.clone(), |ty, argument| match ty {
        Term::Pi(_, body) => replace(&body, 0, &|term, depth| {
            (*term == Term::Bound(depth)).then(|| argument.clone())
        }),
        _ => unreachable!("an argument is given to a function"),
    })
}

/// Puts another term where `other` gives one for a term and the number of binders around it.
fn replace(term: &Term, depth: usize, other: &impl Fn(&Term, usize) -> Option<Term>) -> Term {
    let same = |term: &Term| Rc::new(replace(term, depth, other));
    let under = |term: &Term| Rc::new(replace(term, depth + 1, other));
    other(term, depth).unwrap_or_else(|| match term {
        Term::Call(function, argument) => Term::Call(same(function), same(argument)),
        Term::Lambda(ty, body) => Term::Lambda(same(ty), under(body)),
        Term::Pi(ty, body) => Term::Pi(same(ty), under(body)),
        _ => term.clone(),
    })
}

/// How many variables there are so far.
struct Fresh(usize);

impl Fresh {
    fn variable(&mut self, ty: Term) -> Term {
        self.0 += 1;
        Term::Variable(self.0, Rc::new(ty))
    }

    /// A variable for each thing that a function type takes, and the type of what it gives.
    fn open(&mut self, ty: &Term) -> (Vec<Term>, Term) {
        let (mut taken, mut rest) = (Vec::new(), ty.clone());
        while let Term::Pi(ty, _) = &rest {
            let variable = self.variable((**ty).clone());
            rest = applied(&rest, slice(&variable));
            taken.push(variable);
        }
        (taken, rest)
    }
}

fn slice(term: &Term) -> &[Term] {
    std::slice::from_ref(term)
}
