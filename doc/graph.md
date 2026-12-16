# Graphs of values

`graph` (the package `packages/graph`) is values that a program works out when
it runs, written as values of Volute: `a + b` of two of them is a third, made
of the two. Nothing is worked out as a value is made. A graph of them is
lowered to a program of buffers and the steps that fill them, and the program
is run: on the host by `graph.cpu`, or on a GPU through Vulkan by
`graph_vulkan` (the package `packages/graph_vulkan`).
`packages/graph/app/demo.volute` differentiates a small network and takes a
step down its slope, and `packages/graph_vulkan/picture.volute` draws
triangles in the middle of a program.

- [Values](#values)
- [What a value holds](#what-a-value-holds)
- [Programs](#programs)
- [Slopes](#slopes)
- [On a GPU](#on-a-gpu)
- [Operators of a program's own](#operators-of-a-programs-own)

## Values

A `Flow(T)` is numbers on a grid of a shape that is known when the graph is
made, and is the same as long as the graph is. A value is a `param`, given
when the program runs, a `constant`, or made of others:

```volute
x = graph.param(f32, 0, array.span([the(usize, 2), 3]));
w = graph.constant(array.span([the(f32, 1.0), 2.0, 3.0]), array.span([the(usize, 3), 1]));
y = graph.tanh(graph.matmul(x, w) + 0.5);
```

| What | Values |
| --- | --- |
| Arithmetic of numbers in the same place, the two grids stretched to each other | `+`, `-`, `*`, `/`, unary `-`, `gt_mask` |
| A function of each number | `exp`, `log`, `sqrt`, `tanh`, `relu`, `sigmoid`, `square` |
| A fold along an axis | `sum_keepdim`, `max_keepdim`, `sum`, `max`, `sum_all`, `mean_all`, `softmax` |
| The same numbers, placed otherwise | `reshape`, `t`, `slice`, `cast`, `field` |
| The product of matrices | `matmul` |

A shape that does not fit, such as two grids that do not stretch to each
other, ends the program where the value is made.

A function of numbers is one of `shader`'s table (doc/shader.md), which
says how the host and a GPU work it out, alike. `max`, of which `relu` and
`max_keepdim` are made, is `std.math`'s: of two equal numbers, or of two
where either is NaN, the first. So `relu` of NaN is NaN, and the greatest
number along an axis passes over a NaN, as the greatest so far is the
first.

A value used twice is one value, worked out once. Each holds a hash of how it
is made and of the values it is made of, which a program is lowered by: `x =
a + b; x * x` and `(a + b) * (a + b)` are the same graph.

## What a value holds

`T` is any type made of `f32`s, `i32`s or `u32`s alone: a number, an array of
them, or a struct of them, which `std.reflect` lays out as C does. The numbers
of one `T` are the last axis of the grid. `cast` gives the same numbers as
another such type, and `field` a view of one field of each:

```volute
Corner = struct { position: Arr(f32, 2), color: Arr(f32, 3) };

corner_numbers = graph.param(f32, 0, array.span([the(usize, 3), 5]));
corners = graph.cast(Corner, corner_numbers);
colors = graph.field(Arr(f32, 3), corners, "color");
```

Arithmetic is of `f32`s. Numbers of the other kinds are moved: given, viewed
otherwise, and handed to an operator, as the order that triangles join their
corners in is.

## Programs

`graph.program.of(nodes)` lowers the values that are wanted, the `.node` of
each flow, and all they are made of, to a `Program`: buffers, and the steps
that fill them in order.

- A value that only places numbers otherwise is a view of the buffer they are
  in: an offset, and a pitch for each axis, of 0 along an axis that is
  stretched. It copies nothing, but where a view is given another shape and
  its numbers are not one after another, or is handed to an operator of a
  program's own and they are not one after another from the start of its
  buffer: it is then first copied to a buffer of its own.
- A function of numbers that one value alone uses is worked out in the step of
  that value. A step's *element*, what it works out at a place, is so a value
  of `shader`, made through shader's constructors as the program is lowered:
  its inputs are the numbers that the step loads from views, a function of
  numbers that are the same everywhere is worked out, `x * 1` is `x`, and a
  number made twice is made once.
- A fold takes what it folds into its own step. The product of matrices is a
  product of stretched views, summed along one axis: one step.

`graph.program.shown(program)` writes a program as text, a line for each
buffer and each step, the views a step loads in the order of its inputs, and
under it its element as `shader.shown` writes it. For `graph.matmul(a, b)`,
where `a` is param 0, of shape [2, 3], and `b` is param 1, of shape [3, 2]:

```
%0 = param 0 of 6
%1 = param 1 of 6
%2 = made of 4
%2 <- sum of 3 along 1 over [2, 1, 2] from %0+0[3, 1, 0], %1+0[0, 2, 1]
  %0 = input 0: f32
  %1 = input 1: f32
  %2 = mul(%0, %1)
```

`graph.cpu.run(program, params)` runs a program on the host, where `params`
are a `Tensor` for each param, in order, and gives a `Tensor` for each value
that was wanted. It orders a step's element once with `shader.ordered`, and
works it out at each place with `shader.evaluated`, each of its numbers
once. It gives an error where the params are not of the kinds and
sizes of the program's, or a step has no form on the host. `graph.tensor`
makes a tensor of numbers in a shape, and `graph.numbers` gives back the
`f32`s of one. For `y` above:

```volute
lowered = program.of(span.only(y.node));
given = span.only(graph.tensor(array.span([the(f32, 1.0), 2.0, 3.0, 4.0, 5.0, 6.0]), array.span([the(usize, 2), 3])));
worked = graph.numbers(result.unwrap(cpu.run(lowered, given))[0].data);
```

## Slopes

`graph.grad.grad(loss, x)` is how much `loss`, which is one number, changes
with each number of `x`, and `grads(loss, xs)` the same for each of `xs`, in
one walk back. A slope is a value of the same graph: it is lowered and run as
any other, with the values it is worked out with, and has a slope of its own.
`graph.slopes` says the slope of each function of numbers that graph makes,
and `graph.fold_of` that of each fold.
A value made by `slice` or `field`, or by an operator of a program's own,
passes no slope back: `grad` ends the program where a slope reaches one on
its way back to `x`. The walk back goes only through values made of `x`, so a
loss that slices its data, or takes a field of it, still has a slope for each
weight.

## On a GPU

`graph_vulkan.open()` finds a GPU that has every feature of
`graph_vulkan.features.required` (64-bit and 16-bit integers, BC texture
compression, geometry shaders, fragment stores and atomics, dynamic and
non-uniform indexing of sampled-image arrays, device addresses, scalar block
layout, the Vulkan memory model, demotion to a helper invocation, subgroup size
control, 16-bit storage and float16, dynamic rendering, synchronization2),
turns them on, and
also turns on ray tracing, cooperative matrices and bfloat16 where the device
lists them: a device without them opens all the same.
`graph_vulkan.pipelines(gpu)` is the cache that pipelines are made in: one
layout for every pipeline, of the texture set and 256 bytes of push constants,
and the pipeline of each `shader.Shader` made so far, each made once
(doc/shader.md). `graph_vulkan.compile(gpu, pipelines, program, operators)`
makes a buffer on the GPU for each of the program's, each with a device
address, and a *table* that holds, at each buffer's slot (its place among the
program's buffers), the buffer's address and its count of words, as a
`shader.Address(u32)` is laid out. It records every step into one command
buffer, with a barrier after each step, and the `Compiled` program holds the
table, which no command names, and hands its pipelines on to the next program
compiled. `graph_vulkan.run(compiled, params)` writes the params, runs the
command buffer and reads back what was wanted. `compile` gives an error where
the program has an operator of its own that none of `operators` is named for,
and `run`, as `graph.cpu.run` does, where the params are not of the kinds and
sizes of the program's. A failure of Vulkan itself ends the program.

Every step is given the same push constants, a `graph_vulkan.Given`: the
table's address and count, then 60 words. Word 0 is the slot of the buffer
that the step fills, word 1 its number of places, then come the slots of the
buffers it reads, in order, of the other buffers it fills, and the step's own
numbers. A step of no places records nothing, and one given more than 60 words
is an error.

The shader of a kernel is a compute stage that `graph_vulkan.kernels` builds
with `shader` (doc/shader.md): the step's element is made again with each
input the number its view has at the place, a fold is a loop in it, and a
view is arithmetic on where the place is. Every shape, and every place a view starts at, is a constant of the
shader, which finds its buffers in the table by the slots of its push words,
so steps that differ only in their buffers have one shader, and one pipeline.
Each kernel is recorded as a pass of its own shader, and `shader.spirv`
writes the module of its pipeline. No GLSL is written, and no compiler is
run.

`graph_vulkan` is a package of its own, so that a program that runs on the
host alone links no Vulkan. Its tests need a driver, which
`bazelisk test //...` does not ask for, and are tagged `gpu`: CI runs them on
Mesa's lavapipe under the validation layer. Each that makes pipelines checks
every module of `graph_vulkan.modules` with `spirv_check`.

## Operators of a program's own

An operator that a program brings is a `graph.Custom` in the graph, made by
`graph.custom`, and the host has no form for it. `graph_vulkan.compile` takes
the `Operator` of the same name from its `operators`, whose `record` is given
a `Recording` (the GPU, the commands, the pipelines and the table's address)
and the `Bound` buffers of its inputs and of its value, each with its slot and
shape. It records its passes into the command buffer, as many as it needs,
with a barrier between one and the next, and gives back the recording with any
pipeline it made among its pipelines. `graph_vulkan.pass(name, built)` is an
operator of one pass: `built` makes a `Pass` of the bound buffers, a
`shader.Shader` of a compute stage, its own numbers and its number of places,
which is recorded with its push constants in a 2-D grid of workgroups, as a
kernel is, its pipeline made once among the recording's.
`packages/graph_vulkan/pass.volute` reverses each row of a value by such a
pass, built with `shader`, between kernels, and a second program compiled with
the first's pipelines keeps the pass's.

`graph_vulkan.raster` is such an operator: triangles drawn as a picture.
`drawing(V, name, vertex, fragment)` is a `Drawing(V)`, a way of drawing
corners that are `V`s with the two shaders, as SPIR-V, whose vertex shader
takes the fields of a `V` as its inputs in order.
`drawn(how, corners, order, width, height)` is the picture, whose pixels are
each a red, a green, a blue and an alpha, and `operator(how)` is how Vulkan
draws it. It takes two passes, one that draws into an image and
one that copies the image to the buffer of its value, and the host has no
form for it. Its pipeline is made with the one layout each time it is
recorded, until `shader` builds its stages (S3 in doc/renderer.md). Once
drawn, the picture is numbers as any other.
