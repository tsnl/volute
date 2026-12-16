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
- [What a run carries to the next](#what-a-run-carries-to-the-next)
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
| Arithmetic of numbers in the same place, the two grids stretched to each other | `+`, `-`, `*`, `/`, unary `-`; of integers `%`, `&`, `\|`, `^`, `<<`, `>>`, `~` |
| A comparison, giving a `u32` 1 or 0, and a choice by one | `lt`, `le`, `gt`, `ge`, `eq`, `ne`, `gt_mask`, `select` |
| A function of each number | `exp`, `log`, `sqrt`, `tanh`, `sin`, `cos`, `pow`, `floor`, `abs`, `minimum`, `maximum`, `relu`, `sigmoid`, `square`, `leading_zeros` |
| Each number as one of another kind | `convert`, the nearest, and `bitcast`, the same bits |
| One number, and where each place is | `number`, `place` |
| A fold along an axis | `sum_keepdim`, `max_keepdim`, `min_keepdim`, `sum`, `max`, `min`, `sum_all`, `mean_all`, `softmax` |
| The same numbers, placed otherwise | `reshape`, `t`, `slice`, `cast`, `field` |
| Numbers read where other numbers say | `gather`, `shifted` |
| Values, one for each number of a type | `pack` |
| The product of matrices | `matmul` |

`graph.number(x)` is the number `x` at the one place of a grid of no axes,
which stretches to any, and `graph.place(dims, axis)` is where each place of
a grid of the shape `dims` is along `axis`, as `u32`s. `select(c, yes, no)`
is `yes` where `c` is not 0. A shape that does not fit, such as two grids
that do not stretch to each other, or numbers of two kinds, ends the program
where the value is made.

`gather(data, at)` reads `data` where `at` says: a `Flow(u32)` for each axis
of the grid of `data`, stretched to each other, whose grid the value has.
Each place is read as an `i32` and clamped into its axis, so a place past
either end reads the nearest number, and from an axis of no places every
number is 0, a value found as the graph is made. `shifted(image, rows,
columns)` reads `image` `rows` rows down and `columns` columns right of each
place, clamped into it: a gather along the last two axes of its grid.

A function of numbers is one of `shader`'s table (doc/shader.md), which
says how the host and a GPU work it out, alike, and defines once what a GPU
leaves undefined: an integer divided by 0, and its remainder, are 0, the
least `i32` divided by -1 is itself, a shift is by the count's lowest five
bits, and a float converted to an integer is cut toward 0 and saturated,
NaN to 0. `max`, of which `relu` and `max_keepdim` are made, and `min`, of
which `min_keepdim` is, are `std.math`'s: of two equal numbers, or of two
where either is NaN, the first. So `relu` of NaN is NaN, and the greatest or
least number along an axis passes over a NaN, as the one so far is the
first.

A value used twice is one value: a step that uses it twice works it out
once. Each holds a hash of how it is made and of the values it is made of,
which a program is lowered by: `x = a + b; x * x` and `(a + b) * (a + b)`
are the same graph.

## What a value holds

`T` is any type made of `f32`s, `i32`s and `u32`s: a number, an array of
them, or a struct of them, which `std.reflect` lays out as C does. The numbers
of one `T` are the last axis of the grid, and a struct of numbers of several
kinds is the words of `u32`s. `cast` gives the same numbers as another such
type, and `field` a view of one field of each, as numbers of the field's
kind. Where the kind changes, the bits are taken as they are, by a view of
the same words:

```volute
Corner = struct { position: Arr(f32, 2), color: Arr(f32, 3) };

corner_numbers = graph.param(f32, 0, array.span([the(usize, 3), 5]));
corners = graph.cast(Corner, corner_numbers);
colors = graph.field(Arr(f32, 3), corners, "color");
```

`pack(T, parts)` goes the other way: `T`s made of one value for each of
their numbers, in order, each of its number's kind. A step works the parts
out at each place and stores them there together, and a `field` of the pack
is a view of that buffer, which works none of them out again:

```volute
Pair = struct { first: f32, second: f32 };

pair = graph.pack(Pair, array.span([(a * b + a).node, (a * b * b).node]));
first = graph.field(f32, pair, "first");
```

`graph.vec` is vectors as three flows of `f32`s: a `Vec3` holds one flow
for each axis. `of` takes the three numbers at each place of a
`Flow(Arr(f32, 3))` as one, `packed` gives them back so, and `parts` gives
the values to `pack` them with others. `dot`, `cross`, `length`,
`normalized`, `scaled`, and `+`, `-`, `*`, `/` and unary `-`, each of the
components, are functions of numbers, so a stage of vectors is one step.

A function of numbers works on the kinds that shader's table gives it:
arithmetic, comparisons and choices on all three, bits and `%` on integers,
and the functions of floats on `f32`s. A fold, and a host `f32` beside a
flow, as in `x + 0.5`, are of `f32`s; `number` gives a number of any kind.

## Programs

`graph.program.of(nodes)` lowers the values that are wanted, the `.node` of
each flow, and all they are made of, to a `Program`: buffers, and the steps
that fill them in order.

- A value has a buffer where it is given, as a param or a constant, and where
  something reads it as one: it is wanted, a fold or a pack, gathered from,
  an operand of a product of matrices or of an operator of a program's own,
  or a view that no pitch can say. A buffer of a value of no places has one
  number, which nothing reads.
- Any other value, a function of numbers, a number or a place, is worked out
  in each step that uses it, once in each. A step's *element*, what it works
  out at a place, is so a value of `shader`, made through shader's
  constructors as the program is lowered: its inputs are the numbers that
  the step loads from views, each of its view's kind, at the place or, for a
  gather, where its own inputs, a place along each axis of the view, say,
  and its places where the place is along an axis; a function of numbers
  that are the same everywhere is worked out, `x * 1` is `x`, and a number
  made twice is made once. A comparison is the `u32` of its `bool`, as `u32(lt(a, b))`. A
  pack's element is a composite of its parts, which the step stores one
  after another at each place.
- A value that only places numbers otherwise is a view of the buffer they are
  in: an offset, and a pitch for each axis, of 0 along an axis that is
  stretched. It copies nothing, but where a view gives another shape to
  numbers that are not one after another, other than by adding or dropping
  axes of extent 1, or is handed to an operator of a program's own and they
  are not one after another from the start of its buffer: it is then first
  copied to a buffer of its own, once for the operators that read it, and
  the copy is its view from then on. A view of a function of numbers is made as
  the function of views of what it is of, a view of a place or a gather is
  made of views of where it reads, and a view of one as another kind as the
  bits of each number, so it has no buffer either: where `pairs` is a param
  of `Pair`s, the field `second` of `pairs * 2.0` is that field of `pairs`,
  times 2, and the field `second` of a gather of `pairs` reads that field
  alone.
- A fold takes what it folds into its own step. The product of matrices is a
  product of stretched views of its operands' buffers, summed along one
  axis: one step, which works neither operand out again for each row or
  column of the other.
- A step of no places does nothing, and a fold along an axis of extent 0
  gives its start: 0 for a sum, minus infinity for a `max`, and infinity for
  a `min`.

A value that two steps use is so worked out in each, and graph code that
makes several values of one stage packs them into one value, whose fields
later steps read as views.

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

For `pair` above, where `a` and `b` are params 0 and 1, of shape [3], the
step works the product out once and stores both numbers of each `Pair`:

```
%0 = param 0 of 3
%1 = param 1 of 3
%2 = made of 6
%2 <- over [3] from %0, %1
  %0 = input 0: f32
  %1 = input 1: f32
  %2 = mul(%0, %1)
  %3 = add(%2, %0)
  %4 = mul(%2, %1)
  %5 = composite(%3, %4)
```

`graph.cpu.run(program, params)` runs a program on the host, where `params`
are a `Tensor` for each param, in order, and gives a `Tensor` for each value
that was wanted, as a first run does. It orders a step's element once with `shader.ordered`, and
works it out at each place with `shader.evaluated`, each of its numbers
once: about a fifth of a microsecond for each, optimized or not, so a test
that runs much graph code on the host keeps its places few, as
`packages/renderer/lambert.volute` does. A buffer is words: each is read as
the kind of the view that loads it, and an output is given as numbers of its
view's kind, bit for bit. It
gives an error where the params are not of the kinds and sizes of the
program's, or a step has no form on the host. `graph.tensor` makes a tensor
of numbers in a shape, `graph.numbers` gives back the `f32`s of one, and
`graph.words_of` the bits of its numbers, of any kind. For `y` above:

```volute
lowered = program.of(span.only(y.node));
given = span.only(graph.tensor(array.span([the(f32, 1.0), 2.0, 3.0, 4.0, 5.0, 6.0]), array.span([the(usize, 2), 3])));
worked = graph.numbers(result.unwrap(cpu.run(lowered, given))[0].data);
```

## What a run carries to the next

A program may be run again and again, given new params each time, and carry
what one run works out to the next. `graph.state(T, slot, dims)` is a value
that a run is given as the `slot`th state: what the run before gave it, and
zeros before the first run. `graph.carry(state, next)` says that the next
run is given `next` as `state`; the program ends where `next` is not of the
state's shape and kind, or `state` is no value that `graph.state` made.
`graph.program.carrying(nodes, carried)` lowers the values that are wanted
and the next of each carry; `of(nodes)` carries nothing.

```volute
count = graph.state(f32, 0, span.empty());
counter = program.carrying(span.only(count.node), span.only(graph.carry(count, count + 1.0)));
```

A state has a buffer, as a param does, and each next a whole buffer of its
own, which the state's takes once the steps are done, so a run reads each
state as it was when the run began. A next that is not a whole buffer, or is
a state's, as where two states swap, and an output that is a view of a
state's buffer, are first copied to a buffer of their own. `program.shown`
writes each carry after the steps:

```
%0 = state 0 of 1
%1 = made of 1
%2 = made of 1
%1 <- over [] from %0
  %0 = input 0: f32
%2 <- over [] from %0
  %0 = input 0: f32
  %1 = f32 1
  %2 = add(%0, %1)
%0 <- %2 for the next run
```

`graph.cpu.run_after(program, params, state)` is a run after the one that
gave `state`, a `Tensor` for each state in order of their slots. It gives a
`graph.cpu.Ran`: its `outputs`, and the `state` that the next run is given,
each carried slot's next in its place and the rest as they were. It gives an
error also where the state is not of the kinds and sizes of the program's.
`graph.program.initial(program)` is the state before the first run: zeros
for each slot, as one axis, which `cpu.run` is given. A state passes no
slope back, as a param does not.

## Slopes

`graph.grad.grad(loss, x)` is how much `loss`, which is one number, changes
with each number of `x`, and `grads(loss, xs)` the same for each of `xs`, in
one walk back. A slope is a value of the same graph: it is lowered and run as
any other, with the values it is worked out with, and has a slope of its own.
`graph.slopes` says the slope of each function of numbers that graph makes,
and `graph.fold_of` that of each fold: `minimum`, `maximum` and `select` pass
all of it to the number they take, the greatest or least along an axis to
the numbers that tie for it, shared among them, and a floor, a comparison, a
function of integers or giving them, a conversion from integers and the bits
of a number pass none. A `pack` passes each part the slope of its number,
and a `slice` or `field` of a pack's numbers passes its slope to the parts
that made them, and none to the others. Any other `slice` or `field`, a view
of a buffer as another kind, a `gather` or `shifted` until a scatter that
adds exists, and a value made by an operator of a program's own pass no
slope back: `grad` ends the program where a slope reaches one on its way
back to `x`. A `place`, made of no other value, passes none. The walk back
goes only through values made of `x`, so a loss that slices its data, or
takes a field of it, still has a slope for each weight.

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
and the pipeline of each compute stage, or vertex and fragment stage, of
`shader` made so far, kept under its stages and made once (doc/shader.md). `graph_vulkan.compile(gpu, pipelines, program, operators)`
makes what is made once to run a program: a buffer on the GPU for each of
the program's, in memory of the device's own, each with a device address,
and a *table* that holds, at each buffer's slot (its place among the
program's buffers), the buffer's address and its count of words, as a
`shader.Address(u32)` is laid out. It copies the constants and the table into
their buffers, each from a buffer that the host writes, and zeroes each
state's. It records every step once into one command buffer, the *body*, with
a barrier after each step, and after the last a copy of each next into its
state. The `Compiled` program holds the table, which no command names, and
hands its pipelines on to the next program compiled. `compile` gives an error
where the program has an operator of its own that none of `operators` is
named for. A failure of Vulkan itself ends the program.

As the steps run in order, a buffer that a step fills lends its memory, once
its last reader has run, to one that a later step fills of no more words,
first fit; an output and a next lend to none, and no step fills a param, a
constant or a state. `graph_vulkan.lenders(program)` says whose memory each
buffer is in. Each keeps a buffer of its own size, bound to the start of the
memory, and its slot, whose entry holds its own count, so a load past its end
gives zero. `packages/graph_vulkan/pooling.volute` runs a chain of made values
and a state in less memory, against the host.

A compiled program runs a frame after another. `graph_vulkan.frames(compiled,
in_flight)` is what the host touches of each frame in flight, `in_flight` of
them at a time, frame `f` in flight `f % in_flight`: a buffer that the host
writes each param to, one that each buffer an output views is read back
into, the commands that copy them, and a fence.
`graph_vulkan.submit(frames, frame, params)` waits until the frame
`in_flight` before it is done, writes the params and runs the frame: its
upload, the body and its download. `graph_vulkan.outputs(frames, frame)`
waits until the frame is done and reads back what was wanted, which must be
before the frame `in_flight` after it is submitted. Every command buffer
begins with a barrier after all that the queue ran before it, so frames run
one after another on the GPU, while the host makes the next ready and reads
back the last, and each reads the states that the one before left.
`submit` gives an error, as `graph.cpu.run` does, where the params are not of
the kinds and sizes of the program's: such a frame is not run, and its flight
runs the next. `graph_vulkan.run(compiled, params)` is a frame of one flight,
submitted and read back. `packages/graph_vulkan/frames.volute` runs frames
three in flight, carrying states, against `graph.cpu.run_after`.

Every step is given the same push constants, a `graph_vulkan.Given`: the
table's address and count, then 60 words. Word 0 is the slot of the buffer
that the step fills, word 1 its number of places, then come the slots of the
buffers it reads, in order, of the other buffers it fills, and the step's own
numbers. A step of no places records nothing, and one given more than 60 words
is an error. A buffer has a word at least, as Vulkan has none of no size.

The shader of a kernel is a compute stage that `graph_vulkan.kernels` builds
with `shader` (doc/shader.md): the step's element is made again with each
input the number of its kind whose bits its view has at the place, or where
a gather's places say, and each place where the invocation's place is, each
node once, a fold is a loop in it, a view is arithmetic on where the place
is, and a pack's numbers are stored one after another at the place. Every shape, and every place a view
starts at, is a constant of the shader, which finds its buffers in the table
by the slots of its push words, so steps that differ only in their buffers
have one shader, and one pipeline. Each kernel is recorded as a pass of its
own shader, and `shader.spirv` writes the module of its pipeline. No GLSL is
written, and no compiler is run.

`graph_vulkan` is a package of its own, so that a program that runs on the
host alone links no Vulkan. Its tests need a driver, which
`bazelisk test //...` does not ask for, and are tagged `gpu`: CI runs them on
Mesa's lavapipe under the validation layer. Each that makes pipelines checks
every module of `graph_vulkan.modules` with `spirv_check`.

## Operators of a program's own

An operator that a program brings is a `graph.Custom` in the graph, made by
`graph.custom`, and the host has no form for it. `graph.customs(op, inputs,
made)` is one that makes several values in one step, one of the kind and the
shape of each `Shaped` of `made`, each in a buffer of its own that the step
fills whole; one that nothing else reads is the operator's scratch, so an
operator never makes a buffer itself. `graph.custom` makes one value.
`graph_vulkan.compile` takes the `Operator` of the same name from its
`operators`, whose `record` is given a `Recording` (the GPU, the commands,
the pipelines and the table's address) and the `Bound` buffers of its inputs
and of its values, each with its slot and shape, from which it reads its
counts. It records its passes into the command buffer, as many as it needs,
with a barrier between one and the next, and gives back the recording with any
pipeline it made among its pipelines. `graph_vulkan.pass(name, built)` is an
operator of one pass: `built` makes a `Pass` of the bound buffers, a
`shader.Shader` of a compute stage, its own numbers and its number of places,
which is recorded with its push constants in a 2-D grid of workgroups, as a
kernel is, its pipeline made once among the recording's.
`packages/graph_vulkan/pass.volute` reverses each row of a value by such a
pass, built with `shader`, between kernels, and a second program compiled with
the first's pipelines keeps the pass's; `packages/graph_vulkan/customs.volute`
halves a value into two by one pass, whose second buffer filled is the push
word after those of what it reads.

`graph_vulkan.raster` is such an operator: triangles drawn as a picture.
A `Drawing(C, V)` is a way of drawing corners that are `C`s, with a name and
two stages of `shader`: `placed` places a corner and gives the varyings, a
`V`, that the pixels of its triangles are given interpolated, and `shaded`
gives what such a pixel is. The vertex stage reads its own corner, the one
that the order names at its vertex, from the words of the corners, so its
pipeline has no vertex input.
`drawn(how, corners, order, width, height)` is the picture, whose pixels are
each a red, a green, a blue and an alpha, and `operator(how)` is how Vulkan
draws it. It takes two passes, one that draws into an image and
one that copies the image to the buffer of its value, and the host has no
form for it. Its pipeline is made once among the recording's, as a kernel's
is. `raster.drew` draws into a target of each of several formats, each copied
into the value from an offset of its own, for an operator of a program's own.
`raster.rendered` records several draws into such targets, cleared to words of
its own: each a pipeline's two stages, the faces it culls and a range of
vertices. Where their fragment stage is tested, the draws also keep a depth,
cleared to 0, and a pixel is drawn only where it is nearer than the one drawn
there before, the greater nearer. The renderer draws its hits so
(doc/renderer.md §4.2). Once drawn, the picture is numbers as any other.

`graph_vulkan.sort` is an operator of several passes. `by_key(keys, values)`
gives `Sorted { keys, values }`, pairs of `u32`s in order of their keys, those
of equal keys in the order of their places, by a radix sort of each byte of
the keys from the lowest; 0 or 1 pairs are themselves. It is one step, which
also fills its scratch: the pairs between bytes, and the counts that it scans.
`operators()` gives how Vulkan records it: for each byte, how many of each
workgroup's pairs have each digit, a scan of those counts, and the pairs moved
where the scan says, passes of `shader` built for the subgroups that
`graph_vulkan.subgroups_of(gpu)` gives, each recorded by
`graph_vulkan.dispatched` with `graph_vulkan.written_through`'s barrier
between one and the next (doc/renderer.md §3.11).
`packages/graph_vulkan/sort.volute` checks it against a sort on the host.

`bvh.walk` is another: `closest(tree, rays, cutout, inputs)` and
`occluded(...)` are values of a hit, or of 1 or 0, for each ray of `rays`,
which a pass of each works out by walking the tree, itself values, in a
compute shader, and `operators(cutout, textures)` gives both passes,
recorded where the scene's textures are bound for the cutout to sample
(doc/renderer.md §5.4). `packages/bvh/traced.volute` checks them against
the walks of the tree on the host.

The renderer brings two more: `renderer.hits`, the nearest hit of each
camera ray, drawn by `raster.rendered`, and `renderer.surfaces`, a pass that
turns each hit into the surface there, sampling the scene's textures at the
level that a cone around the ray covers (doc/renderer.md §4.2 and §4.3).
`renderer.albedo_frame` sets them between graph values: the camera's rays
before them, and after them each surface's albedo as words of 8-bit sRGB.
`renderer.frame` sets them and the walk of the tree with the cards' cutout
between graph values too: after the first surfaces, each bounce is one
kernel of `renderer.bounced`, whose rays the walk and `surfaces` read, and
the light the paths gather is filtered by `svgf` with the history and the
camera that the frame before carried, and tonemapped into words of a
picture, which `packages/renderer/app/frames.volute` writes as PNGs, two
frames in flight.

## Textures

Textures are not values of a graph: a scene makes its own once, and the
operators that sample them bind them. `graph_vulkan.textures(gpu, pipelines,
images)` makes each `Texture` an image of its levels in memory of the device's
own, in the general layout, filled from one staging buffer, with a sampler for
each pair of wraps, linear between texels and between levels. The set that it
gives holds 4096 textures, every one written: texture i at element i, and white
at each after them; its layout is the one that every pipeline has. A texture is
BC1, BC3, BC4 or BC5 blocks (as `bcn` encodes them) or RGBA bytes, and
`textures` gives an error naming one whose format is not among them, whose
levels are more than its texels have or none, or whose level has other bytes
than its texels take; or where there are more than 4096.
`graph_vulkan.sampling(textures, operator)` is `operator` recorded where the
set is bound, so that its passes and drawings sample it with
`shader.sampled_at`, at a level in any stage, or `shader.sampled`, at the level
that the derivatives give in a fragment stage (doc/shader.md).
`packages/graph_vulkan/textures.volute` samples textures at a level by a pass,
and by derivatives by a drawing of `graph_vulkan.raster`.
