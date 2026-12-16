
# Shaders as values

`shader` (the package `packages/shader`) is staged code generation, as Scala's Lightweight Modular Staging (LMS) does it. The host program is the first stage. As it runs, it builds a graph of the values a GPU program works out, and that graph is the second stage. LMS has `Rep[T]`; `shader` has `Rep(T)`, a handle to a node that stands for a `T` the GPU works out when the shader runs. `T` is a Volute type, so staging code inspects it while it builds: `field(it, "normal")` has the type of `T`'s field `normal`, which `std.reflect` finds while compiling, and the shader's layout of `T` comes from the same `std.reflect`. LMS's smart constructors carry over: a function of constants folds as it is made; a value used twice is one node; effects are ordered by a state threaded through them; abstraction costs the shader nothing, because it ran on the host.

`shader` replaces GLSL. Nothing is compiled ahead of time and no SPIR-V file is checked in. The host builds the shader it needs for the device and scene it has: the number and formats of the render targets, which material features are on, the device's subgroup size and cooperative-matrix shapes.

The same values serve `graph`: a step of a `graph` program is a per-place value of `shader`, and the renderer's passes are steps of a graph program. `doc/renderer.md` is the renderer built on both. Its §9 is the one stack of pull requests for both documents; the ids here (L1, S1a, G1b and the rest) are its rows.

