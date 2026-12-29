# Handoff: WebAssembly and WebGPU

From the session `volute-web` to `volute`, 28 December 2026. `doc/wasm.md` is the design, the measurements and the plan.
This file is what that one leaves out.

## State

- **No production code is written.** Everything is one commit on `wasm-webgpu-scoping`, cut from `main` at `4061c97a1`
  and pushed, with no pull request. The branch is not for merging: the spike is throwaway and does not meet the lint
  rules. `doc/wasm.md` could go in with step 2, without its last section.
- Step 1 of the plan, coroutines, has landed (#1212). **Step 2 is next**, after the extern rename below.
- From a clean start on `4061c97a1` the spike passes all 179 programs that call no C, on V8 and JavaScriptCore; all 21 of
  the packages' that need neither C nor a GPU; and its GPU programs match Vulkan's goldens on the RTX 5090.

**What fails, and why.** An earlier count was 174 of 203: 21 of the 29 used coroutines, and #1212 removed them or their
coroutines. The other 8 call C and have no host in JavaScript: `c_dependency/01`, `enums_cross_to_c/01`,
`half_floats/03` and `/04`, `host_ref_ffi/01`, `/02` and `/03`, `narrow_extern_ints/01`. The first two of `host_ref_ffi` did
pass against a host I wrote for them, which is not kept. In a browser `files/01` fails too, for want of a file system. Never
tried: the packages' programs over stb (`images`, `bcn`, `gltf`, `renderer`'s `scene_test`) and those that open Vulkan.

**Running it.** The commands at the end of `doc/wasm.md` run on Node. Seen working with Node 26.12.1 and 24.21.0, Bun 1.4.2,
Chromium 156, Firefox 158 and npm's `webgpu` 0.6.2. **No engine needs a flag for tail calls or JSPI**; only `wasm-opt` does,
`--enable-tail-call`. In browsers, headless:

```sh
$PY browser.py $VOLUTE_ROOT out/plain firefox --headless --no-remote --profile PROFILE
$PY browser.py $VOLUTE_ROOT out/plain chromium --headless=new --no-first-run --user-data-dir=PROFILE
$PY gpupage.py out/gpu/ran.wasm firefox --headless --no-remote --profile PROFILE
$PY gpupage.py out/gpu/ran.wasm chromium --headless=new --no-first-run --user-data-dir=PROFILE --enable-unsafe-webgpu --use-webgpu-adapter=swiftshader
```

`PROFILE` is written so: the scripts put a fresh directory there, and set Firefox's two WebGPU preferences.

## What the user said

Quoted, since the document only summarizes them:

