# WebAssembly and WebGPU in place of LLVM and Vulkan

Scoped 28 December 2026. What is marked *ran* was run that day by the spike in `spikes/wasm/`, last against `main` at
`4061c97a1`; what was not run is listed [at the end](#not-tested). `spikes/wasm/HANDOFF.md` says how far the work is.

## Decided

- **WebAssembly is emitted directly**, with no LLVM, and tail calls are required. There is no native output.
- **Programs run on a page or on Node.** The runtime is plain JavaScript. We write no more C or Rust.
- **One target, wasm64.**
- **An extern is a WebAssembly import**, a module and a name.
- **A program disposes of a handle by a call of its own.** There are no destructors, and no table of handles outside Volute.
- **A program for Node is an npm package**, and may depend on others. We write no N-API.
- **`cfg` goes** from the language.
- **Reference counts stay atomic.**
- **Coroutines are gone**, by #1212.
- **The host and the GPU may differ in a float's last bits.**
- **Textures live in heaps**, as in `tsnl/resin`'s path tracer: a bindless layer over WebGPU's bindings.

## What ran

| Question | Result |
|---|---|
| Do programs run? | All 179 programs of `tests/programs` and `examples` that call no C pass, with atomic counts, on V8 and JavaScriptCore. In Firefox and Chromium all pass but `files/01`, which wants a file system. The 8 that call C need hosts in JavaScript. |
| Do the libraries? | 21 host-side programs of `graph`, `shader`, `bvh`, `json`, `renderer` and `vulkan` print what they print natively, among them the generator that reads 3.3 MB of `vk.xml`. |
| Are tail calls guaranteed? | Yes. 30 million rounds between functions of different parameters, some of more than 100 bytes, in constant stack on V8, SpiderMonkey and JavaScriptCore. |
| Do shaders run? | `packages/shader/kernels.volute`'s seven kernels, written as WGSL, give all 122 of Vulkan's golden values on Node with Dawn, on an RTX 5090 and on lavapipe, and in Firefox and Chromium. |
| Can a program wait for the GPU? | Yes, by JSPI: a readback is an ordinary call. Suspending costs about 140 ns, and on V8 no recursion depth. |
| Does a texture heap work? | All 15 samples of `graph_vulkan/textures.volute` equal Vulkan's. Of 40,000 random ones, the worst is 1.5/255 from the GPU's own sampler. |
| Does the rasterizer fit? | Vertices pulled from the heap, triangle numbers, integer targets, the depth test and packing the picture back all ran on the 5090 with no optional feature. |

Tail calls are in Chrome 112, Firefox 121, Safari 18.2 and Node 20 ([feature table](https://webassembly.org/features/)):
95.8% of the usage that [caniuse](https://caniuse.com/) tracks. Every browser version with WebGPU has them, so requiring
them turns nobody else away.

## Speed

Best of three, in ms. The spike optimizes nothing.

| | native `-O3`, as shipped | V8 | JavaScriptCore | V8, plain counts |
|---|--:|--:|--:|--:|
| svgf staged and run on the host | 7117 | 7528 | 11942 | 2954 |
| `vk.xml` to `vulkan.volute` | 1581 | 1827 | 2387 | 476 |
| `vk.xml` to `commands.c` | 681 | 792 | 1042 | 237 |
| `bvh` traversal | 545 | 1003 | 1015 | 959 |
| `renderer` BRDF | 1365 | 2262 | 3149 | 2220 |
| `renderer` Lambert | 308 | 380 | 473 | 180 |

- On V8 these take about 1.3 times what we ship today, and 1.8 times at worst.
- **Atomic counts are most of the time of code that allocates**: 2 to 4 times plain ones on four of the six rows, as they
  are natively. They need no shared memory, so no page needs special headers for them. The emitter takes either kind by
  one switch, should the trade look different later.
- Emitting takes 0.03 to 0.18 s in Python, where clang takes 0.3 to 2.7 s. `hello_world.wasm` was 546 bytes, stripped.

## The back end

1. **wasm64, and nothing else.** An address is as wide as `usize` and `Ptr` already are, so nothing is cut to 32 bits and no
   program stops at 4 GiB. Real programs, built both ways through LLVM, took 1 to 7% longer on V8 and 2 to 6% in Firefox. On
   JavaScriptCore it was 2 to 6%, but 44% for `bvh` traversal (*ran*). **What it costs is reach:** Chrome 133, Firefox 134
   and Node 24 have it, and Safari only since 27.3, of 14 December 2026. That is 77.8% of usage.
2. **Layouts stay as they are**, and so does what `std.reflect` says. The spike is wasm32, with 8-byte slots for pointers.
3. **An aggregate is its leaves.** Up to 16 numbers or pointers are a local, a parameter and a result each; anything else
   is in a frame on a shadow stack. `anf_gen` must give each `Layout` its leaves, in about 60 lines.
4. **Locals are reused by live range.** This is not optional: without it one function had 4,190 locals, and V8 took 84 ms
   to compile it.
5. **Every tail call is a `return_call`**, a function's own too. V8 moves code to its optimizer only at a call, so one
   long `loop` took 1809 ms where `return_call` took 1120.
6. **What a tail call passes in memory goes through one shared block**, since the caller's frame is gone.
7. **Plain recursion** goes 5,000 to 10,000 calls deep: the stack is about 1 MB everywhere, as it is on Windows now.

## Externs and the runtime

An extern names what the binary will: a module, and a name in it.

```volute
decode = extern Fn (bytes: Span(u8)) Result(Image(u8), Text) from "images" "decode";
```

This is the pair that Snail-Scheme's externs had (`(extern wake "snail.runtime.browser.dom" "wake" ...)`). Today's names
are the same pair joined by `__`, as `volute_images__decode` is, so while both back ends live the C symbol is the pair
joined again. A package brings its module as JavaScript beside its Volute, and another WebAssembly module's exports would
do as well:

```js
// packages/images/src/images.js
export default (volute) => ({
  decode: new WebAssembly.Suspending(async (out, bytes) => { /* ... */ }),
});
```

| | Crosses as |
|---|---|
| `i32`, `f32`, `f64` and narrower | A number |
| `usize`, and an address | A number, which traps past 2⁵³ and never rounds. WebGPU refuses a `BigInt` for a size (*ran*, Dawn). |
| `i64`, `u64` | A `BigInt` |
| A struct, a span, a text, an enum | Its address in memory, laid out as now |
| A handle, `extern struct` | The JavaScript object itself, by `externref` |
| A function that waits | One made with `WebAssembly.Suspending`. To Volute it is a call. |

**A program disposes of what it made, by an extern like any other:**

```volute
Buffer = extern struct;

destroy_buffer = extern Fn (buffer: Buffer) {IO} unit from "webgpu" "destroy_buffer";
```

When a handle's last holder goes, the object is only let go of, and nothing is called. **So a drop never has an effect that
can be seen**, and the back end need not keep drops in order, as `_has_side_effect_drop` makes LLVM's do. A buffer that
nobody destroyed is JavaScript's to collect, in its own time; one used after it was destroyed is an error that WebGPU
reports. `graph_vulkan` destroys nothing by hand today, since Vulkan's bridge did it when a handle died, so `graph_webgpu`
needs one function that destroys all that a compiled program made.

Memory cannot hold a JavaScript object, so the module keeps an `externref` table of its own, which nothing outside it sees.
A handle's box holds its slot, and a freed box keeps the slot for the next handle. `all64.wat` does this on a 64-bit
memory, with atomic counts and tail calls: a million handles were made, disposed of and dropped, through one slot, in
Node, Chromium, Firefox and JavaScriptCore (*ran*).

Two rules, proposed:

- **Only what does not change is a handle:** a device, a buffer, a texture, a pipeline. A command encoder changes and is used
  once, and a value may be held twice, so Volute gives its passes as plain data and JavaScript records them.
- **A handle stays with the worker that made it.** These objects do not move between workers, and nor does a table of
  `externref`s. If counts are ever shared by threads, a type that holds a handle must not be.

The runtime is three modules of plain JavaScript with no build step, split as `runtime/src` was at `1ef83feb5`: what is
shared, what is a page's, and what is Node's. That commit has WebGPU, DOM, canvas and frame-loop bindings to start from,
in about 1,300 lines of TypeScript, and its `dist.py` writes both kinds of bundle.

- **Node 24 or 26**, both LTS, and both with JSPI (*ran*). WebGPU comes from npm's `webgpu` (Dawn, all five platforms in
  one tarball) and pictures from `@napi-rs/canvas`, as you chose in #868. Both are dependencies of the package that is
  emitted, which whoever builds it installs with `npm i` and may make a single executable of.
- **The runtime must hold on to the `GPU` it makes.** Dawn crashes once that object is collected (*ran*).
- **CI tests the GPU on Node with lavapipe**, not in headless Chromium: its SwiftShader claims BC1 and reads it as zeros
  (*ran*).

What C did, and what does it now:

| | |
|---|---|
| Decoding JPEG and PNG | The host: `createImageBitmap` on a page, the canvas on Node. Colour under alpha comes back slightly off, the same on both. |
| Encoding PNG, Radiance pictures | JavaScript, over `CompressionStream` |
| Halving a picture | Volute |
| BC1, BC3, BC4, BC5 | `shader` kernels, after resin's `images_bcn.py`, so that the GPU encodes |
| `sin`, `exp`, `pow` and the rest | `Math`'s, which may differ between browsers in the last digit |
| `f16`, `bf16` | `f32`, rounded in the emitted code |
| `std.fs`, `std.process` | Node only |

One piece of C stays: the tree-sitter binding, which is the compiler's own.

## A bindless layer over WebGPU

### What resin has

`archive/main-v3` of `tsnl/resin`, in `src/resin/draw_3d.py` and `draw_3d.wgsl`:

- **`TextureHeap`**: for each class of format (BC1, BC5, BC4, `rgba16float`), one `texture_2d_array` of pages; a shelf
  packer; and a buffer of allocations, which a texture's id indexes. A sample is `fract(uv)` into the allocation.
- **`LinearHeap`**: the same for records. Geometry, BVH nodes, triangles and materials are each appended to one buffer.
- Bindings that last, apart from each frame's; and a generation count, so that a handle from before a `clear` is caught.

### What Volute takes

**Buffers: one heap of words.** `Address(T)` stays as it is, and its `raw` becomes a word's place in one storage buffer.
Every access already goes through `Address` and one table, so `shader`'s kernels do not change (*ran*). A step's `Given`
is 256 bytes, which is the least that a uniform's dynamic offset may move by, so a program's are laid end to end.

**Textures: resin's heap, with four changes.** `sampled_at` and `sampled` stay as they are, so any shader may sample any
texture by its number, and past the scene's textures is white.

```text
table:    [ count | first level, levels, class and wraps | ... | corner, page, extent | ... ]
              one for each texture ───────┘                         └─── one for each level
pages:    one texture_2d_array for each class of format
```

1. **Every mip level is a tile of its own**, found by the table. resin has one level. A sample between two levels mixes
   two tiles.
2. **Edges are exact.** Half a texel inside a tile, the sampler's four texels are the tile's own, so the GPU filters. A
   clamped or mirrored edge gives its last texel. Only across a repeated edge does the shader mix four texels itself.
   Without this, 3% of the samples of repeated textures were wrong by more than 4/255, and the worst by 97 (*ran*).
3. **Tiles are packed before pages are made**, by a pure function of their sizes, so the pages fit the scene. resin
   reserves about 3 GiB.
4. **The table is whole numbers.** resin keeps a page in the whole part of a float.

It costs almost nothing: 134 million samples took 3.54 ms where textures bound by themselves took 3.34, and the same
where neighbours sample near one another. Filtering every sample by hand took 7.73 (*ran*, 5090).

| Group | Binding | |
|---|---|---|
| 0, for each step | 0 | The heap of words |
| | 1 | `Given`, a uniform with a dynamic offset |
| 1, for the scene | 0 | The table |
| | 1 | One sampler: linear, clamped |
| | 2 to 10 | Pages: BC1, BC3 and RGBA8, each plain and sRGB; BC4; BC5; `rgba16float` |

That is 9 of the 16 textures that every device allows a stage. A plain and an sRGB class share pages, by two views.

**Without BC**, the encoder is skipped and pages are RGBA8. BC was there in Firefox, on lavapipe and on the 5090; MDN has
Safari without it.

**What stays out:** anisotropic filtering, and adding to a heap after it is made. Streaming would need the second.

## The rest of the GPU

| Vulkan today | WebGPU | |
|---|---|---|
| Staging, barriers, memory types, frames in flight | The API's work. This is most of `graph_vulkan`. | |
| `PrimitiveId` | `vertex_index / 3`, flat, since we pull vertices. The `primitive-index` feature is Chrome's alone. | *ran* |
| An image copied to a packed buffer | Copies pad rows to 256 bytes, so a compute pass packs it | *ran* |
| A fragment stage that writes a buffer the vertex stage reads | Refused, since they share the heap. Nothing on `main` does this. | *ran* |
| NaN kept, no contraction | WGSL may assume there is no NaN. `ne(nan, nan)` was the one wrong value of 122 until the writer tested bits. | *ran* |
| `OpSRem`'s bug on NVIDIA | The same bug, by way of wgpu. The writer keeps `a - a / b * b`. | *ran* |
| Subgroups | Chrome, and Safari 27.3; not Firefox | |
| Ray queries, ray pipelines, cooperative matrices, `bf16` | None. All are optional today, and the compute BVH walk stays. | |

- **How big a scene may be:** a binding is 128 MiB unless more is asked for. The 5090 allows 2 GiB.
- **Which browsers can wait:** JSPI is in Chrome 137, Firefox 153 and Safari 27, 82.6% of usage. Only a blocking read
  needs it: the host can open the device before the program starts, and a frame loop can poll.
- **On Linux:** Chrome has WebGPU by default on Intel Gen12 and later, and on NVIDIA under Wayland since 147
  ([status](https://github.com/gpuweb/gpuweb/wiki/Implementation-Status)). Firefox needed two preferences set.
- **Staging in a page:** svgf takes 7.5 s, so it wants its WGSL made at build time, or a worker.

## What goes

23,500 lines, 10,500 of them generated:

| | Lines | In its place |
|---|--:|---|
| `llvm_*.py`, `llvm.py` and the llvmlite stubs | 3,031 | `wasm_*.py`, about 1,500 to 2,000 |
| `src/volute/runtime`: C, and assembly for four ABIs | 1,947 | about 250 lines of allocator and text in the emitter, and the JavaScript runtime |
| `packages/vulkan` | 14,287 | externs of the JavaScript host, about 1,000 |
| `packages/graph_vulkan` | 3,022 | `graph_webgpu`, about half |
| `shader.spirv` and `spirv_check` | 1,259 | `shader.wgsl`: 400 now, about 600 with raster and textures |

Target triples, cross-compiling, `volute_cc_library`, `tests/c` and stb go too, and so does `cfg`. About 16 of the 37 tests in `test_backend.py` read LLVM IR, C or triples, and need rewriting.

**The closed renderer stack** (#1195 to #1207, about 5,800 lines): `graph`, `shader`, `svgf` and `bvh` carry over. What it
added to `graph_vulkan` is written again. Its atomics need care: WGSL types a whole binding atomic or not, and
`buffer_view`, which would relax that, is only in Chrome 153.

## Plan

Each step is a pull request that leaves `main` green. LLVM and Vulkan go together and last, since nothing can run
Vulkan's C without native output.

1. **Coroutines go.** Done, #1212.
2. **`wasm_gen` beside `llvm_gen`.** Every program runs both ways against one golden.
3. **Externs are a module and a name**, with the JavaScript runtime, `std`, `images`, and hosts for the 8 programs that
   call C.
4. **`shader.wgsl` and `graph_webgpu`, compute only,** beside Vulkan and against its goldens.
5. **The texture heap, raster and `bcn`.**
6. **LLVM, Vulkan, the C runtime and stb go**, with the triples and three of CI's four runners.
7. **A page:** canvas, frame loop, input, a worker.

## Not tested

- Safari itself, and WebGPU in it: only its engine, through Bun.
- Textures sampled by derivatives, and BC tiles of more than one colour.
- The emitter on wasm64. What ran there was LLVM's code and one module by hand, on JavaScriptCore with a flag of Bun's.
- `usize` as a number, and `from` with two names, in the emitter: the spike keeps today's names, and handles as numbers.
- Vertex and fragment stages written by `shader.wgsl`: the raster test's WGSL is by hand.
- The heap of words against device addresses, for speed.
- Counts shared by two threads, macOS and Windows.

## Running the spike

From `spikes/wasm`, after `bazelisk build //src/volute:volutec`:

```sh
. ./setup.sh
$PY compile.py out/plain --no-loops $($PY tests.py $VOLUTE_ROOT plain)
$PY check.py $VOLUTE_ROOT out/plain $NODE $PWD/run.mjs
bash ./packages.sh
SPIKE_PKGS=1 $PY compile.py out/gpu "ran=$PWD/wkernels.volute:shader@ran" "textures=$PWD/wtextures.volute:shader"
$NODE gpunode.mjs out/gpu/ran.wasm && $NODE gpunode.mjs out/gpu/textures.wasm
$NODE heapstress.mjs && $NODE heapspeed.mjs && $NODE raster.mjs
```

`wasm_emit.py` is the emitter, `wgsl.volute` the WGSL writer, `wtextures.volute` and `sample.wgsl` the texture heap, and
`leaves.patch` all that changed in the compiler. Browser support is from MDN's compatibility data 8.1.14 and the
WebAssembly feature table, or from what ran here; usage is caniuse's of 16 December 2026.