Of this, L1, S1a, S1b, S1c, S2a, S2b, S2c, G1a, G1b, G2, S3, G3a, V2, B1, G3b and S4 are built, and what P2a added for the renderer's raster: the language gaps 1 to 5 ([Language gaps](#language-gaps)) and `volute_error_test`; and in `packages/shader`, nodes, `Ty` and the [table of functions](#the-table-of-functions), with `ordered`, `evaluated` and `shown`; staged values, `Rep(T)` and what makes them; on the host, regions and effects ([Control flow](#control-flow), [Effects](#effects)) and buffers by address with their checked accesses ([Resources](#resources)); workgroup memory in phases, atomics and subgroup operations ([Workgroup memory](#workgroup-memory), [Subgroups](#subgroups)); the compute, vertex and fragment stages, their link, schedule and writer ([Stages](#stages-and-their-interfaces), [Link](#link), [Schedule](#schedule), [Write](#write)); in `packages/graph_vulkan`, the pipeline cache, `dispatch` and `bind`, which ask for full subgroups of a kernel's size and check its workgroup memory and subgroups against the device, graph's kernels built with `shader` ([Kernels](#kernels)), and `raster` drawing with a vertex and a fragment stage, culling faces and testing a depth as P2a made it; and in `packages/graph`, each kernel's element a value of `shader`, worked out on the host through `ordered` and `evaluated`, of flows of three kinds, a pack's a composite of its parts, and a gather an input over the places it reads ([What graph and shader share](#what-graph-and-shader-share-and-what-changes)); and in `packages/bvh`, the walk of a tree in a compute shader, the first tracer, and a pass of a program that traces rays with it ([Ray tracing that shares code](#ray-tracing-that-shares-code)); and in `packages/renderer`, P2b's `surfaces`, a pass that samples a scene's textures at the level a ray's cone covers and bends normals by normal maps ([The G-buffer](#the-g-buffer)). *Checked* means the code compiled and ran in a sketch ([Sketches](#sketches)), with the `graph` branch's compiler plus a first patch for L1 (`index_of`, the `std.reflect` exports, the `core_search.fill` fix). Where a later decision changed a sketch's code, this document says so, and that code is not checked.

Staged code is written with combinators over today's `lambda (...) => ...`: a region is a lambda that `branch` or `loop` calls. A staged `if`, a loop form and shorter lambdas come later, in a language design of their own ([gap 7](#language-gaps)).

## Values: `Rep(T)` and the graph

```volute
Rep (T: Type) = struct { node: Value, of: Phantom(T) };
Value = struct { held: Arc(Node) };
Node = struct { op: Op, inputs: Span(Value), ty: Ty, hash: u64 };
```

This is graph's node with a `Ty` in place of shape and kind; `shader` keeps its own copy. A hash is worked out when the node is made, from its op, its type and its inputs' hashes, with the op's tag stirred before what the op holds is mixed in: `hash.mix(1, 4)` is `hash.mix(2, 7)`, so mixing them as graph's `key` does would make `input 4` and the constant 7 hash alike, and two values made alike of them one (`nodes_test`). Two values are equal when they are one node, or when their hashes, ops, types and inputs' hashes are equal: one level down, then 64-bit hashes, as graph's. Checked: `(x * 2.0).node == (x * 2.0).node` printed `true`. A `Rep(T)` is a pointer on the host; the value it stands for has `T`'s layout.

`Ty` is the layout the writer declares, from `std.reflect`:

```volute
Ty = enum {
  Scalar { kind: Kind },
  Vector { kind: Kind, count: usize },
  Array { element: Span(Ty), count: usize },
  Struct { parts: Span(Ty), offsets: Span(usize), size: usize },
  Empty,
  State,
  Shared { element: Span(Ty), count: usize },
  # A cooperative matrix: only the operations on tiles make one.
  Tile { element: Span(Ty), rows: usize, columns: usize, role: u32 },
  # A part with no layout in a shader, by its field's name: an error where the writer meets it.
  Unstaged { name: Text },
};

ty_of (T: Type) Ty = ty_in(reflect.of(T));
```

S1a built it but for `State`, which S1c added, `Shared`, which S4 added, and `Tile`, which comes with H3. An array of two to four numbers is a vector, and a workgroup array's leaves are an array of each leaf of its element. A part of no size is `Empty`, which keeps its place among the parts and which the writer leaves out. A number no shader has (`u8`, `i64`, `f64`) is `Unstaged` as an enum is; a struct is laid out part by part, so a `Text` is a struct of an unstaged `bytes`, and a `T` with no layout at all is `Unstaged { name = "it" }`. Offsets are C's, as `std.reflect` lays them out, and every block is declared with scalar block layout, so an `Arr(f32, 3)` takes 12 bytes on both sides. A field that crosses to the host is a `u32`, never a `bool`.

**What `T` can be.** Numbers (`f32`, `u32`, `i32`, `u64`, `bool`, and `f16` and `bf16`, which Volute has from H1), fixed arrays and structs of them, and parts of no size. An enum, `Span`, `Text`, `Arc`, `Ptr` or function has no layout in a shader, so nothing staged is a sum: a staged choice is a `select` or a `branch`. Such a `Rep(T)` compiles; `ty_of` gives the part `Unstaged { name }` and the writer reports it when the host builds. A compile error would be better: `Rep` could carry `Phantom(Staged(T))`, a trap worked out while compiling (checked: `Rep(Surface)` holding an `Option(u32)` gives `error[not-comptime]: trap cannot run while compiling`), but it also refuses parts of no size, which kernels need, since `size_of` is worked out only when the program runs (checked, for a `Workgroup` handle and a `unit`; [gap 16](#language-gaps)).

**A node's type.** The writer reads `ty`, never `T`. `ty` is `ty_of(T)` except where an operation put in a tile or a workgroup handle: `with` gives the struct the type of what it puts in, and a loop carries the type of its start. Where a value meets memory (a load, a store, push constants, a target) its `ty` must be `ty_of(T)`; a tile or handle there is an error when the host builds.

**Smart constructors** fold only what is exact: a function of constants, vectors of them and zeros included, by the [table of functions](#the-table-of-functions) that `graph.cpu` also uses; `x * 1`, `1 * x`, `x / 1`; for integers `x + 0`, `0 + x`, `x * 0`; `select` on a constant; a conversion to the type it is of, which is itself, and a conversion of a `bool`'s conversion, which is one of the `bool`, so graph's `f32(u32(gt(a, b)))` is `f32(gt(a, b))` (G2); a part just put in by `with` or `array_of`, or of zeros. `x + 0.0` is not `x` at `-0.0`, and `x * 0.0` is not `0` at infinity. `constant(2.0) * 3.0 + x * 1.0` is one addition of 6.0 (`values_test`). They are untyped, on `Value`s (`applied`, `part_value`), and the typed ones over `Rep(T)` call them. `zero(T)` of a number is the constant 0; of anything else it is one `Zero` node, whose parts are zeros.

**Numbers from the host** become constants through `Number(T) = struct { bits: Fn (T) u64 }`, with instances for `f32`, `u32`, `i32`, `bool`, and `f16` and `bf16` in H2. Arithmetic asks for `Arith(T)`, which numbers and arrays of numbers have. Each arithmetic class has three generic instances (two staged values, or a staged value with a host one on either side), and a vector is scaled by a number:

```volute
Arith (T: Type) = struct { constant_of: Fn (x: T) Value };

impl _ [T: Type] {Arith(T)} = Add(Rep(T), Rep(T), Rep(T)) { add (a, b) = binary(Function.Add, a, b.node) };

impl _ [T: Type] {s: Arith(T)} = Add(Rep(T), T, Rep(T)) { add (a, b) = binary(Function.Add, a, s.constant_of(b)) };

impl _ [N: Type, n: usize] {Arith(N)} = Mul(Rep(Arr(N, n)), Rep(N), Rep(Arr(N, n))) { mul (v, x) = binary(Function.Mul, v, x.node) };
```

In `x * 2.0 + 1.0` the literals take `f32` from `x`; `v + w`, `v * x` and `v * 2.0` each find one instance, and each is one node (`values_test`). `&`, `|` and `^` ask for `Bits(T)` (`bool`, `i32`, `u32`), and `%`, `<<`, `>>` and `~` for `Integer(T)` (`i32`, `u32`), each in the two forms with a staged or a host number on the right; `!` works on `Rep(bool)`. The table's other functions have names: `min`, `max`, `abs`, `floor`, `sqrt`, `exp`, `log`, `sin`, `cos`, `tanh`, `pow`, `leading_zeros`, `convert(U, x)`, `bitcast(U, x)`, `dot`, `cross`, `normalized` and `length`. The prelude's `<` and `==` give a host `bool`, so comparisons are functions, `lt`, `le`, `gt`, `ge`, `eq` and `ne`, until comparison classes have an output type ([gap 6](#language-gaps)):

```volute
Compare (A: Type, B: Type) = struct { compared: Fn (f: Function, a: A, b: B) Rep(bool) };

lt [A: Type, B: Type] (a: A, b: B) {c: Compare(A, B)} Rep(bool) = c.compared(Function.Lt, a, b);

eq [A: Type, B: Type] (a: A, b: B) {c: Compare(A, B)} Rep(bool) = c.compared(Function.Eq, a, b);
```

### Interrogating `T`

```volute
FieldOf (T: Type, name: Text) Type = reflect.part_of(T, reflect.index_of(T, name));

field [T: Type] (it: Rep(T), name: Text) Rep(FieldOf(T, name)) = rep(part_value(it.node, reflect.index_of(T, name)));

with [T: Type] (it: Rep(T), name: Text, value: Rep(FieldOf(T, name))) Rep(T) = ...;
```

Mistakes are caught while compiling: a wrong name gives `missing-field`, `Sums has no field inputs` (`wrong_field_test`, and L1's `std_reflect/04`); a field of the wrong type, `missing-implementation`, `no instance of Compare(Rep(f32), Rep(u32))` (`mixed_comparison_test`). Beside them: `part(it, index)`; `x[i]` by a host `usize` or a `Rep(u32)`, checked as a buffer's is; `array_of`, `replaced`, `joined` (as GLSL's `vec4(position, 1.0)`), `single`, `zero(T)`, and `select(condition, yes, no)`, which works out both.

Code also asks `T`: the number's name in `reflect.of(T)` (`Info.Number { name }`) picks a product's tiles, since `reflect.kind_of` tells a number from an array or a struct but not `f16` from `bf16`; `reflect.size_of(P)` checks that push constants fit 256 bytes; and a tile's shape is in its type, so a misfit product is a type error (checked: `expected Rep(Tile(f32, 8, 8, Accumulated)), found Rep(Tile(f32, 8, 16, Accumulated))`).

Generic code walks `T`'s layout on the host over `ty_of(T)` and gives back a `Rep(T)`. `mixed(a, b, t)` mixes each `f32` part and keeps the rest of `a` (S1b); `unpacked(words, at)` loads a `T` from a buffer of words at the offsets `std.reflect` gives (S1c, which has buffers): its numbers are `f32`s, `i32`s and `u32`s, a word each, and a `bool` or a `u64` stops the host. For `Particle = struct { position: Arr(f32, 3), weight: f32, id: u32 }`, `mixed` mixes the position as one vector and the weight, and keeps `id` (`values_test`); `unpacked` loads five words, each checked (`effects_test`). Such a walk cannot ask a class for each part: `named(part(it, index))` fails with `no instance of Named(type_part(T, index))` (checked), so v1's walks go by the layout's kind ([gap 15](#language-gaps)).

## Control flow

```volute
branch [T: Type, E: Type] (
  state: State,
  condition: Rep(bool),
  then: Fn (State) {E | Scope} After(T),
  otherwise: Fn (State) {E | Scope} After(T),
) {E} After(T) = ...;

# What a loop's body gives: the state and value after one step, and whether to step again.
Next (S: Type) = struct { state: State, next: Rep(S), again: Rep(bool) };

loop [S: Type, E: Type] (state: State, start: Rep(S), step: Fn (State, Rep(S)) {E | Scope} Next(S)) {E} After(S) = ...;
```

An arm starts from an `Op.Arm { side }` node of the condition and the state; a loop's body from `Op.Top` of the state and the start, its value from `Op.Carried`. A branch whose arms do nothing to the state gives back the state before it, and is a pure value; two such branches on one condition from one state share their arms' starts, which is sound, as the same invocations take them. A loop gives a state of its own, `Op.StateOf` of the loop, even where its body does nothing to the state. Two loops from one state are then two effects from it, which S2a's chain check refuses, so no two loops share a `Top` and a `Carried`, as two from one state and one start did in the sketches, whose loop gave back the state before it. `loop` is a do-while; a while loop is a `branch` around a `loop`. The loop's state is a struct read and written by name:

```volute
Strided = struct { index: u32, total: f32 };

summed = loop(
  state,
  with(with(zero(Strided), "index", field(it, "index")), "total", constant(the(f32, 0.0))),
  lambda (inside: State, s: Rep(Strided)) => Next(Strided) {
    state = inside,
    next = with(with(s, "index", field(s, "index") + 64), "total", field(s, "total") + input[field(s, "index")]),
    again = lt(field(s, "index") + 64, field(given, "count")),
  },
);
```

`effects_test` prints as text a kernel of this loop and a branch that stores, a branch that does nothing to the state, and an arm and a loop's body that read from the state their `Scope` holds. Nothing turns a `select` into a branch or back. A count the host knows unrolls by host recursion or `span.fold` (the à-trous taps, the workgroup sum's rounds); a count only the shader knows is a `loop`.

## Effects

```volute
State = struct { node: Value };

# What an effect or a region gives, and the state after it.
After (T: Type) = struct { state: State, value: Rep(T) };

store [T: Type] (state: State, to: Rep(Writable(T)), at: Rep(u32), value: Rep(T)) State = ...;

read [T: Type] (state: State, source: Rep(Writable(T)), at: Rep(u32)) After(T) = ...;
```

A shader's state is a chain from its entry through every effect, and the scheduler walks it, so effects run in its order. `after(state, value)` makes an `After`, and `nothing()`, one `Zero` node of `Empty`, is what a region that gives nothing gives. `read` reads at the checked place after the state, and gives what it read and, as the state after it, `Op.StateOf` the read; `store` is a branch on `at < count` whose first arm stores. Checked errors when the host builds: two effects from one state (`a state was used twice`), and an effect in an arm from a state outside it (`the effects of a region start from a state outside it`). A dropped state is silent until must-use types ([gap 10](#language-gaps)). Effects: stores, reads of a `Writable`, atomics; workgroup memory's making, puts, gets, atomics and barriers; tile loads and stores; ray-query operations and traced rays.

A derivative, a sample at the derivatives' level, a subgroup operation and a tile's multiply-add are pure but depend on which invocations run them, so each takes the state its region starts from, through the implicit `Scope`:

```volute
Scope = struct { here: State };

ddx (x: Rep(f32)) {Derivatives, s: Scope} Rep(f32) = rep(node(Op.Derivative { axis = 0 }, array.span([x.node, s.here.node]), ty_of(f32)));
```

`branch`, `loop` and each stage install a `Scope` of the state their region starts from, which a region inside another makes from the `Scope` it is given (L1's test `instances_and_search/03`; the sketches held a function, `here: Fn () State`, until L1 made that work, [gap 4](#language-gaps)). The scheduler works such an operation out in the region whose start it takes, before any branch or loop that uses it at any depth (checked: the workgroup sum's subgroup sums come before the branch that puts them; S3's `schedule_test`: a derivative taken where a fragment stage starts, which only a store in an arm uses, comes before the branch). A load from an `Address` takes no state: nothing in the dispatch writes that buffer, so it is placed in each region that uses it.

### Workgroup memory

An array's handle carries its phase, and only a barrier changes it:

```volute
Workgroup (T: Type, P: Type) = struct { items: Phantom(T), phase: Phantom(P) };

shared (state: State, T: Type, count: u32) {Workgroups} After(Workgroup(T, Writing)) = ...;
put [T: Type] (state: State, into: Rep(Workgroup(T, Writing)), at: Rep(u32), value: Rep(T)) After(Workgroup(T, Writing)) = ...;
get [T: Type] (state: State, source: Rep(Workgroup(T, Reading)), at: Rep(u32)) After(T) = ...;
added_to [M: Type] (state: State, into: Rep(M), at: Rep(u32), value: Rep(u32)) {Atomic(M)} After(u32) = ...;
synced [T: Type, P: Type] (state: State, it: Rep(Workgroup(T, P)), Q: Type) {Workgroups} After(Workgroup(T, Q)) = ...;
phased [T: Type, P: Type] (at: State, it: Rep(Workgroup(T, P)), Q: Type) Rep(Workgroup(T, Q)) = ...;
```

S4 built it. `shared` makes an array after a state, so two made are two. A put is a store's branch on `at < count`, and a get reads as a `Writable` is read, at `select(at < count, at, 0)`, giving zero past the end: their nodes are `Store` and `Read` of the array in place of an address. `added_to` adds a `u32` in one step that no other invocation comes between, and gives the number before, to an array being updated or to a `Writable(u32)`, which the whole dispatch sees: those are the instances of `Atomic(M)`. Past the end it adds zero at the first place and gives zero. `phased` gives a second array its phase at the same barrier, so two arrays pay one barrier (`phases_test`). A get before a barrier and a put to an array being read are type errors (`get_before_barrier_test`, `put_while_reading_test`), as is a product step that hands on a handle it read through without a barrier (checked in the sketches). Volute cannot stop code keeping an old handle, so the scheduler also walks phases over the steps it scheduled: a get of an array put to since its last barrier, a put to one read since, an atomic beside puts or gets, and a phase at a state that is not a barrier's are errors. It walks both arms of a branch from the uses before it, so arms that put and get are an error, and a loop's body twice, so a round that puts after the last one's gets is one; a handle names the array it was made as through phases, branches, selects and loops (`phases_test`: `a read of workgroup memory that was written since its last barrier`; `a put to workgroup memory that was read since its last barrier`). A barrier must be in workgroup-uniform control flow, and a subgroup or tile operation in subgroup-uniform flow; v1 leaves this to the author.

### Subgroups

```volute
subgroup_sum [T: Type] (x: Rep(T)) {Arith(T), Subgroups, Scope} Rep(T) = ...;
subgroup_scan [T: Type] (x: Rep(T)) {Arith(T), Subgroups, Scope} Rep(T) = ...;
broadcast [T: Type] (x: Rep(T), lane: u32) {Number(T), Subgroups, Scope} Rep(T) = ...;
ballot (condition: Rep(bool)) {Subgroups, Scope} Rep(Arr(u32, 4)) = ...;
```

S4 built them. The sum is over the subgroup's invocations, and the scan gives each the sum of those up to and including it. `broadcast` gives `x` of a lane the host names, below the subgroup size, and `ballot` where `condition` holds, lane `i` the bit `i % 32` of the word `i / 32`. Each takes the state its region starts from, as a derivative does, and is worked out there before any branch or loop that uses it. `invocations()` and `subgroup_size()` give the host the sizes of the workgroup and the subgroup. Vulkan does not promise which invocations make up a subgroup, so a kernel that places values by subgroup reads `Invocation`'s `subgroup` and `lane`, not `local_index` (`in_turn` in [A workgroup's sum](#a-workgroups-sum)).

## Stages and their interfaces

```volute
Workgroups = struct { size: Arr(u32, 2) };
Subgroups = struct { size: u32 };
Derivatives = struct {};
Compute = struct { impl workgroups: Workgroups, impl subgroups: Subgroups };
Fragment = struct { impl derivatives: Derivatives };

compute (R: Type, size: Arr(u32, 2), device: Subgroups, body: Fn (State, Rep(Invocation), Rep(R)) {Compute, Scope} State) Shader = ...;
vertex (P: Type, V: Type, body: Fn (Rep(Vertex), Rep(P)) {Scope} Placed(V)) Shader = ...;
fragment (P: Type, V: Type, formats: Span(Format), tested: bool, body: Fn (State, Rep(V), Rep(Pixel), Rep(P)) {Fragment, Scope} Shaded) Result(Shader, Text) = ...;
```

S2a built `compute`, with `Stage = enum { Compute { size: Arr(u32, 2) } }` and `Shader = struct { stage: Stage, results: Span(Value) }`, a compute stage's results being its last state. Its entry is `Op.Entry { stage = 0 }`; its invocation is `Op.Input { slot = 0 }` of the entry, as every input of a stage is ([Link](#link)), and its push constants `Op.Pushed`, which every stage is given. S4 gave `Stage.Compute` the `subgroups: Option(Subgroups)` it asks for and the `shared_bytes: u32` of its workgroup arrays, both worked out from its graph when `compute` builds it, which graph_vulkan checks against the device's `maxComputeSharedMemorySize` (32 KiB on lavapipe, 48 KiB on the 5090); `Workgroups` lost the `shared_bytes` that the sketches had. S3 built `vertex` and `fragment`, and the stages `Vertex { varyings: Span(usize) }` and `Fragment { formats: Span(Format), varyings: Span(usize) }`, whose `varyings` link fills. P2a added `tested: bool` to `fragment` and its stage: where it holds, a pixel is drawn only where it is nearer than the depth drawn there before, the greater nearer, and its depth is drawn there. A vertex stage's entry is `Op.Entry { stage = 1 }` and its vertex its input 0; its results are its position and its varyings. A fragment stage's entry is `Op.Entry { stage = 2 }`, its varyings its input 0 and its pixel its input 1; its results are its last state, `kept`, its depth or `nothing()`, and its outputs. `ddx` in compute is `no instance of Derivatives` while compiling (`ddx_in_compute_test`). Vertex shaders get no `Subgroups`: lavapipe offers subgroup operations only in fragment, compute, task and mesh shaders. These types guard against mistakes, not misuse: any module can install `Derivatives {}` (checked, from another package), so the writer rejects an op its stage cannot run ([Q17](#questions)).

**Subgroup size.** A kernel with subgroup or tile operations is built for the device's size, asks for it with `requiredSubgroupSize` and full subgroups, and so needs its X size a multiple of the size (VUID-VkPipelineShaderStageCreateInfo-pNext-02757) and at most the size times `maxComputeWorkgroupSubgroups` invocations (pNext-02756): 8 × 32 = 256 on lavapipe, 32 × 32 = 1024 on the 5090. Both numbers come from `VkPhysicalDeviceSubgroupSizeControlProperties` (K1). A kernel without them asks for no size. The stage derives which it is from its graph, where reading `Invocation`'s subgroup or lane counts as a subgroup operation, since it places values by subgroups of the size the kernel was built for. graph_vulkan's pipeline asks for that size with full subgroups, and refuses a size the device's compute stages cannot ask for, an X size not a whole number of subgroups, or more invocations than `maxComputeWorkgroupSubgroups` subgroups (S4; `workgroups_test`: `subgroups of 128, which a compute stage of the device cannot ask for`). Lavapipe 26.2.5 runs subgroups of 8 only, and the 5090 of 32 only.

**Names in scope.** A curly parameter puts its fields in scope (doc/language.md), so in code given `Compute` a bare `size` is the subgroup's, before any `size` of the module: V4's workgroup arrays of a module's `size`, meant to be 256, were of 32 on the 5090, and the module's number is `width`.

What a stage is given:

```volute
# Its place: as a number, on the 2-D grid of a batch, its workgroup (whose z
# counts a batch), its index in the workgroup, its subgroup and lane.
Invocation = struct {
  index: u32,
  global: Arr(u32, 2),
  group_index: u32,
  group: Arr(u32, 3),
  local_index: u32,
  subgroup: u32,
  lane: u32,
};

Vertex = struct { index: u32, instance: u32 };

Pixel = struct { position: Arr(f32, 4), primitive: u32, front: bool };
```

- **Push constants** `R` or `P`: a struct the host sends as `reflect.bytes_of(it)`, laid out by `std.reflect` on both sides; every step of a graph program is given `Given`.
- **`Invocation`**, in compute. A workgroup is 2-D; a dispatch has three dimensions, its z a batch, which H3's products use. Past 65535 workgroups along x, graph's kernels take a 2-D grid of workgroups, as graph_vulkan does now. `index` counts x, then y.
- **`Vertex`**: Vulkan's `VertexIndex`, which for a draw without indices starts at the draw's `firstVertex`, and `InstanceIndex`. The shader pulls its own attributes, so a pipeline has no vertex input state.
- **A fragment's** state, its `V`, and a `Pixel`: `FragCoord`, `PrimitiveId` and `FrontFacing`, each declared where it is read. A `sample`, whose reading would make the shader run per sample, waits for a drawing of several samples a pixel and `open` turning on `sampleRateShading`.

Compute gives its last state; a vertex shader `Placed(V)`; a fragment shader `Shaded`:

```volute
Placed (V: Type) = struct { position: Rep(Arr(f32, 4)), varyings: Rep(V) };

Shaded = struct { state: State, kept: Rep(bool), outputs: Span(Value), depth: Option(Rep(f32)) };
```

**Outputs by format.** Vulkan leaves a target undefined when an output's kind differs from its format's, so `fragment` checks each output when the host builds: all numbers of the format's kind (`f32` for SFLOAT, UNORM, SNORM; `u32` for UINT; `i32` for SINT), as many as its channels. A `Format` is `shader`'s, so that `graph`, which depends on `shader`, links no Vulkan: `Format = struct { name: Text, raw: i32, channels: usize, kind: Kind }`, `raw` its number in Vulkan, with `rgba32f`, `rg16_snorm`, `rg32_uint` and `rgba32_uint` (P2a) so far. Outputs for fewer or more targets than there are are an error too. Checked (`raster_test`): `output 0 is not 2 u32 numbers, as its target R32G32_UINT stores`.

**Fates are results.** Where `kept` does not hold, the writer demotes with `OpDemoteToHelperInvocation` after the last effect and the stores of the outputs, so derivatives stay right (checked: `raster_test`'s slopes beside demoted pixels); with `kept` constant true and no depth, nothing is written and early depth testing stays. An any-hit gives whether it accepts the candidate; where not, the writer writes `OpIgnoreIntersectionKHR`. `f16` varyings are not allowed (`storageInputOutput16` is false on both devices). Intersection and callable stages wait.

## Ray tracing that shares code

One set of shading functions serves three tracers: a walk of a BVH in compute, a ray query in compute or fragment, and a ray-tracing pipeline. They live in `bvh`, over its records (doc/renderer.md §5), in the module `bvh.tracers`; `shader` gives the stages and the operations of queries and pipelines.

```volute
# A ray meets what is more than `t_min` and less than `t_max` along it.
Ray = struct { origin: Arr(f32, 3), t_min: f32, direction: Arr(f32, 3), t_max: f32 };

# A hit at a + u (b − a) + v (c − a) of the scene's triangle `triangle`, `t` along
# the ray; or a miss, of the triangle `bvh.none`, at `t_max`.
Hit = struct { t: f32, u: f32, v: f32, triangle: u32 };
```

How a ray meets a triangle is the triangle's to say. `bvh`'s triangles carry `single_sided`, met only against its normal `(b − a) × (c − a)`, and `tested`, whose hits count only where `cut` does not hold: R5's polarity, which the host walks' `Cut` has. The host marks geometry once for all three tracers:

- the walk reads the flags in each triangle;
- an acceleration structure holds four instances, one for each pair of single- or double-sided and tested or not, each of one geometry, so a primitive's index counts within its group, and the scene's index is a table's entry at the instance's custom index (24 bits: a scene of more than 2^24 triangles is an error) plus the primitive's index;
- the double-sided instances disable facing culling, only the tested geometry is not `OPAQUE`, and every ray is traced with `CullBackFacingTriangles`.

Vulkan's facing is already glTF's: its Ray Traversal chapter makes a ray meet a triangle's front where it travels against `(b − a) × (c − a)`, exactly R5's `single_sided`, so no instance sets `FLIP_FACING`. `queries_test` checks it with a single-sided triangle from both sides, as `hits_test` checks the raster's `front_face`. So `cut` runs only on tested triangles, in every tracer. Whether any hit will do is the shading's `any`: the walk stops at the first hit that counts, and queries and pipelines trace with `TerminateOnFirstHit`.

```volute
Shading (P: Type) = struct {
  any: bool,
  # Whether a hit on a tested triangle does not count.
  cut: Fn (hit: Rep(Hit), ray: Rep(Ray), sent: Rep(P)) {Sampling, Scope} Rep(bool),
  hit: Fn (hit: Rep(Hit), ray: Rep(Ray), sent: Rep(P)) {Sampling, Scope} Rep(P),
  missed: Fn (ray: Rep(Ray), sent: Rep(P)) {Scope} Rep(P),
};

Tracer (P: Type) = struct { traced: Fn (state: State, ray: Rep(Ray), sent: Rep(P)) {Scope} After(P) };

trace [P: Type] (state: State, ray: Rep(Ray), sent: Rep(P)) {t: Tracer(P), Scope} After(P) = t.traced(state, ray, sent);

Sampling = struct { sampled: Fn (texture: Rep(u32), uv: Rep(Arr(f32, 2))) {Scope} Rep(Arr(f32, 4)) };

# glTF keeps a point whose alpha, the base color's times its factor's, is at least the cutoff.
opaque_at (material: Rep(Material), uv: Rep(Arr(f32, 2))) {s: Sampling, Scope} Rep(bool) = (
  alpha = s.sampled(field(material, "textures")[0], uv)[3] * field(material, "base_color")[3];
  !lt(alpha, field(material, "cutoff"))
);
```

B1 built `Shading`, `Tracer`, `trace` and `Sampling` in `bvh.tracers` as written here; `opaque_at` is the renderer's, which has `Material`. Each function is given the payload `sent`, so a ray cone or a random state travels with the ray. Code that traces asks for a `Tracer` for each payload and does not know how tracing is done. A fragment shader samples by derivatives; everywhere else samples at a given level, so each stage installs its `Sampling`. `opaque_at` is the alpha test in the card raster, an any-hit, a query's candidate loop and the walk: a cut is `!opaque_at(...)`, as P3b's `cards`, the walk's cutout in the renderer's frame, is. Checked (in the sketch's records): the fragment shader samples by derivatives, pinned to its entry, and the any-hit and the walk at level 0.

- **Walk** (B1, built). `with_walk(nodes, shading, action)` walks the tree in a compute shader ([the walk](#a-bvh-walk-with-an-alpha-test)). It installs level-0 `Sampling` for the functions it calls, since its loops are not uniform; inside, this shadows a fragment shader's own. `bvh.walk` makes it a pass of a program: `closest` and `occluded` trace each ray of a value through a tree of values, with a `Cutout` (doc/renderer.md §5.4). The tree is one level: glTF's hierarchy is flattened to world-space triangles at load ([Q18](#questions)).
- **Query** (S5). `with_queries(scene, shading, action)`: while `proceed` holds, a branch confirms the candidate where `cut` does not hold; then the committed hit gives `hit` or `missed`. Each query operation takes and gives the state. It installs level-0 `Sampling` too. Checked: 92 nodes for a color ray and a shadow ray in compute.
- **Pipeline** (S6). In ray generation, `traced_in` installs a `Tracer(P)` for its action and adds a ray kind: a miss, a closest-hit and an any-hit built from a `Shading`, the any-hit accepting where `cut` does not hold. Kinds nest, one per payload:

  ```volute
  RayKind = struct { miss: Shader, closest: Shader, any: Shader };
  Kinds = struct { kinds: Span(RayKind) };
  Traced (A: Type) = struct { value: A, kinds: Kinds };

  traced_in [P: Type, A: Type, E: Type] (
    scene: Rep(Scene),
    kinds: Kinds,
    shading: Shading(P),
    action: Fn (Kinds) {E | Tracer(P) | Scope} Traced(A),
  ) {E, Tracing, Scope} Traced(A) = ...;
  ```

  A trace of kind `k` passes SBT offset `k`, stride 0 and miss index `k`, and `TerminateOnFirstHit` where its shading has `any`. Every instance has SBT offset 0. The table is the ray generation shader, the misses in kind order, then a hit group per kind. Only ray generation traces, so `maxPipelineRayRecursionDepth` is 1, and a path's bounces are a `loop`. Checked: two kinds; kind 0's any-hit is 12 nodes, its miss 1.

`P` comes from the `Shading(P)` argument, never from an action's implicits: L1 reports a row that splits two ways only where the action writes its implicits ([gap 5](#language-gaps)).

## Specialization when the host runs

**Targets by format.** The renderer's raster writes one target, a `Hit` as four `u32`s (doc/renderer.md §4.2, and §10 on this departure from the user's G-buffer). A G-buffer of several targets is the sketches' example, which S3 built as its test of outputs by format (`raster_test`):

```volute
Target = struct { format: Format, written: Fn (it: Surface) Value };

targets = array.span([
  Target { format = rgba32f, written = lambda (it: Surface) => joined(it.position, single(it.depth)).node },
  Target { format = rg16_snorm, written = lambda (it: Surface) => octahedral(it.normal).node },
  Target { format = rgba32f, written = lambda (it: Surface) => joined(it.uv, it.slope).node },
  Target { format = rg32_uint, written = lambda (it: Surface) => array_of(2, array.span([it.primitive + 1, it.draw + 1])).node },
]);
```

In `raster_test` a `raster.Target` is a format and the offset its image is copied to in the buffer filled, and the fragment stage gives the outputs in the targets' order. Checked: the outputs hold 4, 2, 4 and 2 numbers, the last `u32`s.

**Vertex attributes.** The sketch decoded each encoding KHR_mesh_quantization allows (checked: four attributes in eight loads). The renderer needs none: `gltf` gives `f32`s and refuses that extension.

**Material features.** `kept = if (features.masked) opaque_at(material, uv) else constant(true)`: an opaque material has no sample and no demote; a masked one a comparison and one sample (checked). The renderer's opaque pipeline is built with `masked` false, its card pipeline with it true.

**Products from the device's cooperative-matrix shapes.** The device lists `Shape`s (m, n, k, input kind, sum kind). The kernel takes the largest on the package's menu that the device offers for `T` with `f32` sums, else the plain kernel:

```volute
matmul (T: Type, shapes: Span(Shape), device: Subgroups) Shader =
  if (offered(shapes, T, 16, 16, 16))
    cooperative_matmul(T, 16, 16, 16, device)
  else if (offered(shapes, T, 8, 8, 8))
    cooperative_matmul(T, 8, 8, 8, device)
  else
    plain_matmul(T, device);
```

A shape is in the tile's type, so each is a copy of the kernel by name. The menu: 16×16×16, 16×8×16, 16×8×8 (NVIDIA), 8×8×8 (lavapipe), 8×8×16, 8×16×16 (Intel). Neither device has `f32` tiles; NVIDIA has `bf16` only at 16×16×16, lavapipe none. Checked in the sketch's form (a `u16` standing in for `f16`).

**Subgroup size** sets the workgroup sum's rounds (checked: three subgroup sums and two barriers in subgroups of 8, two and one in 32; `workgroups_test` runs it in subgroups of 8 on lavapipe and 32 on the 5090).

**SVGF's spacing** is a constant of each à-trous level's kernel, its 25 taps unrolled; the renderer writes the levels as graph values (doc/renderer.md §4.6).

**The cost.** Building every sketch kernel took 137 ms unoptimized; the largest sketch, a hand-written à-trous step, is 2,460 nodes. Pipelines cost the driver far more, so graph_vulkan caches them in `Pipelines` (S2c), a `Map` keyed by a pipeline's stages, each a `Shader`: its results as `Value`s and its `Stage`, the facts its pipeline must know, so far a compute stage's local size and the subgroup size it asks for (S4), a fragment stage's target formats (S3) and whether its pixels are tested against a depth (P2a); a drawing's topology is a triangle list, its targets are not blended, it has one sample a pixel, and it takes its cull mode as it draws (P2a), so one pipeline draws faces of both sides. A `Shader` is equal to one that works out the same values in the same stage, and the stages' hash mixes each one's stage's with its results' own. `Pipelines` holds the one pipeline layout and the texture set layout, keeps each module's words for tests (`graph_vulkan.modules`), evicts nothing, and is passed along: `dispatch` and `bind` give it back with any pipeline they made, a compile passes it through (V1), and frames never do.

## Lowering

Four passes, one question each, each reading only the tree before it:

1. **Staging** builds the graph, folds and shares, makes each access its checked form, derives whether a kernel uses subgroups, and checks outputs against formats.
2. **Link** asks what each stage of a pipeline takes from the others.
3. **Schedule** asks where and in what order each value is worked out, and gives each region's steps in order.
4. **Write** asks what words say that.

graph_vulkan then checks the device's limits as it makes a pipeline: 256 bytes of push constants, local size with the subgroup rules, workgroup memory, eight color attachments. Every walk keeps a map of what it has seen.

S2c built these checks for compute. `pipelines(gpu)` makes the layout where the device has 256 bytes of push constants, 4096 samplers and sampled images in a stage and in a set, and keeps f32's signed zeros, infinities and NaN. A pipeline is made where the device allows its workgroup's size along each axis and its invocations. `dispatch(gpu, pipelines, commands, it, pushed, groups)` records a dispatch of at most 256 bytes of push constants in no more workgroups than the device allows, and gives back the cache. Each error names the limit and both numbers, such as `260 bytes of push constants, past the 256 of the pipeline layout` (`compute_test`). S4 added the subgroup rules and workgroup memory, each named as the others are: `4194304 bytes of workgroup memory, past the 32768 of the maxComputeSharedMemorySize` on lavapipe (`workgroups_test`). S3 split `bind(gpu, pipelines, commands, stages, pushed)` out of `dispatch`, which `raster` calls for its vertex and fragment stage: it checks the push constants, makes the pipeline of the stages on a miss, where a fragment stage's targets are checked against `maxColorAttachments`, binds it and pushes the constants.

### Link

Every input of a stage takes that stage's entry. Push constants and a launch's id and size are every stage's. A varying the fragment shader never reads is not written; the rest get locations in `V`'s field order, integers flat. A ray-tracing stage may use constants, push constants, the launch's id and size and pure values of them (such as a load from an `Address` the push constants give), which link works out again in that stage; a value needing another stage's inputs or effects is an error, and travels in the payload instead. Compute links alone: its stage is its pipeline.

S3 built `shader.link.linked(stages)`, which graph_vulkan calls on a pipeline's stages when it makes the pipeline. Of a vertex and a fragment stage, it walks what the fragment stage gives to the leaves of `V` it reads, a number of a vector reading its vector, and gives both stages those leaves in order as their `varyings`, each at the location of its place among them (checked, `raster_test`: of `{ position: Arr(f32, 3), unread: f32, normal: Arr(f32, 3), uv: Arr(f32, 2), first: u32 }`, the leaves 0 2 3 4). A value that a fragment stage uses from its vertex stage takes the vertex stage's entry, which the schedule finds outside the fragment stage: `a state that a region starts from is used outside it` (`schedule_test`).

### Schedule

What a region needs is worked out in it, after what it is made of. Arithmetic a loop needs that does not depend on its state goes before the loop, and arithmetic both arms need before the branch; a load is never hoisted so, and runs only where used, nor is what is made of one. An operation that takes a region's start goes in that region before any branch or loop using it. Effects follow the chain; the scheduler checks the chain and the phases, and graph_vulkan the bytes of workgroup arrays that the stage sums against the device's (32 KiB lavapipe, 48 KiB NVIDIA). Checked: `scale * 0.5` before the loop, the load in it; the product's ninety instructions of address arithmetic before its loop.

S2a built `shader.schedule`: `scheduled(shader) Result(Scheduled, Text)`, where `Scheduled = struct { stage: Stage, steps: Span(Step), results: Span(Value) }` and a `Step` is `Plain { value }`, or `If { value, then, otherwise }` and `Repeat { value, body }` with the steps of a branch's arms or a loop's body. A region's values come each after what it is made of, its effects in the order of their chain; what the region works out anyway and an arm uses comes before the branch. Each region is scheduled from what is worked out before it and its own starts, so a value made of a start that two branches on one condition share is worked out in every arm that uses it, and a value one arm worked out is worked out again in the other. A branch is placed where its value is used, as a load is. S3 added the rule for an operation that takes a region's start, the first being a derivative: it is worked out in that region, with what it is made of, before any branch or loop that uses it at any depth; and `Scheduled` holds the stage's results, which the writer stores. The chain check is S2a's, and the phases' S4's: a walk of the steps once scheduled, which a subgroup operation, taking its region's start as a derivative does, needed no new rule for. `schedule_test` prints the sums kernel, a branch whose arms share arithmetic, two branches on one condition from one state, and the chain's two errors: a loop and a store from one state, `a state was used twice`; and a store in an arm from the state before the branch, `the effects of a region start from a state outside it`; and S3's derivative before the branch whose one arm uses it, and a fragment stage using a vertex stage's input.

### Write

- `shader.spirv.written` gives a scheduled stage's words: SPIR-V 1.6, `PhysicalStorageBuffer64` addressing and the Vulkan memory model in every module. Capabilities and extensions follow from the types and instructions: `Shader`, `VulkanMemoryModel`, `PhysicalStorageBufferAddresses` and `SignedZeroInfNanPreserve` always, `Int64` where a `u64` is, `GroupNonUniform` where `Invocation`'s subgroup or lane is read, `GroupNonUniformArithmetic` for a subgroup sum or scan, `GroupNonUniformBallot` for a broadcast or a ballot, and `VulkanMemoryModelDeviceScope` for an atomic in a buffer; an op its stage cannot run is an error found in the same table.
- **Types** are declared once: only leaves, numbers and vectors, which have no layout, are declared, and memory is reached a leaf at a time. The push constants are a block of the leaves of `R`, each at the offset `std.reflect` gives; a leaf in a buffer is loaded or stored through a pointer to it at its byte address. So no type is both laid out and plain, which a Function, Private or Workgroup variable would refuse (checked, SPIRV-Tools 1.4.363: one declaration in both gives `VUID-StandaloneSpirv-None-10684`), and no `OpCopyLogical` is needed. `Empty` is left out; `Unstaged`, and a `bool` that crosses to the host, are errors. `f16` is `OpTypeFloat 16`; `bf16` is `OpTypeFloat 16` with `BFloat16KHR`, only in tiles, elementwise a 16-bit integer widened by a shift. `Tile` is `OpTypeCooperativeMatrixKHR` (4456), Subgroup scope, use 0, 1 or 2; loads, stores, multiply-adds 4457, 4458, 4459.
- **Values.** A struct or array is its leaves as SSA values, so a branch's value and a loop's state are an `OpPhi` per leaf; a loop's next state is copied in its continue block, which goes round again while `again` holds. `Invocation`'s fields and the push constants are read where a part of them is used, so a built-in no code reads is not declared. An array indexed at a staged place is kept in a Function variable of each leaf of its elements, stored where it is indexed; a vector's element is extracted in place.
- **Workgroup arrays.** An array is a Workgroup variable of an array of each leaf of its element, in the entry point's interface, of the same undecorated array type as a Function variable's. Its handle resolves to those variables through a phase, a branch, a select or a loop, never an `OpPhi` (checked in the sketches: that needs `VariablePointers`), so a loop that carries an array carries the one it starts with; one of two arrays as one value is an error (`phases_test`: `one of two workgroup arrays as one value`).
- **Subgroups.** A sum or a scan is `OpGroupNonUniformFAdd` 350 or `OpGroupNonUniformIAdd` 349 at Subgroup scope, `Reduce` or `InclusiveScan`; a broadcast `OpGroupNonUniformBroadcast` 337 of a constant lane; a ballot `OpGroupNonUniformBallot` 339.
- **Exact arithmetic.** Every `OpFAdd`, `OpFSub` and `OpFMul`, and `OpVectorTimesScalar` and `OpDot`, is decorated `NoContraction` (42), and every module declares the execution mode `SignedZeroInfNanPreserve` (4461, capability 4466) for 32-bit floats, so drivers fuse nothing and keep NaN, infinities and the sign of zero, which the table's defined cases need. `pipelines` refuses a device without `shaderSignedZeroInfNanPreserveFloat32` (`VkPhysicalDeviceFloatControlsProperties`, K1); lavapipe 26.2.5 and the 5090 have it. Vulkan rounds +, − and × correctly, so they agree with the host bit for bit, except at denormals: neither device offers `shaderDenormPreserveFloat32`, so a denormal operand or result may be flushed, and exact tests keep their numbers out of that range.
- The entry point lists every global. Control flow is structured.
- An address is a `PhysicalStorageBuffer` pointer by `OpConvertUToPtr` of a `u64` (`Int64`); every access carries `Aligned`, a leaf aligned as its numbers are, as scalar block layout lays it out.
- **Memory model.** Loads and stores of memory other invocations of the dispatch use carry `NonPrivatePointer`: workgroup puts and gets, tile loads from it, and every read and store of a buffer the stage writes, as the LBVH refit's slots are (B2). A workgroup barrier is `OpControlBarrier`, Workgroup scope, semantics `0x6108`. An atomic, `OpAtomicIAdd` 234, is relaxed at Workgroup scope in workgroup memory, which the barriers around it order; in a buffer it is at Device scope with semantics `0x6048`, which needs `vulkanMemoryModelDeviceScope`. A store only a later dispatch reads needs neither. spirv-val checks none of this.
- Every index into the texture array that is not a constant is `NonUniform`. `PrimitiveId` in a fragment shader needs `Geometry` and `geometryShader`.
- **Textures** (V2). The set is a `UniformConstant` variable at set 0, binding 0: an array of `texture_count` sampled images, each a 2-D image of floats whose format the shader does not name. A sample reaches its texture by `OpAccessChain` and `OpLoad`; an index that is not a constant decorates both `NonUniform` and asks for `ShaderNonUniform` and `SampledImageArrayNonUniformIndexing`, core in SPIR-V 1.6. A sample at a level is `OpImageSampleExplicitLod` with `Lod`; one by derivatives is `OpImageSampleImplicitLod`, which in another stage, as a forged `Derivatives` makes one, is `only a fragment stage has derivatives` (checked, `textures_test`).
- **Vertex and fragment stages** (S3). A vertex stage is execution model 0, reads `VertexIndex` and `InstanceIndex` and stores its position in `Position`, and each varying link keeps in an `Output` at its location. A fragment stage is model 4, `OriginUpperLeft`, with `DepthReplacing` where it gives a depth; it reads `FragCoord`, `PrimitiveId` and `FrontFacing`, and each varying from an `Input` at its location; an `Input` of integers is `Flat`, `PrimitiveId` too. After the last step, output `i` is stored at location `i`, then the depth in `FragDepth`, then the pixel is demoted where `kept` does not hold. A `bool` varying is an error (`a bool crosses between stages: make it a u32`). A derivative is `OpDPdx` or `OpDPdy`; in another stage, as a forged `Derivatives` makes one, it is an error (checked, `raster_test`: `only a fragment stage has derivatives`).

The writer is a visitor in dependency-injection style.

### The table of functions

`shader` owns the functions of numbers: each has its SPIR-V and its host evaluation, which the smart constructors, `shader.evaluated` and `graph.cpu` use. graph keeps the slopes. The table is the module `shader.functions` (S1a), beside the nodes' `shader.nodes`: `Function`, `name_of`, and `worked_out(f, inputs)`, the host evaluation, over `Known`, a value worked out on the host: a number of its kind as the bits that kind is (an `f32`'s or an `i32`'s 32, a `bool`'s 0 or 1), or the parts of a vector, an array or a struct. A function but `Select`, `Dot`, `Cross`, `Normalize` and `Length` works on each number of a vector, a number beside a vector standing for itself in each place, so a vector times a number is `Mul`. `Select` holds `yes`, `no` and the condition, the order graph's slopes take (doc/renderer.md §3.1). `u64` is an address's kind, which no function takes.

| Group | Functions | Kinds | SPIR-V (opcode, or GLSL.std.450 number) |
| --- | --- | --- | --- |
| Arithmetic | `Add Sub Mul Div Neg` | all | `OpFAdd` 129, `OpFSub` 131, `OpFMul` 133, `OpFDiv` 136, `OpFNegate` 127; `OpIAdd` 128, `OpISub` 130, `OpIMul` 132, `OpUDiv` 134, `OpSDiv` 135, `OpSNegate` 126 |
| Remainder | `Rem` | i32, u32 | `OpUMod` 137; for i32 `a − (a / b) × b` by `OpSDiv`, since the 5090's `OpSRem` 138 takes a negative divisor as unsigned |
| Order | `Min Max Abs` | all | floats: a comparison and `OpSelect` 169; `UMin` 38, `SMin` 39, `UMax` 41, `SMax` 42; `FAbs` 4, `SAbs` 5 |
| Of floats | `Floor Sqrt Exp Log Sin Cos Tanh Pow` | floats | `Floor` 8, `Sqrt` 31, `Exp` 27, `Log` 28, `Sin` 13, `Cos` 14, `Tanh` 21, `Pow` 26 |
| Comparison | `Lt Le Gt Ge Eq Ne`, giving a `bool` | all | `OpFOrd*` 180–190 (`Ne` is `OpFUnordNotEqual` 183), `OpIEqual` 170 to `OpSLessThanEqual` 179 |
| Choice | `Select` | any one type; a `bool` condition | `OpSelect` 169 |
| Bits | `And Or Xor Not Shl Shr LeadingZeros` | i32, u32; `And Or Xor Not` also bool | 199, 197, 198, 200, 196, 194 (u32) and 195 (i32); `FindUMsb` 75; `OpLogicalAnd` 167, `OpLogicalOr` 166, `OpLogicalNotEqual` 165, `OpLogicalNot` 168 |
| Conversion | `Convert { to }` | any to any; to `bool`, whether a number is not 0 (a NaN is not) | `OpConvertFToU` 109, `OpConvertFToS` 110 after a clamp, 111, 112, `OpFConvert` 115; i32 and u32 by `OpBitcast` |
| Reinterpretation | `Bitcast { to }` | kinds of one size | `OpBitcast` 124 |
| Vectors | `Dot Cross Normalize Length`, vector times number | f32 vectors | `OpDot` 148, `Cross` 68, `Normalize` 69, `Length` 66; `OpVectorTimesScalar` 142 |

Where GPUs leave a result undefined it is defined once, and the host and the writer both give it: an integer divided by 0, and its remainder, are 0, and the i32 `MIN / −1` is `MIN`, the writer guarding the divisor with selects and the host evaluation guarding it before Volute's `/` and `%`, which trap there (doc/language.md); shift counts are taken `& 31`; a float converts to an integer truncating and saturating, NaN to 0; `LeadingZeros(0)` is 32; float `Min` and `Max` are `std.math`'s, a comparison and a select, giving the first of two equal numbers or where either is NaN, so `min(−0, 0)` is −0 and `max(1, NaN)` is 1; an `f32`'s `Abs` clears its sign, so `abs(−0)` is 0, and an `i32`'s keeps `MIN`, as a `u32`'s `Neg` wraps. `functions_test` checks each function against Volute's operators where Volute defines it, and these cases against the values stated here; `compute_test` checks them on the device against values worked out by hand. Division, square roots and transcendentals keep Vulkan's precision (doc/renderer.md §8.1).

### Functions

Every Volute function staging code calls runs on the host and inlines its nodes: one `OpFunction`, no `OpFunctionCall`. A function called at two sites with other arguments is written twice; the cost is size, not speed. A staged `called(f)` (RVSDG's lambda node) waits until compile time shows the need. By construction there is no recursion (nodes are made from nodes that exist) and no unbounded allocation; a `loop` whose `again` always holds still runs until the device is lost.

## Resources

**Buffers by device address.**

```volute
# A buffer the stage reads and does not write, and how many `T`s it has.
Address (T: Type) = struct { raw: u64, count: u32, of: Phantom(T) };

# A buffer the stage writes.
Writable (T: Type) = struct { raw: u64, count: u32, of: Phantom(T) };
```

Addresses because lavapipe caps a storage-buffer descriptor at 128 MiB, and so no descriptor sets of buffers are updated. An address takes 16 bytes of push constants. The bindings hold what a command buffer names until the queue is done with it, but cannot see an address, so whoever records a dispatch holds the buffers it reaches until it is done: a buffer dropped earlier is freed under the running shader (found by S2b's test of its kernels on the device, now `compute_test`, which read freed memory on lavapipe and the 5090 alike until it held them). A load from an `Address` assumes nothing in the dispatch writes it; a `Writable` is read with `read` and the state (`writable_without_state_test`: indexing one without it is `missing-implementation`, `no instance of Index(Rep(Writable(f32)), Rep(u32), _)`). `writable(it)` is the buffer of an `Address` as one the stage writes, as a step's words are; `as_records(T, words)` views words as records, each the words of a `T` (B1, whose walk reads a tree's slots and triangles and the rays so).

Every access is checked, always, by the function that makes it: a load reads at `select(at < count, at, 0)` and a select gives zero outside; a store is a branch on `at < count`; workgroup and local arrays alike; an atomic past the end adds zero at the first place and gives zero; a tile load or store as a whole; an image fetch clamps its coordinates, a texture index to 4095; an empty buffer has one element, so a read at 0 is in it. The sketches read at `min(at, count − 1)`, which for a count of 0 is `at` itself; reading at 0 takes as many nodes, since one comparison serves both selects (`effects_test`, and `values_test` for a local array). Lavapipe corrupts its process on an out-of-bounds store, and a check that can always be made is not a switch. Kernels use it: a number past a value's end loads as zero, so a sum's last workgroup needs no test. The count is the value's own, also when pooling shares its memory (doc/renderer.md §3.7).

**Textures.** One set layout: one binding of 4096 combined image samplers, for every stage. A texture is its index, a `u32`: `sampled_at(texture, uv, level)` is its texel at `uv` at a level, in any stage, and `sampled(texture, uv)` at the level that how `uv` changes between pixels gives, which asks for `Derivatives` and takes its region's start, as `ddx` does (V2). Each gives an `Arr(f32, 4)` and clamps the index to `texture_count − 1`, 4095; the set holds white past the scene's textures. A sample at a level is scheduled as a load is, only where it is used. The scene owns its set: its textures first, white after them, so every element is written and no descriptor-indexing flag is needed but non-uniform indexing; samplers per pair of wrap modes; written at load and dropped after the last frame reading it. Passes and drawings that sample bind it, through `graph_vulkan.sampling`; kernels bind nothing. Storage images wait. An acceleration structure is `Scene = struct { address: u64 }`, from `vkGetAccelerationStructureDeviceAddressKHR` (S5), made one by `OpConvertUToAccelerationStructureKHR`.

**One pipeline layout**: the texture set's layout plus 256 bytes of push constants. **What changes each frame** is a param of the graph program, copied into its buffer each frame (doc/renderer.md §3.8), so no shader knows how many frames are in flight.

**The vulkan package** gains doc/renderer.md §3.13's entries: R1's, as built; K1's demote, subgroup size control (features and properties), float controls properties, required subgroup size, ray query and the ray-tracing extensions; S5's acceleration structure address. Features are per-feature structs, as R1 built them: the spec forbids chaining them with `VkPhysicalDeviceVulkan11Features` and kin (VUID-VkDeviceCreateInfo-pNext-02830, pNext-06532).

## Debugging and checking

- **Text.** `shown` gives a line per node, each after what it is made of: `%2 = add(%0, %1)`, an input with its type (`%0 = input 0: f32`), a constant by its kind (`%1 = f32 2`). `shown_ty` gives a layout and `shown_known` a host value. `schedule.shown` prints a schedule as regions: a branch or loop's line names only what it takes from its region, and under it, indented, each region's starts, its steps, and `gives` with what it gives.
- **`spirv_check(words: Span(u32)) Result(unit, Text)`**, the one extern of the test-only `packages/spirv_check` over `spirv_tools` 2026.3 from the BCR, runs `spvValidateWithOptions` with scalar block layout for Vulkan 1.3 and gives what it finds wrong. shader's tests check what the writer gives. A test that runs shaders through graph_vulkan checks every module of its `Pipelines` through `graph_vulkan.modules`, as `compute_test` and graph_vulkan's tests do, since graph_vulkan builds them inside `dispatch`, and from V1 inside `compile`, and does not link SPIRV-Tools. Its tests are tagged as GPU tests are, so only CI's x86_64 Linux runner builds SPIRV-Tools (C1).
- **Validation layers.** C1 runs every GPU test under Ubuntu's 1.3.275 layer, with its checks of synchronization; any message fails, since `volute_test` wants exact stdout and empty stderr. A message about what is not wrong is muted by its VUID (doc/renderer.md §10.24). Errors only NVIDIA's 32-wide subgroups show are found by hand on the 5090.
- **GPU tests** are tagged `["manual", "gpu"]` and found by `bazelisk query` (C1). One that needs ray tracing, as S5's and S6's do, is also tagged `rays`, which CI runs only where `vulkaninfo` lists the extensions (doc/renderer.md §10.34).
- **Error tests.** A mistake found while compiling is tested by `volute_error_test` (L1), which compiles a program when the test runs and passes where the compiler stops with the error it names, such as `missing-field` or `missing-implementation`. `volute_test` cannot: a program that does not compile fails the build.
- **graph's elements.** `graph.cpu` takes a step's element once through `shader.ordered`, each node after what it is made of, and at each place works the nodes out in that order with `shader.evaluated`, one number per node, so a node used twice is worked out once at a place, as on a GPU. `ordered(roots)` gives an `Order`: the nodes, where each one's inputs are among them, and where the roots are. `evaluated(order, given)` gives a `Known` for each root, working out a constant and a function by the table and any other node, such as an input or a place, by `given`, which is given the node and what its inputs were worked out to, as a gather's places (G3b).
- **Host-tested math.** `Real(N, B)`, a class over a number type with instances for `f32` and `Rep(f32)`, would run math on the host and stage it alike (the workloads sketch's BRDF did). It is kept for shader-only math; the renderer's BRDF and SVGF are graph values, which run on the host through `graph.cpu`.
- No interpreter of whole shaders; GPU tests compare with host results. Errors name no source location yet ([gap 9](#language-gaps)).

| Mistake | Found | Message |
| --- | --- | --- |
| a field `T` does not have | compile | `missing-field` |
| operands of two types | compile | `no instance of Compare(Rep(f32), Rep(u32))` |
| an operation the stage cannot do | compile | `no instance of Derivatives` (`ddx_in_compute_test`) |
| a `Writable` indexed without the state | compile | `no instance of Index(...)` |
| a get before a barrier, a put to an array being read | compile | `expected Rep(Workgroup(u32, Reading)), found Rep(Workgroup(u32, Writing))` (`get_before_barrier_test`, `put_while_reading_test`) |
| tiles whose shapes do not fit | compile | `expected Rep(Tile(f32, 8, 8, Accumulated)), found ...` |
| an output its target cannot store | host build: the stage | `output 0 is not 2 u32 numbers, ...` |
| a value one stage uses from another | host build: schedule | `a state that a region starts from is used outside it` |
| two effects from one state; an effect from outside its region | host build: schedule | `a state was used twice`; `the effects of a region start from a state outside it` |
| a stale workgroup handle; a phase at a state not a barrier's | host build: schedule | `a read of workgroup memory that was written since its last barrier`; `a phase at a state that is not a barrier's` (`phases_test`) |
| a part with no layout; one of two workgroup arrays as one value; an op its stage cannot run; a `bool` varying | host build: write | `only a fragment stage has derivatives` |
| push constants, local size, workgroup memory, subgroups or attachments over the device's; a device without float controls | host build: graph_vulkan | `260 bytes of push constants, past the 256 of the pipeline layout` |
| what the writer gets wrong | test: `spirv_check`, the layer | |

## Kernels

The code is the sketches' (`final/kernels.volute`, `revise/kernels2.volute`), comments cut; where a later decision changed it, it says so. Names not shown: `rep`, `node`, `binary`, `applied`, `part_value`, `nothing()` (a region giving none), `guarded(c, x)` (`select(c, x, zero(T))`), `invocations()`, `subgroup_size()`, and `from_bits`, `as_f32`, `as_word`, `abs`, `exp`, `sqrt`, `min`, `max`, `dot`, `cross`, `normalized`, `length`, `rgb`.

### A fused map, as graph's steps are

Every step, kernel or pass, is given the same push constants: the address of the program's table of buffers, written once at compile, and 60 words of slots (doc/renderer.md §3.5).

```volute
# Word 0 is the slot of the buffer filled, word 1 the number of places, and
# the words from 2 on the slots of the inputs.
Given = struct { table: Address(Address(u32)), words: Arr(u32, 60) };

# Where a view's first number is, and how far apart its numbers are along each
# axis of the grid. A pitch of 0 repeats a number along it.
View = struct { offset: u32, pitch: Span(u32) };

mapped (element: Value, loads: Span(View), grid: Span(u32), device: Subgroups) Shader = compute(
  Given,
  [the(u32, 64), 1],
  device,
  lambda (state: State, it: Rep(Invocation), given: Rep(Given)) => (
    place = field(it, "index");
    indices = indices_of(place, grid);
    loaded = span.build(span.len(loads), lambda (i: usize) => input(given, i)[word_of(loads[i], indices)].node);
    stored = branch(
      state,
      lt(place, stride_of(grid, 0) * grid[0]),
      lambda (inside: State) => after(store(inside, filled(given), place, as_word(rep(substituted(element, loaded)))), nothing()),
      lambda (outside: State) => after(outside, nothing()),
    );
    stored.state
  ),
);

input (given: Rep(Given), i: usize) Rep(Address(u32)) = field(given, "table")[field(given, "words")[2 + i]];

filled (given: Rep(Given)) Rep(Writable(u32)) = writable(field(given, "table")[field(given, "words")[0]]);

word_of (view: View, indices: Span(Rep(u32))) Rep(u32) = span.fold(
  span.build(span.len(indices), lambda (axis: usize) => indices[axis] * view.pitch[axis]),
  constant(view.offset),
  lambda (so_far: Rep(u32), it: Rep(u32)) => so_far + it,
);
```

`substituted` rebuilds the element with each `Input` replaced by its load. Checked, in the sketch's form with constant buffer indexes: for `max(a * x + b, 0)` on a 4 × 3 grid, a pitch of 0 folds each repeated axis away. `graph_vulkan.kernels` builds graph's kernels so (G1a), from the step's element, a value of `shader` since G1b, which `substituted` makes again with each input the number of its kind whose bits are its load's word, and each `Place { axis }` where the invocation's place is along that axis (G2; G1a read graph's `Expr` as such a value): slots from push words, so steps differing only in buffers share a pipeline; an axis of extent 1 is at 0, and folds away as a pitch of 0 does; and the store's own check, not a branch on the place, leaves out a place past the grid. A pack's parts are made again from one order, so what they share is made once, and stored one after another, each by its own store (G3a). Checked: graph_vulkan's tests print what they printed when graph_vulkan wrote its kernels' SPIR-V itself, on lavapipe and the 5090, `pass_test` counts a kernel's pipeline kept by a second program, and SPIRV-Tools finds every module valid.

### A folded step

graph's fold is a `loop` over the folded axis. `N` is the kind it runs in: `f32` for `F32`, `F16` and `BF16`, whose loads widen; `i32` or `u32` for theirs. `start` is the identity of `f` in `N`. The store writes the flow's kind, H2 rounding `so_far` once to a 16-bit kind there. This generic form changed after the sketch, which was `f32` alone; not checked. G1a's fold is this loop in `f32`, the one kind graph folds so far, though G2 gave its maps `I32` and `U32`; where the axis has no places it is `start` alone, since a loop's body runs at least once. `numbers_test` checks its folds against the host.

```volute
Folding (N: Type) = struct { along: u32, so_far: N };

folded [N: Type] (element: Value, loads: Span(View), grid: Span(u32), axis: usize, extent: u32, f: Function, start: N, device: Subgroups) {Number(N)} Shader = compute(
  Given,
  [the(u32, 64), 1],
  device,
  lambda (state: State, it: Rep(Invocation), given: Rep(Given)) => (
    place = field(it, "index");
    indices = indices_of(place, grid);
    summed = loop(
      state,
      with(with(zero(Folding(N)), "along", constant(the(u32, 0))), "so_far", constant(start)),
      lambda (inside: State, s: Rep(Folding(N))) => (
        along = field(s, "along");
        loaded = span.build(span.len(loads), lambda (i: usize) => input(given, i)[word_of(loads[i], span.set(indices, axis, along))].node);
        Next(Folding(N)) {
          state = inside,
          next = with(with(s, "along", along + 1), "so_far", rep(applied(f, array.span([field(s, "so_far").node, substituted(element, loaded)]), ty_of(N)))),
          again = lt(along + 1, extent),
        }
      ),
    );
    stored = branch(
      summed.state,
      lt(place, stride_of(grid, 0) * grid[0]),
      lambda (inside: State) => after(store(inside, filled(given), place, as_word(field(summed.value, "so_far"))), nothing()),
      lambda (outside: State) => after(outside, nothing()),
    );
    stored.state
  ),
);
```

A product is such a step: an `f32` sum of two loads multiplied, widened from `F16` or `BF16` where the flow is (doc/renderer.md §3.12), which takes the cooperative kernel where the device has tiles for its type (H3). Checked, in the sketch's form: a product over 5 places is one loop of 4 loads.

### A workgroup's sum

```volute
Summing = struct { numbers: Address(f32), sums: Writable(f32) };

workgroup_sum (state: State, it: Rep(Invocation), given: Rep(Summing)) {Compute, Scope} State = (
  total = rounds(state, it, field(given, "numbers")[field(it, "index")], invocations());
  branch(
    total.state,
    eq(in_turn(it), the(u32, 0)),
    lambda (first: State) => after(store(first, field(given, "sums"), field(it, "group_index"), total.value), nothing()),
    lambda (other: State) => after(other, nothing()),
  ).state
);

# The sum of the `x`s of the first `alive` invocations in turn: each subgroup
# sums its own, and puts its sum where the next round takes it.
rounds (state: State, it: Rep(Invocation), x: Rep(f32), alive: u32) {Compute, Scope} After(f32) = (
  sum = subgroup_sum(x);
  if (alive <= subgroup_size())
    after(state, sum)
  else (
    slots = shared(state, f32, alive / subgroup_size());
    written = branch(
      slots.state,
      eq(field(it, "lane"), the(u32, 0)),
      lambda (first: State) => put(first, slots.value, field(it, "subgroup"), sum),
      lambda (other: State) => after(other, slots.value),
    );
    seen = synced(written.state, written.value, Reading);
    theirs = get(seen.state, seen.value, in_turn(it));
    rounds(theirs.state, it, theirs.value, alive / subgroup_size())
  )
);

# Where an invocation is in its workgroup, as its subgroup and lane say:
# subgroups take places in turn.
in_turn (it: Rep(Invocation)) {Subgroups} Rep(u32) = field(it, "subgroup") * subgroup_size() + field(it, "lane");
```

Each round makes its own array; both arms give the same array, so no phi. An invocation past the last slot gets zero. The sketch took the next round's numbers at `local_index` and stored from `local_index` 0, which holds the sum only where the first invocations make up the first subgroup; S4 places them in turn by subgroup and lane. Checked: three rounds in subgroups of 8, two in 32; `workgroups_test` sums 65,536 numbers in two dispatches, as the host does, in workgroups of 256.

### A prefix scan

A level scans a workgroup's 256 numbers with a subgroup scan, puts each subgroup's total in workgroup memory, adds the totals before its own subgroup (`preceding`, one get per subgroup the host knows of; checked: 32 gets for 32 subgroups), stores, and has its last invocation store the workgroup's total. More numbers scan the totals with the same operator, recursing on the host, and add back: n numbers take 2⌈log₂₅₆ n⌉ − 1 passes, 3 up to 65,536 and 5 up to 16,777,216. Decoupled look-back would take one, but needs forward progress across workgroups, which Vulkan does not promise. S4's level places numbers in turn by subgroup and lane, as the sum does, and its last invocation in turn stores the total; `workgroups_test` scans 65,536 numbers in three dispatches with a barrier between each, as the host does, and counts their low bytes by atomics in workgroup memory and then in a buffer, and checks a broadcast and a ballot against the host.

### A matrix product, on cooperative matrices or without them

```volute
Role (U: Type) = struct { role: Fn () u32, of: Phantom(U) };

Tile (T: Type, rows: usize, columns: usize, U: Type) = struct { items: Arr(T, rows * columns), role: Phantom(U) };

tile_load [T: Type] (state: State, U: Type, rows: usize, columns: usize, source: Rep(Workgroup(T, Reading)), at: Rep(u32), stride: u32) {r: Role(U)} After(Tile(T, rows, columns, U)) = ...;

multiply_add [T: Type, R: Type, m: usize, n: usize, k: usize] (
  a: Rep(Tile(T, m, k, Left)),
  b: Rep(Tile(T, k, n, Right)),
  c: Rep(Tile(R, m, n, Accumulated)),
) {s: Scope} Rep(Tile(R, m, n, Accumulated)) = ...;
```

Four subgroups, two by two, each sum two by two tiles of C: a `4m × 4n` block per workgroup, whose X size is four subgroups. Each step `k` deep stages the block's columns of A and rows of B into one workgroup array (one barrier for both; 4 KiB at 16×16×16 in `f16`), loads two tiles of each, does four multiply-adds, and ends with a barrier. The loop carries the array's handle, which resolves to the one `shared` made; numbers past the depth are staged as zero. Checked, 8×8×8 in subgroups of 8: 4 tile loads, 4 multiply-adds, 16 puts, 2 barriers, 4 tile stores, one loop.

H3's kernel differs from the sketch at its edges and ends (doc/renderer.md §3.12), not checked: it stages zeros past the rows and columns too; it stores its tiles into a workgroup array of `f32`, from which each invocation writes its share of the block, guarded by the rows and columns, into the fold's `f32` buffer, so any shape takes tiles and nothing is a matrix in a storage buffer; it reads operands through the step's views and `Given`; and a batch is one dispatch, along `Invocation.group[2]`. The plain kernel is the folded step itself, with no subgroup size.

### The G-buffer

S3's test of outputs by format; the renderer's raster is its own. `raster_test` draws a small one through `graph_vulkan.raster`: two triangles at 8 × 8 pixels into four targets of three formats, the pixel's place and facing, the normal folded onto the octahedron in `R16G16_SNORM`, the uv and the depth's slopes by `ddx` and `ddy`, and the primitive and a flat varying in `R32G32_UINT`, its depth given, with pixels of u 0.65 and above demoted. It prints the map of what was kept and three pixels' values, which lavapipe and the 5090 give alike to the thousandth. Its corners are at whole and half pixels, which every device's grid of sub-pixel places has: at a tenth of a pixel the two devices placed them apart, and gave uvs a unit apart in the third place. The sketch's vertex shader put each vertex in world space, moved the normal by the matrix's cofactors and projected it (checked: 253 nodes, eight loads). Its fragment shader builds a `Surface` (world position, depth from the camera, the depth's slope by derivatives, the shading normal, uv, primitive and draw) and writes each target with `written`, its `kept` by the material's features. The shading normal is a face's where there are no normals, the normal map's where the material has one and the primitive tangents, else the interpolated one:

```volute
mapped_normal (material: Rep(Material), drawn: Rep(Drawn)) {s: Sampling, Scope} Rep(Arr(f32, 3)) = (
  n = normalized(field(drawn, "normal"));
  tangent = field(drawn, "tangent");
  t = normalized(rgb(tangent) - n * dot(n, rgb(tangent)));
  b = cross(n, t) * tangent[3];
  texel = s.sampled(field(material, "normals"), field(drawn, "uv"));
  x = texel[0] * 2.0 - 1.0;
  y = texel[1] * 2.0 - 1.0;
  z = sqrt(max(1.0 - x * x - y * y, constant(the(f32, 0.0))));
  scale = field(material, "normal_scale");
  normalized(t * (x * scale) + b * (y * scale) + n * z)
);

# A unit vector as two numbers in [-1, 1]: where it meets the octahedron,
# the lower half folded over.
octahedral (n: Rep(Arr(f32, 3))) Rep(Arr(f32, 2)) = (
  p = n * (1.0 / (abs(n[0]) + abs(n[1]) + abs(n[2])));
  folded = array_of(2, array.span([(1.0 - abs(p[1])) * signed(p[0]), (1.0 - abs(p[0])) * signed(p[1])]));
  select(lt(p[2], 0.0), folded, array_of(2, array.span([p[0], p[1]])))
);

# 1 at 0 and above, −1 below: never 0, so a normal on an axis folds too.
signed (x: Rep(f32)) Rep(f32) = select(lt(x, 0.0), constant(the(f32, -1.0)), constant(the(f32, 1.0)));
```

Two changes since the sketch, not checked: `z` is rebuilt from `x` and `y` before they are scaled, as glTF's scale asks and as the renderer's two-channel BC5 normal maps need (doc/renderer.md §6.3), where the sketch read a third channel that BC5 does not have; and `signed` replaces `sign`, which is 0 at 0 and decoded `(0, 0, −1)` as `(0, 0, 1)`. Missing tangents are Lengyel's, as `gltf` makes them. P2b's `renderer.surfaces` bends normals in a compute pass, sampling at the level a ray's cone gives, and in MikkTSpace's frame rather than the sketch's: the interpolated normal and tangent are neither normalized nor made orthogonal, and the bent normal is normalized once, so a tangent of no length bends nothing (doc/renderer.md §4.3).

### A BVH walk, with an alpha test

The walk reads `bvh`'s tree as both builders write it (doc/renderer.md §5.1):

```volute
# A slot of `count` 0 is the node `link`, whose slots are `2 link` and `2 link + 1`;
# one of `count` above 0 is a leaf of `count` triangles from `link` on. An empty
# slot's box has `low` above `high`.
Slot = struct { low: Arr(f32, 3), link: u32, high: Arr(f32, 3), count: u32 };
Triangle = struct { a: Arr(f32, 3), id: u32, b: Arr(f32, 3), flags: u32, c: Arr(f32, 3), unused: u32 };
Nodes = struct { slots: Address(Slot), triangles: Address(Triangle) };
Walk = struct { stack: Arr(u32, 64), depth: u32, nearest: Hit };
```

- A `loop` pops a node and slab-tests both slots, clipped to `[t_min, nearest.t]`, the exit widened by 1.0000004 as the host walk's.
- A leaf is tested in a second `loop` with Woop, Benthin and Wald's watertight test; an inner slot is pushed, the farther first.
- A candidate counts where `t_min < t < nearest.t`, where the triangle is not `single_sided` or the ray meets it against its normal, and where it is not `tested` or `shading.cut` does not hold. Of hits as near, the highest triangle's is kept.
- With `any`, both loops end at the first hit that counts. After the walk, `hit` or `missed` gives the payload.
- 64 entries: both builders bound depth (SAH at 48 levels; the LBVH at 30 + ⌈log₂ n⌉, 50 for a million).

The sketch's walk (one-slot nodes, Möller–Trumbore, ray flags) was checked: 269 nodes, two loops, one level-0 sample. B1 built this walk in `bvh.tracers` with no `depth`: a pop takes each entry of the stack from the one below it and a push selects each, so no entry is indexed at a staged place, and the walk also ends after as many nodes as the tree has slots. A node's leaves are tested where it is visited, the nearer's first, and the nearer inner slot is pushed last. `traced_test` checks it against R5's host walks on lavapipe and the 5090 (doc/renderer.md §8.2); its module is about 5,100 words.

### One à-trous step of SVGF

The sketch wrote one level by hand (`atrous(spacing, device)`): 25 taps unrolled by `span.fold`, each weighted by depth, normal (`max(n·n′, 0)^128` by seven squarings) and luminance, outside taps guarded, the color and the variance summed. Checked: 2,460 nodes, 76 loads, 50 `exp`s. The renderer's levels are graph values in `svgf` (doc/renderer.md §4.6) and differ: they read packed guides, take ∇z by central differences and prefilter variance 3×3. So the figure is one hand-written level's cost, not what graph's lowering makes of the renderer's.

## What graph and shader share, and what changes

| | graph | shader |
| --- | --- | --- |
| A value | `Flow(T)`: a grid of `T`s | `Rep(T)`: a `T` one invocation works out |
| A node | `{ op, inputs, shape, kind, hash }` | `{ op, inputs, ty, hash }` |
| Functions | shader's table, plus graph's slopes | the table and its host evaluation |
| Lowered by | a program of buffers and steps | link, schedule, SPIR-V |
| On the host | `graph.cpu` | `shader.ordered` and `shader.evaluated` |
| Effects | none: buffers order steps | a chain of states |

graph depends on shader, graph_vulkan on both; each keeps its own small helpers.

**graph:** `Step.Kernel` holds `element: shader.Value` (G1b, built), made through shader's constructors as a program is lowered, its leaves `Input { slot }`, a number of the kind of the step's load `slot`, constants, and `Op.Place { axis }`, where the place is along an axis of the step's grid (G2, built); the same over a place along each axis of its view for a gather, which the lowering clamps into the axis (G3b, built). A value with no buffer is made in the element of each step that uses it, once, and a pack's element is an `Op.Composite` of its parts, a struct of their words, which a step stores one after another at a place (G3a, built). `Expr` is gone, and `program.shown` writes an element as `shader.shown` does. A folded step keeps its `Folding`. `Function` is shader's table, of `f32`, `i32` and `u32` flows (G2); graph keeps the slopes (`graph.slopes`). A comparison is `u32(lt(a, b))` in an element, a choice's condition `bool(c)`, and `gt_mask`, `convert(T, gt(a, b))`, is `f32(gt(a, b))`, as the constructors fold a `bool`'s conversions. `graph.cpu` runs elements through `ordered` and `evaluated`, and a fold's step through `worked_out`. `matmul` stays a sum of products in one folded step; H2 makes it polymorphic and adds `F16` and `BF16`. A custom node may fill several values (G3c, built).

**graph_vulkan:** `spirv.volute` is gone (G1a): a kernel is a compute stage built from its step's element (G1b) and views, keeping the 2-D dispatch, recorded as a pass of its own shader. Buffers by address through the table (V1). `open()` turns on what the design uses (K1). One pipeline layout, the cache and `modules` (S2c). Params and outputs keep `write_memory_*` and `read_memory_*`, which gain `f16` and `bf16` (H2). A folded `f32` sum of two widened 16-bit loads takes the cooperative kernel where the device has tiles (H3).

**raster:** V1 made it an operator, keeping `Drawing(V)`. S3 made `Drawing(V)`, which held SPIR-V words, into `Drawing(C, V)`, which holds `placed`, a vertex stage's body for a corner `C`, and `shaded`, a fragment stage's for varyings `V`. raster builds the vertex stage, given `Given`: it reads the step's second input at `Vertex.index` and unpacks the corner it names from the words of the first, so the pipeline has no vertex input state. `raster.drew(it, how, targets, inputs, filled, extent)` builds the fragment stage for the targets' formats, binds the pipeline of both stages through the cache with `bind`, and records a draw into a target of each format, each then copied into the buffer filled from its own offset: `operator` with the picture's one target, and `raster_test` with four. P2a split `raster.rendered(it, targets, cleared, draws, pushed, filled, extent)` out of `drew`: `Draw`s one after another, each the stages of its pipeline, the faces it culls and a range of vertices, into targets cleared to four given words, and into a `D32_SFLOAT` depth cleared to 0 where their fragment stage is `tested`; a draw of no vertices is left out. `drew` is one draw of it, culling nothing, and the renderer's hits raster four (doc/renderer.md §4.2). `inputs_of`, the vertex input state, the vertex and index buffer usages, `shaders/corner.vert`, `shaders/pixel.frag`, their `.spv` files and the BUILD comment naming `glslc` went, and graph_vulkan has no GLSL and no `.spv`.

### Passes in a graph program

The hits raster, `surfaces`, the walk, the sort and the LBVH's passes are custom operators that graph_vulkan records with shaders `shader` builds. `Bound` gains the buffer's slot (V1). `graph_vulkan.pass(name, built)` makes an `Operator` from a function that builds one pass from the bound buffers: a `Shader`, its own push words, its places; graph_vulkan makes its pipeline through the cache, pushes `Given`, exported as `graph_vulkan.Given`, dispatches through `dispatch` and puts a barrier after it. An algorithm of several passes is several steps, so what passes hand on is a value of the program, which owns all memory. A value of graph is a buffer; an image lives inside one operator. A custom node filling several values gets an `Op.Output { index }` per value, lowered to one step that fills a whole buffer of each (G3c, built).

## Language gaps

1. **`std.reflect` did not export `part_of`, `count_of`, `part_name`, `offset_of` or `kind_of`.** L1 exports them.
2. **Nothing found a field's place by name while compiling.** L1 adds the intrinsic `type_index_of`, folded in `core_nbe` as `type_part` is and exported as `reflect.index_of`; a name or a part that a type lacks is `missing-field`, the kind that `StaticTrap` carries.
3. **Nothing gave a plain value's bytes.** L1 adds `reflect.bytes_of [T] (it: T) Span(u8)`, for push constants: a number or `bool`, or an array or a struct of them, padding zero.
4. **An instance field reducing to a primitive call with known arguments failed** (`span_empty cannot run while compiling`). In L1, `core_search.fill` catches `StaticTrap` beside `Incomplete`. A local instance of a class built from the one its pack takes failed too (`a binding's value depends on itself`): a binding whose value fails is now worked out again where it is next asked for, so `Scope` holds the state itself.
5. **An implicit row split two ways was chosen silently** (a sketch printed `f32 1 bool 1` for `f32 0 bool 1`). L1 splits an action's row once its call has said all it says, and reports `cannot-infer` where the action writes its implicits and nothing else says how they split; an argument of type `P` does (`f32 0 bool 1`), and a closed row that cannot hold them is a `type-mismatch`. An action that writes none still takes them in the order its body uses them: the first `Named` it asks for is the one its own call installs (`f32 1 bool 0`, and `bool 1 f32 0` with the uses swapped). Later: report that too.
6. **`<` and `==` give a `bool`.** Later: comparison classes with an output type.
7. **`if` takes a `bool`, and Volute has no `while`.** A staged `if` is an overload of `if`; a staged loop is new syntax. Both wait, with `|x|` lambdas and `Fn |T: Type| T`, for a language design once staging works (doc/renderer.md §10.29). Its questions, from the user's notes: `||` as an empty parameter list, when `|` is bit-or and the separator of an implicit row (`{E | IO}`); where square and curly packs go in the short form; whether parameter types may be left out where the expected `Fn` type is known. Its work: the grammar in `tree-sitter-volute`, the elaborator, the formatter, a migration, and once the parser lands on `main`, `bazelisk run //editors/zed:pin_grammar` and a pull request with the new `rev`.
8. **`f16` and `bf16`** are Volute's from H1, which ported the `halves` branch onto the `core_*` stage layout; shaders also need VK_KHR_shader_bfloat16 and the writer's `BFloat16KHR` (H2, H3).
9. **Nodes do not know their source location.** Later: a caller-location implicit, kept out of hashes.
10. **Nothing is must-use.** Later.
11. **A higher-kinded class cannot be asked of a host number** (`expected _(f32), found f32`, checked). `Real(N, B)` serves both; no change planned.
12. **Square-pack arguments cannot be given at a call.** Code adds `the(...)`. Minor.
13. **`from` is a keyword.** Parameters are named `source`.
14. **An operator chain in a lambda whose result type is inferred fails** (`expected u32, found Rep(u32)`); a local works. Not confirmed; later.
15. **An instance goal stuck on a static value fails where the function is checked.** Later: keep it with its instances in scope and search in each copy.
16. **`size_of` is worked out only when the program runs.** Later: fold it while compiling; then `Rep` carries `Phantom(Staged(T))`.
17. **No type can be made only by its module.** If wanted: a struct whose type is not exported cannot be made outside it ([Q17](#questions)).

## The stack

The rows of doc/renderer.md §9 that build `shader`, interleaved with the renderer's:

- L1: gaps 1 to 5, and `volute_error_test`;
- C1: `spirv_check`, GPU tests by tag, the validation layer in CI;
- K1: the vulkan bindings, features and extensions the stages need;
- S1a, S1b, S1c: nodes and the table of functions; staged values; regions, effects and buffers, on the host;
- S2a, S2b, S2c: the compute stage and the schedule; the writer; the pipeline cache and graph_vulkan's use of a shader;
- G1a, G1b: graph's kernels on shader, then its elements as shader values;
- S3: vertex and fragment stages, and raster on shader;
- V2: textures of the scene's set, sampled at a level and by derivatives;
- S4: workgroup memory, subgroups and atomics;
- S5, S6: ray queries and ray-tracing pipelines;
- H1 to H3: `f16` and `bf16`, then cooperative matrices.

After S6, no GLSL and no SPIR-V file is left in the repository or its documents. Later: the staged syntax, comparison classes, source locations, must-use, instance goals per copy, `size_of` while compiling, rows split by use reported, intersection and callable stages, SPIR-V functions, a two-level walk, storage images, quantized attributes, `DebugPrintf`, an on-disk `VkPipelineCache`.

## Questions

Each states the answer taken; doc/renderer.md §10 has the risks and the user's questions.

1. **Name?** `shader`, at `packages/shader`.
2. **Accesses always checked?** Yes: no switch, small cost, lavapipe needs it.
3. **When does `Expr` go?** G1a builds graph_vulkan's kernels with shader and deletes `spirv.volute` right after V1; G1b replaced `Expr` in graph. Two writers coexist only from S2b to G1a.
4. **Pipelines in graph_vulkan or a `shader_vulkan`?** graph_vulkan, which owns the device, buffers and raster.
5. **Renderer code?** One `renderer` package; `bvh` and `svgf` their own.
6. **First tracer?** The BVH walk (B1), which the frame uses.
7. **An op for products?** No: graph_vulkan reads the product off the folded step.
8. **On-disk pipeline cache?** Later.
9. **SPIRV-Tools worth it?** Yes, built only for tests tagged `gpu`.
10. **Source locations?** Later.
11. **Uniformity checked around barriers?** Not in v1.
12. **Texture set?** One array of 4096 combined image samplers, every element written.
13. **Staged syntax?** A language design of its own once staging works (gap 7).
14. **Vulkan memory model everywhere?** Yes: one form of module.
15. **Full subgroups everywhere?** Only on kernels with subgroup or tile operations, or that read `Invocation`'s subgroup or lane.
16. **Integer targets?** Yes; the renderer's one target is `R32G32B32A32_UINT`.
17. **Unforgeable capabilities?** Not in v1 (gap 17); the writer is the backstop.
18. **Flattened or two-level BVH?** Flattened; two levels come with motion.
19. **Images between graph's steps?** No; revisit for a swapchain.
20. **GPU tests by tag?** Yes, from C1.

## Sketches

The sketches are scratch on the machine this was written on, under `/tmp/claude-1000/shader_sketches/` (`final/`, `revise/`, `critic/`), compiled with the patched compiler; they are not in the repository, and these lines are their record. L1's tests and S1a to S6's replace them.

| Sketch | What it printed |
| --- | --- |
| `core.volute` | one add of 6.0 for `constant(2.0) * 3.0 + x * 1.0`; `shared: true`; an `f32` literal in `lt(x, 2.0)`; graphs of regions, a `ddx` taking `arm 0` |
| `e_name`, `e_type`, `e_stage`, `e_written` | `Sums has no field named inputs`; `no instance of Compare(Rep(f32), Rep(u32))`; `no instance of Derivatives`; `no instance of Index(Rep(Writable(f32)), Rep(u32), _)` |
| `sched.volute`, `ksched.volute`, `e_war_walk.volute` | lifting and loads in place; the chain's two errors; the phase walk's two errors |
| `rt.volute` | ray generation 18 nodes, 2 kinds; any-hit 12, miss 1; queries 92; walk 84 |
| `tiles`, `tiles_wrong`, `e_raw`, `e_war` | `mma 16x16x16`, `mma 8x8x8`; the tile and phase type errors |
| `kernels.volute` | the fused map; sums 3 and 2 / 2 and 1; scan 32 gets; product on 8×8×8 tiles; built in 62 ms |
| `kernels2.volute` | vectors one node each; vertex 253 nodes; opaque `kept` constant; masked one sample; outputs `4 2 4 u32`; the format error; walk 269 nodes; à-trous 2,460 nodes, 76 loads; folded product one loop of 4 loads; two arrays one barrier; built in 137 ms |
| `staged_*`, `caps_*` | `Phantom(Staged(T))` refusing an `Option`, a handle and a `unit`; a capability forged through `reflect.part_of` |
| `b_walk`, `vec_ops`, `hk_*`, `spv/*.spvasm` | `no instance of Named(type_part(T, index))`; vector operators; `expected _(f32), found f32`; `VUID-StandaloneSpirv-None-10684` and the `VariablePointers` error |
| `p_chain1`, `p_chain2`, `scope_probe*` | gap 14; gap 4's two failures |

The sketches that are meant to fail (the `e_*` errors, `tiles_wrong`, `staged_bad`, `caps_named`, `b_walk`, `hk_host`, nested `scope_probe`, the lambda form of `p_chain`) fail as listed with the patched compiler. With L1's, every `scope_probe` runs; gaps 14 and 15 stay open.