- "I'd like to emit WASM directly, bypassing LLVM. This makes the compiler backend simpler, lets us guarantee proper tail
  calls across multiple platforms using the `tail_return` extension (which I'd like to be mandatorily required, support
  doesn't seem too bad)." "I'm happy to delete code, but be meticulous about assessing fallout and feasibility."
- "Let's continue to use atomics for reference counting." They had seen that plain counts are 2 to 4 times faster on code
  that allocates.
- "C externs: let's turn this into WASM module externs instead. I agree we can write the runtime library in plain JS, no
  more Rust/C code. Our runtime shifts to browser or NodeJS. See prior commits for examples. No Deno unfortunately [...]
  No native output."
- "Host and GPU floats differ in the last bits: sure."
- On textures: "we'd need to build our own texture atlases/texture heaps", like the path tracer in `tsnl/resin`: "I
  designed and wrote that solution, I'd like something similar here. We'd essentially build a bindless abstraction layer
  atop WebGPU's binding-based solution."
- To me, on landing: "Coordinate with peer agent/session named `volute` to minimize churn across your respective tasks
  and land stacks." Who merges in your session is between you and them.

**The four questions I put to them, all answered:**

| Asked | Answered |
|---|---|
| Do coroutines go? | "Coroutines and fibers are being dropped by another agent." |
| Does native output go altogether? | "No native output." On the command line it is Node, not Deno. |
| May the host and the GPU differ in the last bits? | "sure" |
| How do rays sample textures without bindless? | Heaps of our own, after resin's |

**On order and priority** between this and the language stack they have said nothing beyond "minimize churn" and "land
stacks". On handing over: "You can also just hand over your task to volute. It has ultracode enabled, can spawn many
subagents."

**They have seen these proposals of mine and not answered them:**

- `from "images" "decode"`, an extern as two strings.
- LLVM and Vulkan going together, last, and not LLVM first.

**What was open when this was first written, and has been answered:**

- `cfg`: "`cfg` should not stay."
- Decoding pictures on Node: "let's go through NodeJS NPM package dependencies if we need to."
- 64-bit numbers: "okay, but can we target wasm64 by default? I understand this comes with some performance penalty vs 32-bit,
  but it's worth it for the simplicity of just one backend target." The "okay" is to `usize` crossing as a number that traps
  when it is too big, and `i64` and `u64` as `BigInt`.
- Handles: "can't Volute directly call the disposal code? I would prefer this approach to an externally managed table of
  resources." Then, on how: "I would even not do explicit destructors, just have user code always call the disposal, unless
  we already have a bunch of infrastructure built for Drop support." There is none for WebAssembly, so user code calls it.
  `extern struct` stays as it is. The two rules about handles in `doc/wasm.md` are proposals they have not commented on.

**What I have led them to expect:**

- Every pull request leaves `main` green, and GPU tests never lapse: that is why LLVM and Vulkan go last.
- On V8, about 1.3 times today's native time, and 1.8 at worst.
- Texture pages sized to the scene, mip levels, and exact edges with no gutters, at 6% more than a texture bound by itself.
- `shader`'s sampling functions do not change, nor does any layout that `std.reflect` gives.
- One piece of C stays, the compiler's own tree-sitter binding.
- wasm64 costs a few percent, and leaves out Safari before 27.3.

## The pull requests

As I last had them, by the letters I gave you and the steps of `doc/wasm.md`:

| | Step | |
|---|---|---|
| | | The extern rename, below |
| A | 2 | `wasm_*.py` beside LLVM, `Layout.leaves`, the JavaScript runtime, `defs.bzl` and Node, `cli.py` writing `.wasm`, CI. Every program runs both ways. |
| B | 3 | Hosts in JavaScript for `images` and for the 8 programs; externs as two strings, with your syntax sweep |
| C | 4 | `shader.wgsl` and `packages/graph_webgpu`, compute only, beside Vulkan and against its goldens |
| D | 5 | The texture heap, raster, and `bcn` as `shader` kernels |
| E | 6 | LLVM, the C runtime, `vulkan`, `graph_vulkan`, `spirv_check`, `shader.spirv`, stb and triples go |
| | 7 | A page: canvas, frame loop, input, a worker. I had not planned it further. |

## First: every extern gets a module and a name

A small pull request of its own, before any sweep. link_name = `volute_` + module + `__` + name.

| Today | Module |
|---|---|
| `volute_text_eq`, `_text_lt`, `_text_join`, `_format_i64`, `_format_u64`, `_format_float`, `_parse_f64`, `_f32_bits`, `_f32_of_bits` | `runtime` |
| The 20 of `<math.h>` in `std/math.volute` | `math`, with a C shim each until LLVM goes |
| `host_counter_next`; `abi_*`; `host_dirty_*` and `host_echo_i8`; the `host_*` of `half_floats.c` and of `host_ref.c` | `counter`, `enum_abi`, `narrow_ints`, `half_floats`, `host_ref` |
| `caller_divisor`, in `tests/c` | `caller` |

`volute_text_join` is named in `anf_gen.py`. The rest are in `prelude/text.volute`, `std/text.volute`, `std/math.volute`,
8 test programs and `tests/c`. Every other extern has its `__` already.

## The real back end, as I would have built it

Worked out and not built, except where the spike is named.

**Modules**, in the house's stages: `wasm.py` (types, instructions, a module as data), `wasm_encode.py`, `wasm_code.py` (a
function's body, instructions by mnemonic: `code.add(("local.get", box), ("i32.const", 8), "i32.sub")`), `wasm_rt.py`
(constants, imports, the allocator and texts), `wasm_place.py` (registers or memory; loads, stores, copies), `wasm_num.py`,
`wasm_rc.py`, `wasm_fn.py`, `wasm_gen.py`.

**Differs from the spike:**

- **Narrow integers are held zero-extended**, and signed operations extend them first. A leaf's kind is then a `ValType`,
  with no signedness, so more enums fit in registers. The spike extends by type.
- **The shadow stack is at address 0**, so that running out of it traps. In the spike it would first write over the
  allocator's lists. Null handles then need a test; the spike reads address 0 instead.
- **Block sizes:** multiples of 16 up to 128, then four to a doubling. The spike rounds up to powers of two.
- **Leaks:** each block's header has its size class, a bit for being in use, and its type's name, and the host walks the
  heap at the end, as `reportLeaks` did at `1ef83feb5`. The spike keeps a count.
- **wasm64:** addresses are `i64` throughout, and so are the operands of `memory.copy`, `memory.fill` and `memory.grow`.
  JavaScript would see an address as a `BigInt`, so convert at the boundary. The spike is wasm32.
- **Handles are JavaScript objects** in an `externref` table of the module's own. A freed handle's box keeps its slot and goes
  on a list of its own, so slots need no allocator. The last drop clears the slot and calls nothing, so `anf.RcHandle` stays
  as it is, and drops need no order among themselves. `all64.wat` is the whole of it, by hand; the emitter still has
  numbers and a table in JavaScript.
- **`f16` and `bf16` round in emitted code:** scale by the quantum, `f64.nearest`, scale back, and infinity past the
  greatest. An `i64` past 2⁵³ needs its low bits gathered into one sticky bit first, or it rounds twice. The spike rounds
  in JavaScript.
- **`stmt_locals`**, which lists every local a statement touches, belongs in `anf_ops.py`: `effect` leaves scalars out.

**Tests.** `volute_test` gains a second test that runs the module on Node against the same golden, off for programs with C in
their `deps`. `run_program.py` then takes a command and not a program. `std_process/01` expects its program's name to
hold `01_program`. Node by `http_archive`, as the tree-sitter CLI is.

## Traps I fell into

- **Locals.** Without reuse by live range, one function had 4,190 and V8 took 84 ms on it.
- **Loops.** V8 moves a function to its optimizer only at a call: a self tail call should be a `return_call`.
- **Benchmarks.** Time a program with atomic counts. I told the user WebAssembly beat native, from plain ones, and had to
  take it back.
- **Padding.** `reflect.bytes_of` zeroes an image and reads it as bytes, so copying by leaves loses the zeros between.
- **Names.** A function that wraps an extern has the extern's name. Keep imports apart from functions.
- **Frames.** A tail call's arguments in memory must leave the frame before it is popped: one shared block, which the callee
  copies from first.
- **WGSL** wants parentheses between `>>` and `&`; has no `select` for structs; refuses a constant NaN or infinity; and may
  take `x != x` for false, so test bits.
- **NVIDIA's `OpSRem`** is wrong for a negative divisor through WGSL's `%` too: write `a - a / b * b`.
- **Dawn on Node** crashes once the object from `create()` is collected. Keep it.
- **SwiftShader** claims BC1 and reads zeros. Test GPUs on Node with lavapipe.
- **`wasm-opt -O3`** makes libraries 10 to 30% faster and small loops 2 to 4 times slower on V8, by inlining them where
  they are never optimized.
- **LLVM can do this too:** `swifttailcc` works for `wasm32` where `tailcc` is refused. It was up to 1.8 times faster on
  arithmetic. The user chose direct emission; it is only a second opinion if a result looks wrong.

## Where to look

- **resin:** `tsnl/resin`, branch `archive/main-v3`: `TextureHeap` and `LinearHeap` in `src/resin/draw_3d.py`,
  `sample_*_texture` in `draw_3d.wgsl`, and block encoders in `images_bcn.py`.
- **The back end of 10 December:** `git show 1ef83feb5:volute/wasm.py`, `runtime/src/*.ts` (WebGPU, DOM, JSPI, handles as
  `externref`) and `volute/dist.py` (bundles for Node and a page).
- **WebGPU on Node before:** #853, #859 (npm's `webgpu`, and `LD_LIBRARY_PATH` on NixOS), #868 (pictures), #1013.
- **The files here:** `wasm_emit.py` the emitter; `leaves.patch` the change to `anf_gen`; `wgsl.volute` the WGSL writer;
  `sample.wgsl` and `wtextures.volute` the texture heap; `host.mjs`, `gpu.mjs`, `gpunode.mjs` the hosts; `check.py`,
  `packages.sh`, `browser.py`, `gpupage.py` run things on Node and in browsers; `heapstress.mjs`, `heapspeed.mjs`, `raster.mjs` test the
  GPU by themselves.
