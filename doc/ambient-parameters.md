# Ambient parameters

**Proposal.** The [language reference](language.md#effects) describes the
`λ!`, `Π!` and `trust` that Volute has today. The examples here use proposed
syntax.

Consider a function that logs a greeting. In a test we want to discard the
message. In a program we want to print it. If we put the greeting in a
closure, whoever calls the closure should get to choose where it writes.

```volute
Log = struct { write: Π (message: Text) unit };

greet = λ !{log: Log} (name: Text) unit => log.write(fmt("Hello, {}\n", name));
```

`Log` is a struct. Its fields describe the operations a caller must supply.
The **ambient pack** `!{log: Log}` is part of the function type. Calling
`greet` requires a `Log`. Passing `greet` around preserves that requirement.

A struct used this way describes an algebraic effect. A handler is a
function that supplies the operations to another function. The language
needs an ambient pack, a way to supply it in a scope, and a way to be
polymorphic over it. Both the effect and the handler are library code.

## Three ways to pass an argument

```volute
show = λ [T: Type, impl d: Display(T)] !{log: Log} (value: T) unit =>
  log.write(d.display(value));
```

At `show(42)` the compiler knows where to get each argument.

| Pack | How the argument is chosen | What the call passes |
| --- | --- | --- |
| `[T: Type, impl d: Display(T)]` | Infer `T` and find the instance | `i32` and its `Display` instance, at compile time |
| `!{log: Log}` | Find the nearest matching binding in the caller | A runtime value, which may hold closures |
| `(value: T)` | Read the expression at the call | `42` |

The same packs go on `Π`. Omitting the ambient pack means the function
requires nothing from its caller beyond its ordinary arguments. A function
requiring fewer effects can be used where more are allowed. An effectful
call still cannot supply a value that a type needs while compiling.

The name `log` is local. Matching uses the type, so `!{out: Log}` and
`!{log: Log}` mean the same thing. An unnamed entry such as `!{Log}`
forwards the argument. If an unqualified operation is useful, an ordinary
function gives it a name.

```volute
write = λ !{log: Log} (message: Text) unit => log.write(message);
```

## Supplying an argument

`use` supplies an ambient argument for the rest of a block. Here an ordinary
value supplies every field.

```volute
silent = Log { write = λ (_) => () };

test = λ () unit => (
  use silent;
  greet("Ada")
);
```

`test` is pure. A nested block can supply another `Log`. Leaving the block
restores the previous choice. Two providers for the same type at the same
scope are ambiguous. A missing provider is an error at the call that
needs it, even if the function is never called.

What if the implementation itself prints? Let `IO` name the permission the
host gives the entry to call effectful externs. For example, give `print`
the type `Π !{IO} (message: Text) unit`.

```volute
main = λ !{IO} () unit => (
  use Log { write = print };
  greet("Ada")
);
```

The extra typing rule belongs at `use`. The binding supplies each field
exactly once. Each function must accept the declared arguments and give
the declared result. Its ambient arguments must be available **outside**
the binding. For example, a logger that adds a timestamp can ask the
outer scope for a clock and another `Log`. Its `write` calls that outer
logger. The binding supplies the new logger only to the rest of the block.

Here `greet` asks for `Log`, the binding supplies it, and `main` still
requires `IO`. Omitting `IO` from `main` is an error. So is writing
`bad = Log { write = print };` as an ordinary value. Its field would promise
a pure function. The scoped binding never produces such a value.

To choose a default for the whole program, put `use` in `main`. Declaring
`silent` at the top level makes it available by name. Each function that
relies on its caller for a `Log` still says so in its type.
[Instance search](language.md#typeclasses-and-instances) keeps its existing
compile-time rules.

## What a closure keeps

```volute
later = λ (name: Text) Π !{Log} () unit => λ !{Log} () => greet(name);

example = λ !{IO} () unit => (
  say = (
    use silent;
    later("Ada")
  );
  use Log { write = print };
  say()
);
```

`example` prints once. The closure keeps `name`. Its caller supplies `Log`.
Changing the result type of `later` to `Π () unit` must fail. A nested
function starts with its own ambient pack. It must ask again for any
ambient argument it uses, even if the enclosing function has one.

The important case is taking a field before making the closure.
An ambient name can select an operation or be forwarded. It cannot be
returned or stored as an ordinary record. Taking an operation as a value
keeps its requirement. These functions have the same meaning.

```volute
pick = λ !{log: Log} () Π !{Log} (s: Text) unit => log.write;

expanded = λ !{Log} () Π !{Log} (s: Text) unit =>
  λ !{out: Log} (s: Text) => out.write(s);
```

Both must reject a result type of `Π (s: Text) unit`. Putting the result in a
struct or passing it through `identity` preserves the same requirement.
A rule that only forbids capturing the name `log` would miss this case.

## Polymorphism over a pack

`E: Effects` is a static parameter for a set of requirements. `..E` forwards
the whole set. A call infers the smallest set that accommodates its
callbacks, independently of their order. In `!{Log, ..E}`, take the union
of `Log` and `E`. Requiring the same type twice needs only one argument.

```volute
map = λ [T: Type, U: Type, E: Effects] !{..E} (
  items: List(T),
  f: Π !{..E} (item: T) U,
) List(U) => match (arc.get(items)) {
  Cell(T).Nil => arc.new(Cell(U).Nil),
  Cell(T).Cons { head, tail } => arc.new(Cell(U).Cons {
    head = f(head),
    tail = map(tail, f),
  }),
};
```

This is [list.map](../src/list.volute) with the callback's pack forwarded.
`map(names, text.len)` needs nothing. `map(names, greet)` needs `Log`.
The body of `map` knows neither the operations in `E` nor their providers.

A reusable handler supplies one argument locally and forwards the rest.

```volute
console = λ [A: Type, E: Effects] !{IO, ..E} (
  action: Π !{Log, ..E} () A,
) A => (
  use Log { write = print };
  action()
);
```

The effects of `action` are **latent** until `console` calls it. For an
action that requires `Log` and `Clock`, infer `E` as `{Clock}`.
The caller of `console` supplies `IO` and `Clock`. Replacing the binding
with `use silent;` lets the handler declare just `!{..E}`. If the action
also calls `print` directly, `IO` remains in `E` even with a silent logger.
A handler discharges only the requirement it supplies.

## Requirements that take arguments

Ordinary type functions give us parameterized operations. For instance,
a reader can promise an array whose length is known to the compiler.

```volute
Read = λ (n: usize) => struct { read: Π () Arr(u8, n) };

header = λ !{source: Read(4)} () Arr(u8, 4) => source.read();

sample = λ (bytes: Arr(u8, 4)) Arr(u8, 4) => (
  use Read(4) { read = λ () => bytes };
  header()
);
```

The provider captures runtime bytes. The compiler checks the length.
`Read(4)` and `Read(8)` can coexist, and supplying one leaves the other
outstanding. Two readers of the same size with distinct roles can use
distinct named structs.

## Suspension and the host

An operation returns to its caller like any function. Its implementation
can [await](language.md#coroutines-task-contt-and-await) when the surrounding
context permits suspension. Treat that permission as a separate requirement,
`Suspend`. A reader that waits needs it at the binding site. A reader that
returns captured bytes needs none. A suspended call keeps the bindings
already supplied to its stack frames. Only the host can grant `IO` and
only a running task grants `Suspend`. A user cannot manufacture either
permission with `use`.

The existing one-shot continuation stays with `await`. An ordinary `use`
cannot inspect, discard or resume the rest of a computation. This covers
handlers that return operation results. A handler that explores both
branches of a choice would need more.

Two decisions remain before implementation.

- A task can outlive its creator. Which requirements does `task.start`
  satisfy, and which must a saved task carry in its type for `task.run`?
  Storing a closure in a task must preserve its outstanding requirements.
- How should existing `λ!` and `Π!` signatures migrate? In particular,
  binding Vulkan operations leaves their host effects visible. Claiming
  that a GPU calculation is observationally pure is still a separate,
  unchecked promise under [`trust`](language.md#trust).
