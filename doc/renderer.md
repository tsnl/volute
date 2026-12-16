
# A renderer on the graph

*The design of the renderer of 2026-12-15, written for `shader` (`doc/shader.md`): every shader is built by the host when it runs; there is no GLSL, no glslang and no checked-in SPIR-V. Names follow the `graph` branch at `f061d3e9f`, on #1145 and #1144, and R1 to R6, P1, P2a, P2b, P3a, P3b, P4 and P5 as built (§9). D1 commits this document and `doc/shader.md`; each later pull request keeps true what it touches, and takes the names it finds.*

## 0. The design on one page

A frame is one program of `graph`, compiled once by `graph_vulkan` and run once a frame.

```
params:    camera, frames since the last cut           state:  SVGF history, the camera before
constants: vertices, triangles, materials, sky, tree, clusters, cards
textures:  the scene's set of 4096 combined image samplers, bound by the passes that sample

  cluster keys ─▶ graph_vulkan.sort ─▶ order ─┐     radix passes
                                              ▼
  camera rays ──────────────▶ renderer.hits         raster pass: opaque clusters front to back,
       │                              │             then alpha-tested cards; reverse-Z depth
       │                              ▼ Flow(Hit) [H, W]
       └──────────────────▶ renderer.surfaces       pass: one shading path for every hit
                                      │ Flow(Surface) [H, W]
           ┌── bounce k = 0 .. B-1 ───┴─────────────────────────────────────────┐
           │  emission, random numbers, BRDF sample, roulette, Bounce   graph values, one kernel
           │  bvh.closest with the cards' cutout                         pass: the walk
           │  renderer.surfaces                                          pass
           └──────────────────────────┬─────────────────────────────────────────┘
                                      ▼
  demodulate ─▶ svgf: reproject, variance, five à-trous levels ─▶ next history (carried)
                                      ▼
  remodulate ─▶ tonemap ─▶ RGBA8 words: the picture, the program's output
```

1. **The rasterizer is the closest-hit query for camera rays.** It writes the `bvh.Hit` records traversal writes: a distance, barycentrics relative to the scene's corners, and the scene's triangle (§5.1). Reverse-Z D32 makes the result right in any order. Opaque triangles come first, in clusters of 64 sorted front to back, by a fragment shader that never demotes; cards come after, demoting below the cutoff. Rays test card alpha in traversal through a *cutout*.
2. **glTF's `doubleSided` holds for raster and rays**: single-sided back faces are culled in the raster (four draws, the cull mode set between them) and in traversal, as enlighten's ray queries did.
3. **One shading path**: the pass `renderer.surfaces` turns rays and hits into surfaces, for the first hit and every bounce. A miss is the sky.
4. **Light from emission and the sky, by BRDF sampling only**: enlighten's glTF metallic-roughness model (Lambert plus GGX, visible-normal sampling, a one-sample mixture pdf), a `Bounce` record per path and bounce, roulette from bounce 2, no NEE and no RIS.
5. **A function of values at places is graph values; the rest is a pass.** Camera rays, random numbers, BRDF sampling, throughput, roulette, SVGF, tonemapping and Morton codes are graph values, which also run on the host and are tested on all four runners. A loop with state, workgroup memory, rasterization, traversal or texture sampling is a pass: a custom operator whose shaders `shader` builds (the hits raster, `surfaces`, the walk, the radix sort, the LBVH's topology and refit). graph's own kernels are built by `shader` too: one SPIR-V writer.
6. **Buffers by device address, frames in flight.** A compiled program has a table of its buffers' addresses; every step gets the same 256 bytes of push constants: the table's address and the slots of its buffers (§3.5). The scene owns its textures' set (§3.6). One command buffer, the *body*, holds every step and is recorded once; each frame in flight has only what the host touches.
7. **The kernel language grows**: `f16` and `bf16` last; about 30 functions from `shader`'s table, with one meaning on host and GPU (+, −, × bit for bit outside f32's denormals) and their slopes; values worked out once per step; records stored; clamped gathers; buffers for values of no places; values carried between runs.
8. **Small packages**: `json`, `gltf`, `bcn`, `shader`, `bvh`, `svgf`, `renderer`, with `graph` and `graph_vulkan` grown; no `*_vulkan` split. No runner builds a shader compiler; `vulkan` loads its driver only when an instance is made, so host programs linking it run everywhere.
9. **CI finds GPU tests by tag** and runs them on Ubuntu's Mesa 25.2.8 under the validation layer. H3's cooperative test tries the kisak PPA's lavapipe, and a skip is a warning.

## 1. Goals and non-goals

**Goals.** A headless path tracer of still glTF scenes writing PNGs, on lavapipe in CI at 64×64 to 256×256 and on the RTX 5090 at 1080p. The flagship of `graph`: every stage a value or operator, graph-value stages tested on the host. Every shader a value of `shader`, built for the device and scene. Faithful to enlighten where it was good (BRDF and sampling, demote in the raster and a cutout in traversal, culling by `doubleSided`, SVGF); §10 names each departure. The user's alpha rule: opaque front to back, cards after with an alpha test, card alpha tested in traversal. Ready for a window: frames in flight, per-frame state apart from what is made once. Matrix products over every kind, on cooperative matrices where the device has them for the flow's own type. Small draft pull requests, each green, ordered for the earliest picture (§9).

| Not now | Instead |
| --- | --- |
| A window, swapchain, GLFW | Headless frames; §3.8 says where a window plugs in. |
| NEE, RIS, ReSTIR, sky importance sampling | BRDF sampling only; `bvh.occluded` is ready for light sampling. |
| A sky texture or sun | One sky radiance. |
| `BLEND` | Drawn as `MASK` at 0.5. |
| Animation, skins, morphs, instancing | Scenes flattened to world space under a one-level tree. |
| TAA, upscaling, motion vectors | SVGF reprojects by world position. |
| BC6H, BC7, KTX2 | BC1, BC3, BC4, BC5 through stb_dxt. |
| Hardware ray tracing in the frame | Compute traversal, which every device runs; queries and pipelines are `bvh`'s other tracers (S5, S6), used only where the device offers ray tracing (§10.34). |
| A host form of custom operators | Passes run on Vulkan; graph-value stages are tested on the host. |
| Quantized vertex attributes | `gltf` gives `f32`s and refuses KHR_mesh_quantization. |
| Overlapping frames' GPU work | Frames in flight overlap host and GPU (§3.8). |
| A staged syntax | Combinators over `lambda`; the syntax is a later design (§10.29). |

## 2. Packages

```
std ── json ── gltf ◀── images
images ── bcn ◀── @stb (stb_dxt), C glue
vulkan ── shader ── graph ──┬── graph_vulkan ──── bvh ──┐
                            └── svgf ───────────────────┤
                                                        ▼
                renderer ◀── gltf, bcn, images, and all of the above   (app/frames.volute)
@spirv_tools ── spirv_check   (tests only)
```

| Package | `deps` | Shaders it builds |
| --- | --- | --- |
| `json`, `gltf`, `bcn` | std; `json`, `images`; `images`, `:encoders` | — |
| `shader` | `vulkan`, for its formats | — |
| `graph` | `shader` | — |
| `graph_vulkan` | `graph`, `shader`, `vulkan` | graph's kernels, `raster`, passes, `sort` |
| `bvh` | `graph`, `shader`, `graph_vulkan` | the walk; the LBVH's topology and refit |
| `svgf` | `graph` | — |
| `renderer` | all of the above, `gltf`, `bcn`, `images` | the hits raster, `surfaces`, the cards' cutout |
| `spirv_check` | `@spirv_tools` | — |

The bridge initializes volk in `vkCreateInstance`, so `bvh`'s and `renderer`'s host tests run on all four runners; every test that makes an instance is tagged `["manual", "gpu"]` (§7). `std` gains `text.parse_f64` (R2) and `process.arguments` (R6); `images` mips and coverage (R4); `graph` the module `graph.vec`; `graph_vulkan` `graph_vulkan.sort`.

### Public APIs

Signatures only; `shader`'s names are written bare.

```volute
# std.text: the f64 nearest the decimal number all of `it` is; None for anything
# else, spaces, `inf`, `nan` and hex floats included (§6.1).
parse_f64 (it: Text) Option(f64)

# std.process: the command line, the program's name first, as UTF-8. The
# runtime's `main` (src/volute/runtime/main.c) hands it `argc` and `argv`; on
# Windows the runtime reads the UTF-16 command line.
arguments () {IO} Span(Text)
```

```volute
# json, as built
Json = enum { Null, Bool { value: bool }, Number { value: f64 }, String { value: Text }, Array { items: Span(Json) }, Object { members: Span(Member) } };
Member = struct { name: Text, value: Json };
parse (source: Text) Result(Json, Text)       # "at byte 812: a `,` or a `}`"
member (it: Json, name: Text) Option(Json)
items (it: Json) Span(Json)
number (it: Json) Option(f64)
string (it: Json) Option(Text)
```

```volute
# gltf, as built: each triangle primitive the default scene places, in the world.
Model = struct { placed: Span(Placed), materials: Span(Material), textures: Span(Texture), images: Span(images.Image(u8)), cameras: Span(Camera) };
Placed = struct {
  positions: Span(f32),   # 3 a vertex
  normals: Span(f32),     # 3 a vertex: flat where the file has none
  tangents: Span(f32),    # 4 a vertex: from uv gradients where the file has none
  uvs: Span(f32),         # 2 a vertex, TEXCOORD_0; 0 where none
  indices: Span(u32),     # 3 a triangle, counter-clockwise seen from its front
  material: usize,        # the default material, last, where the file names none
};
Material = struct {
  base_color: Arr(f32, 4), metallic: f32, roughness: f32,
  emissive: Arr(f32, 3),  # times KHR_materials_emissive_strength
  normal_scale: f32, alpha: Alpha, double_sided: bool,
  base_color_texture: Option(usize), metallic_roughness_texture: Option(usize),
  normal_texture: Option(usize), emissive_texture: Option(usize),
};
Alpha = enum { Opaque, Mask { cutoff: f32 }, Blend };
Texture = struct { image: usize, wrap_s: Wrap, wrap_t: Wrap };
Wrap = enum { Repeat, Clamp, Mirror };
Camera = struct { world: Arr(f32, 16), yfov: f32, aspect: Option(f32), znear: f32 };
read (path: Text) {Files} Result(Model, Text)
parsed (bytes: Span(u8), directory: Text) {Files} Result(Model, Text)
```

```volute
# images, as built: over stb_image_resize2
halved (image: Image(u8), srgb: bool) Image(u8)
mipmapped (image: Image(u8), srgb: bool) Span(Image(u8))
picked (image: Image(u8), channels: Span(usize)) Image(u8)              # [1, 2]: G and B into R and G
coverage (image: Image(u8), cutoff: u8) f32
with_coverage (image: Image(u8), cutoff: u8, wanted: f32) Image(u8)

# bcn, as built
Format = enum { Bc1, Bc3, Bc4, Bc5 };
encoded (image: images.Image(u8), format: Format) Span(u8)              # padded to whole blocks
block_bytes (format: Format) usize
```

`shader`'s interface is `doc/shader.md`'s.

```volute
# graph, new and changed. A kernel works on f16 and bf16 in f32 (§3.1).
Kind = enum { F32, F16, BF16, I32, U32 };
Data = enum { F32 { values: Span(f32) }, F16 { values: Span(f16) }, BF16 { values: Span(bf16) }, I32 { values: Span(i32) }, U32 { values: Span(u32) } };
number [T: Type] (value: T) {Element(T)} Flow(T)
place (dims: Span(usize), axis: usize) Flow(u32)
pack (T: Type, parts: Span(Value)) Flow(T)
# Clamped into each axis, coordinates read as signed; zeros from an axis of extent 0.
gather [T: Type] (data: Flow(T), at: Span(Flow(u32))) Flow(T)
shifted [T: Type] (image: Flow(T), rows: i32, columns: i32) Flow(T)
select [T: Type] (condition: Flow(u32), yes: Flow(T), no: Flow(T)) Flow(T)
lt, le, gt, ge, eq, ne [T: Type] (a: Flow(T), b: Flow(T)) Flow(u32)
minimum, maximum [T: Type] (a: Flow(T), b: Flow(T)) Flow(T)
abs, floor, sin, cos [T: Type] (it: Flow(T)) Flow(T)
pow [T: Type] (it: Flow(T), by: Flow(T)) Flow(T)
leading_zeros (it: Flow(u32)) Flow(u32)
convert [T: Type] (U: Type, it: Flow(T)) Flow(U)
bitcast [T: Type] (U: Type, it: Flow(T)) Flow(U)
# and % & | ^ << >> ~ on flows of i32 and u32
min_keepdim, min [T: Type] (it: Flow(T), axis: usize) Flow(T)
state (T: Type, slot: usize, dims: Span(usize)) Flow(T)
Carry = struct { state: Value, next: Value };
carry [T: Type] (state: Flow(T), next: Flow(T)) Carry
Shaped = struct { kind: Kind, shape: Span(usize) };
customs (op: Custom, inputs: Span(Value), made: Span(Shaped)) Span(Value)
# A sum of products in one folded step; 16-bit operands widened to f32 and the sum converted back (§3.12).
matmul [T: Type] (a: Flow(T), b: Flow(T)) Flow(T)
```

`gt_mask` stays, as `convert(T, gt(a, b))`, keeping its type for every kind. `Add(Flow(T), f32, Flow(T))` and kin stay, converted to the flow's kind for `f16` and `bf16`; integer scalars use `number`.

```volute
# graph.vec: vectors over flows of single numbers, each component once, in one kernel.
Vec3 = struct { x: Flow(f32), y: Flow(f32), z: Flow(f32) };
of (it: Flow(Arr(f32, 3))) Vec3
packed (it: Vec3) Flow(Arr(f32, 3))
parts (it: Vec3) Span(Value)
dot, cross, length, normalized, scaled, and Add, Sub, Mul, Div, Neg

# graph.program
Program = struct { buffers: Span(Buffer), steps: Span(Step), outputs: Span(View), carried: Span(Carried) };
Buffer = struct { count: usize, kind: Kind, source: Source };   # count at least 1
Source = enum { Param { slot: usize }, Const { values: Data }, State { slot: usize }, Made };
Carried = struct { state: usize, next: usize };
of (outputs: Span(Value)) Program                                    # carrying(outputs, [])
carrying (outputs: Span(Value), carried: Span(Carry)) Program        # G4
initial (program: Program) Span(Tensor)
shown (program: Program) Text

# graph.cpu
Ran = struct { outputs: Span(Tensor), state: Span(Tensor) };
run (program: Program, params: Span(Tensor)) Result(Span(Tensor), Text)   # a first run
run_after (program: Program, params: Span(Tensor), state: Span(Tensor)) Result(Ran, Text)
```

```volute
# graph_vulkan
Gpu = struct { physical_device: vulkan.PhysicalDevice, device: vulkan.Device, queue: vulkan.Queue, queue_family: u32 };
open () {IO} Gpu
Pipelines = struct { ... };                     # the cache, the pipeline layout, the texture set layout
pipelines (gpu: Gpu) {IO} Result(Pipelines, Text)
# The SPIR-V of every pipeline made so far, which tests check with spirv_check.
modules (pipelines: Pipelines) Span(Span(u32))
Given = struct { table: Address(Address(u32)), words: Arr(u32, 60) };   # every step's push constants (§3.5)
Texture = struct { format: vulkan.Format, width: u32, height: u32, levels: Span(Span(u8)), wrap_s: vulkan.SamplerAddressMode, wrap_t: vulkan.SamplerAddressMode };
Textures = struct { set: vulkan.DescriptorSet, images: Span(vulkan.Image), views: Span(vulkan.ImageView), samplers: Span(vulkan.Sampler) };
textures (gpu: Gpu, pipelines: Pipelines, images: Span(Texture)) {IO} Result(Textures, Text)
# `operator`, recorded where the set of `textures` is bound for its passes and drawings (V2).
sampling (textures: Textures, operator: Operator) Operator
compile (gpu: Gpu, pipelines: Pipelines, program: Program, operators: Span(Operator)) {IO} Result(Compiled, Text)
# What the host touches of each frame in flight, apart from what `Compiled` makes once (V3).
Frames = struct { compiled: Compiled, flights: Span(Flight) };
frames (compiled: Compiled, in_flight: usize) {IO} Frames
submit (frames: Frames, frame: usize, params: Span(Tensor)) {IO} Result(unit, Text)
outputs (frames: Frames, frame: usize) {IO} Span(Tensor)
run (compiled: Compiled, params: Span(Tensor)) {IO} Result(Span(Tensor), Text)   # a frame of one flight
```

```volute
# bvh. R5, as built:
Slot = struct { low: Vec3, link: u32, high: Vec3, count: u32 };
Triangle = struct { a: Vec3, id: u32, b: Vec3, flags: u32, c: Vec3, unused: u32 };
Ray = struct { origin: Vec3, t_min: f32, direction: Vec3, t_max: f32 }; # t_min at least 0
Hit = struct { t: f32, u: f32, v: f32, triangle: u32 };
tested = the(u32, 1);          # a hit counts only where the cut does not hold
single_sided = the(u32, 2);    # met only against (b - a) × (c - a)
none = the(u32, 4294967295);
Built = struct { slots: Span(u32), triangles: Span(u32) };
built (positions: Span(f32), corners: Span(u32), flags: Span(u32)) Built
Cut = Fn (triangle: u32, u: f32, v: f32) bool;   # whether a hit on a tested triangle does not count
closest_here (tree: Built, ray: Ray, cut: Cut) Hit
occluded_here (tree: Built, ray: Ray, cut: Cut) bool
brute_closest (positions: Span(f32), corners: Span(u32), flags: Span(u32), ray: Ray, cut: Cut) Hit

# bvh.walk. B1, as built: a tree as values, and the queries only a GPU answers.
Tree = struct { slots: Flow(Slot), triangles: Flow(Triangle) };
constant (tree: Built) Tree
# `cut` has R5's polarity, as Cut and Shading.cut do; it reads the words of the inputs the query is given.
Cutout = struct { name: Text, cut: Fn (hit: Rep(Hit), inputs: Span(Rep(Address(u32)))) {Sampling, Scope} Rep(bool) };
plain = Cutout { name = "plain", cut = ... };     # no hit is cut
closest (tree: Tree, rays: Flow(Ray), cutout: Cutout, inputs: Span(Value)) Flow(Hit)     # "bvh.closest.<name>"
occluded (tree: Tree, rays: Flow(Ray), cutout: Cutout, inputs: Span(Value)) Flow(u32)    # "bvh.occluded.<name>"
operators (cutout: Cutout, textures: graph_vulkan.Textures) Span(graph_vulkan.Operator)

# bvh.grown. B2, as built: an LBVH grown on a GPU (§5.3), which bvh.walk walks; of no triangles, `built`'s tree.
tree (positions: Flow(Arr(f32, 3)), corners: Flow(Arr(u32, 3)), flags: Flow(u32)) Tree
operators () Span(graph_vulkan.Operator)     # its step, "bvh.grown", and the sort's

# bvh.tracers: the tracers of doc/shader.md, the walk (B1, as built), queries (S5), pipelines (S6).
# How a stage samples: a fragment stage by derivatives, any other at a level of its own.
Sampling = struct { sampled: Fn (texture: Rep(u32), uv: Rep(Arr(f32, 2))) {Scope} Rep(Arr(f32, 4)) };
Nodes = struct { slots: Address(Slot), triangles: Address(Triangle) };
Shading (P: Type) = struct {
  any: bool,
  cut: Fn (hit: Rep(Hit), ray: Rep(Ray), sent: Rep(P)) {Sampling, Scope} Rep(bool),
  hit: Fn (hit: Rep(Hit), ray: Rep(Ray), sent: Rep(P)) {Sampling, Scope} Rep(P),
  missed: Fn (ray: Rep(Ray), sent: Rep(P)) {Scope} Rep(P),
};
Tracer (P: Type) = struct { traced: Fn (state: State, ray: Rep(Ray), sent: Rep(P)) {Scope} After(P) };
trace [P: Type] (state: State, ray: Rep(Ray), sent: Rep(P)) {t: Tracer(P), Scope} After(P)
# Installs level-0 Sampling for the shading it calls: its loops are not uniform.
with_walk [P: Type, A: Type, E: Type] (nodes: Rep(Nodes), shading: Shading(P), action: Fn () {E | Tracer(P) | Scope} A) {E, Scope} A
```

```volute
# svgf, as built (F1, and P4's mix, §4.6)
History = struct { color: Arr(f32, 3), moments: Arr(f32, 2), length: f32, position: Arr(f32, 3), normal: Arr(f32, 3), material: u32 };
Guides = struct { position: vec.Vec3, normal: vec.Vec3, depth: Flow(f32), material: Flow(u32), hit: Flow(u32) };
Filtered = struct { color: vec.Vec3, history: Flow(History) };
filtered (illumination: vec.Vec3, guides: Guides, history: Flow(History), previous_view_projection: Flow(Arr(f32, 16)), fresh: Flow(u32)) Filtered
```

```volute
# renderer. P1 to P5, as built: a model's scene, a camera, its rays, their hits, the clusters
# front to back, the surfaces there, a frame of their albedo, and frames of paths traced from
# them and filtered.
Scene = struct {
  vertices: Span(Vertex), triangles: Span(Arr(u32, 4)), materials: Span(Material), sky: Arr(f32, 3),
  tree: bvh.Built,             # flagged tested and single-sided
  opaque: Span(u32),           # opaque triangles in leaf order, single-sided first, 64 a cluster, each side padded with bvh.none
  spheres: Span(Arr(f32, 4)),  # each cluster's: the middle of its corners' box, and the farthest corner's distance
  cards: Span(u32),            # in leaf order, single-sided first
  sides: Sides,
  textures: Span(Texture),     # slot 0 white, slot 1 a flat normal, then each texture the materials read, once (§6.3)
};
Vertex = struct { position: Arr(f32, 3), normal: Arr(f32, 3), tangent: Arr(f32, 4), uv: Arr(f32, 2) };
Material = struct { base_color: Arr(f32, 4), emissive: Arr(f32, 3), metallic: f32, roughness: f32, normal_scale: f32, cutoff: f32, textures: Arr(u32, 4) };
Sides = struct { clusters: usize, cards: usize };     # how many are single-sided; they come first
Texture = struct { format: TextureFormat, width: u32, height: u32, levels: Span(Span(u8)), wrap_s: gltf.Wrap, wrap_t: gltf.Wrap };
TextureFormat = enum { Bc1Srgb, Bc3Srgb, Bc5 };
scene (model: gltf.Model, sky: Arr(f32, 3)) Scene
Settings = struct { width: usize, height: usize, bounces: usize, exposure: f32 };
Camera = struct {
  position: Arr(f32, 3), spread: f32, right: Arr(f32, 3), tan_half_width: f32,
  up: Arr(f32, 3), tan_half_height: f32, forward: Arr(f32, 3), near: f32,
  view_projection: Arr(f32, 16),
};
camera (eye: Arr(f32, 3), target: Arr(f32, 3), up: Arr(f32, 3), yfov: f32, settings: Settings) Camera
camera_numbers (camera: Camera) Tensor        # dims [32], as graph.param(Camera, 0, []) is
# What the hits, surfaces and walks read of a scene, each a record at a place as std.reflect lays it
# out, and the tree (P3b). A texture's size is the base-2 log of how many texels a unit of uv spans in it,
# were it square (§4.3). `sides` is the operator's, not a value's (§4.2); `front_to_back` reads it and the
# spheres from the `Scene` (P5).
Constants = struct {
  vertices: Flow(Vertex), triangles: Flow(Arr(u32, 4)), materials: Flow(Material), sizes: Flow(f32),
  sky: Flow(Arr(f32, 3)), opaque: Flow(u32), cards: Flow(u32), tree: walk.Tree,
};
constants (scene: Scene) Constants
records [T: Type] (items: Span(T)) Flow(T)    # a record at each place, as `constants` makes them (P3b)
camera_rays (camera: Flow(Camera), settings: Settings) Flow(bvh.Ray)
# The clusters' places as `hits` draws them, the single-sided first, each side front to back (P5).
front_to_back (it: Scene, camera: Flow(Camera)) Flow(u32)
hits (scene: Constants, camera: Flow(Camera), order: Flow(u32), settings: Settings) Flow(bvh.Hit)
Surface = struct {
  position: Arr(f32, 3), hit: u32, geometric: Arr(f32, 3), roughness: f32,
  normal: Arr(f32, 3), metallic: f32, albedo: Arr(f32, 3), material: u32,
  emission: Arr(f32, 3), t: f32,
};
surfaces (scene: Constants, rays: Flow(bvh.Ray), hits: Flow(bvh.Hit), spread: Flow(f32)) Flow(Surface)
# A frame from the camera, param 0: each pixel's albedo and emission, the sky where its ray meets nothing,
# as words of 8-bit sRGB by `tonemap.srgb_words`; P3b's `frame` took its place in the app.
albedo_frame (scene: Scene, settings: Settings) Flow(u32)
textures (gpu: graph_vulkan.Gpu, pipelines: graph_vulkan.Pipelines, scene: Scene) {IO} Result(graph_vulkan.Textures, Text)
# How Vulkan works out the hits of a scene whose clusters and cards are of `sides`, the surfaces, sampling
# `textures`, the walks of the tree with the cards' cutout (P3b), and the sort of the clusters (P5).
operators (sides: Sides, textures: graph_vulkan.Textures) Span(graph_vulkan.Operator)

# P3b and P4, as built: the paths (§4, §4.4, §4.5) and their filter (§4.6).
Frame = struct { picture: Flow(u32), radiance: Flow(Arr(f32, 3)), filtered: Flow(Arr(f32, 3)), carried: Span(Carry) };
frame (scene: Scene, settings: Settings) Frame                  # the camera, param 0; the frame's number, param 1
params_of (camera: Camera, frame: usize) Span(Tensor)           # what frame `frame` is given
# The light, whose first surfaces are `first`, demodulated, filtered and remodulated (P4).
filtered (light: vec.Vec3, first: Flow(Surface), history: Flow(svgf.History), before: Flow(Camera), index: Flow(u32)) svgf.Filtered
Bounce = struct { ray: bvh.Ray, throughput: Arr(f32, 3), radiance: Arr(f32, 3) };
Incoming = struct { direction: vec.Vec3, throughput: vec.Vec3, radiance: vec.Vec3 };
bounced (surface: Flow(Surface), incoming: Incoming, frame: Flow(u32), k: usize) Flow(Bounce)
# The walk of the tree with the cards' cutout, `cards`, which reads the vertices, triangles and materials.
closest (scene: Constants, rays: Flow(bvh.Ray)) Flow(bvh.Hit)
```

P3b departs from the plan's names three times: `cards` is the renderer's own, and `closest` the query it makes, which `agreement_test` calls too; there is no `compiled`, since `operators` gives the walk's passes too and a caller compiles what it wants of a frame, the app its picture and the tests its radiance; and `Frame` had no `carried` until P4. P4 adds `Frame.filtered`, the light filtered before it is tonemapped, which `cornell_test` reads, and `filtered`, which `frame` calls and `stages_test` runs on the host; a caller compiles a frame with `program.carrying(outputs, frame.carried)`. `bvh.walk` exports `Tree`, which `Constants.tree` is. P5's `front_to_back` takes the `Scene`, where the plan gave it the `Constants`: its keys read the spheres and `sides`, which no shader reads, so `Constants` does not gain the spheres.

```volute
# renderer.random, renderer.brdf and renderer.tonemap. P3a, as built: graph values (§4.5, §4.7).
pcg (it: Flow(u32)) Flow(u32)
seeds (frame: Flow(u32), height: usize, width: usize) Flow(u32)        # pcg(x + y·W + frame·9781)
uniform (seed: Flow(u32), bounce: usize, dimension: usize) Flow(f32)   # u(k, d)
# What the BRDF reads of a patch of a surface, its normals turned toward the view.
Patch = struct { normal: vec.Vec3, geometric: vec.Vec3, albedo: vec.Vec3, metallic: Flow(f32), roughness: Flow(f32) };
Sample = struct { direction: vec.Vec3, weight: vec.Vec3, pdf: Flow(f32) };
sampled (it: Patch, view: vec.Vec3, random: Arr(Flow(f32), 3)) Sample
cosine (normal: vec.Vec3, first: Flow(f32), second: Flow(f32)) vec.Vec3   # the diffuse lobe's direction
tonemapped (color: vec.Vec3, exposure: f32) Flow(u32)
srgb_words (color: vec.Vec3) Flow(u32)   # tonemapped's last stage, which albedo_frame writes by (P2b)
```

`sampled` reads a `Patch`, not a `Flow(Surface)`: `renderer`, whose paths call it, imports `renderer.brdf`, which so cannot name `renderer.Surface`. `bounced` makes a `Patch` of a surface's fields (P3b).

`packages/renderer/app/frames.volute` runs as `frames SCENE COUNT [WIDTH HEIGHT]`, 256 by 256 where no size is given: it reads its arguments with `std.process.arguments` and compiles a `frame`'s picture at 4 bounces, carrying its states (P4), from the file's first camera or one framing the scene, which looks at the middle of the box around the scene's vertices from above it, in front and to the right, as near as it can be and see all of the sphere around the box (P2b); it submits frame f with `params_of(camera, f)` to `graph_vulkan.frames(compiled, 2)`, two in flight, and once it has, writes frame f − 1 to `frame_000.png` and on, in the directory it runs in (P3b). P2b's app wrote one `albedo_frame` to a PICTURE that it was given.

## 3. What `graph` and `graph_vulkan` gain

### 3.1 Numbers of every kind

**Functions** are `shader`'s table, with any number of operands and a result kind that follows from them; GPU-undefined results are defined once (`doc/shader.md`). graph's `Function` is that table from G1b; G2 gave the front end §2's functions, on flows of `f32`, `i32` and `u32`. A comparison gives a `u32` 1 or 0, `u32(lt(a, b))` in an element, and a choice's condition is `bool(c)` there, which shader's constructors fold back to the comparison. `Select` holds `yes, no, condition`, so its slopes are the first two.

**Exact float arithmetic.** The writer decorates `OpFAdd`, `OpFSub` and `OpFMul` `NoContraction` and declares `SignedZeroInfNanPreserve` for f32, so +, − and × agree with the host bit for bit, NaN, infinities and −0 included, except at denormals, which neither lavapipe nor the 5090 preserves and either may flush. Division, roots and transcendentals keep Vulkan's precision (§8.1).

**On the host**, `graph.cpu` orders a step's element once with `shader.ordered` and works its nodes out at each place with `shader.evaluated`, one number per node, so a shared node is worked out once, as on a GPU. A buffer there is its words, each read as the kind of the view that loads it (G2).

**`f16` and `bf16`** are the language's types from H1, lowered to LLVM `half` and `bfloat`; H2 makes them kinds.
- `Data` gains `F16` and `BF16`; buffers of them have 2-byte elements, loaded and stored as 16-bit integers (`storageBuffer16BitAccess`, `shaderInt16`).
- A kernel works in f32: it widens what it loads and rounds every function's result to that function's kind, on both back ends, so a value means the same whether it has a buffer or not. f16 rounds by `OpFConvert` (`shaderFloat16`); bf16 by integer round-to-nearest-even, `(b + 0x7fff + ((b >> 16) & 1)) >> 16`, NaN kept as `0x7fc0`, so elementwise bf16 needs no extension. f32 has the precision for this to equal the narrow IEEE operation, so the back ends agree but where a GPU's `OpFConvert` does not round to nearest even: f16 within one unit there.
- A fold of a 16-bit kind keeps its running value in f32 and rounds once, when it stores; its element is rounded as any value.
- `matmul` of 16-bit operands widens them to f32 before it multiplies: `convert(T, sum(convert(F32, a) · convert(F32, b)))`. Each product is exact, the sum is f32's, and the conversion back is the one rounding (§3.12).
- A struct may not mix 2- and 4-byte numbers; the program ends where such a flow is made.

**The front end** gains §2's functions and `% & | ^ << >> ~` on integer flows (G2, built); `Op.Fill` becomes `Fill { bits: u32 }`, of the node's kind, and `place` is an `Op.Place { axis }`, which a step's element holds as shader's leaf of the same name. A fold stays of `f32`s.

**Slopes.** Every function keeps `slopes`, one per operand; "none" is `span.empty()`, and an integer operand or result passes none.

| Function | Slope of each operand from `adjoint` |
| --- | --- |
| `Add Sub Mul Div Neg Sqrt Exp Log Tanh` | as now |
| `Sin`, `Cos` | `adjoint · cos(x)`; `−adjoint · sin(x)` |
| `Pow(x, y)` | `adjoint · y · pow(x, y − 1)`; `adjoint · out · log(x)` where `x > 0`, else 0 |
| `Min`, `Max` | to the operand chosen, by `select` on its condition |
| `Abs` | `select(x ≥ 0, adjoint, −adjoint)` |
| `Select` | `select(c, adjoint, 0)` to `yes`, `select(c, 0, adjoint)` to `no` |
| `Floor`, comparisons, `Rem`, bits, `LeadingZeros`, `Bitcast`, integer `Convert` | none |
| `Convert` between floats | the slope converted back (H2; G2 has one float kind) |

### 3.2 Kernels: worked out once, storing records, reading anywhere

```volute
Step = enum {
  Kernel { filled: usize, grid: Span(usize), loads: Span(View), element: shader.Value, fold: Option(Folding) },
  Custom { filled: Span(View), op: Custom, inputs: Span(View) },
};
View = struct { buffer: usize, kind: Kind, offset: usize, dims: Span(usize), pitch: Span(usize) };
```

1. **A step's element is a value of `shader`**, worked out once at a place. Its leaves are `Input { slot }`, the same over coordinate values for a gather, and `Place { axis }`; graph_vulkan substitutes loads and coordinates, `graph.cpu` numbers.
2. **Which values have buffers.** Sources (params, constants, states) do. Any other value has one only where something reads it as one: wanted, carried, an operator's input, a product's operand, gathered data, a fold, a pack, or a view no pitch can say. Every other value is worked out once in each step that uses it. This replaces today's `uses` rule and keeps BRDF sampling to one kernel a bounce instead of some forty. The rule for graph code: **pack what a stage makes into one record**, so later stages read its fields as views.
3. **A view of a function is pushed into its operands** where it is made, so viewing a computed value makes no buffer; a field of a gather is a gather of the field; a field of a pack is a view of the pack's buffer, not the part, which would work the stage out again.
4. **A step may store several words at a place**: `pack(T, parts)`, one part per number of `T`. Rays, guides, bounce records and SVGF levels are packs.
5. **A load has coordinates**: at the place, or where a gather's `at` says, each clamped into its axis on host and GPU alike, read as signed, so `bvh.none` reads row 0, which code then selects away. `shifted` is a gather at a fixed offset.

A fold stays its step's property, of `f32`s; `Folder` gains `Min`, from +∞. A fold of other kinds, from its function's identity, waits for a stage that needs one.

**Values of no places** (`cards` of a scene without cards, `opaque` of one of cards alone, an empty sort) still have a buffer of one element that nothing reads, their views of extent 0, so Vulkan never sees size 0. A step of no places does nothing; graph_vulkan leaves out its dispatch and any copy of nothing. A fold over an empty axis gives its start; a gather from an axis of extent 0 is a fill of zeros, decided while building; a sort of 0 or 1 pairs is the pairs. An operator reads counts from `Bound.dims`, never a buffer's size: the views a custom step fills give them, each the whole of its buffer (G3c).

**Slopes of the new values.** `place`, `number`, `state` are sources: none (no slope passes between runs). A `pack` of one float kind gives each part its word's slope, and a `field` of it passes its slope to the parts that made its words. A view changing kind traps; `gather` and `shifted` trap until a scatter-add exists; customs trap; `min` shares as `max`; `matmul` is a multiply and a sum.

**As built (G3a):** points 2 to 4, values of no places and the slopes of packs. A pack's element is a shader composite of its parts, a struct of their words, which `graph.cpu` and graph_vulkan store one after another at a place; a step stores one word but for a pack. A view of a function is pushed into its operands as the view is made, and a view of one as another kind is its bitcast, which passes no slope rather than trapping, so a view of a computed value is a view of no buffer; a view of anything else stays a view of its buffer. `matmul` takes its operands through a reshape that nothing pushes into, so each is a buffer, worked out once rather than once for each row or column of the other. A reshape of a view whose numbers are not one after another keeps its pitches where it only adds or drops axes of extent 1, so a field of a struct is a view, copied nowhere. The lowering keeps what each value is in a step's element, so a value used twice in a step is made once.

**As built (G3b):** point 5, `Folder.Min`, and the slopes of `place`, `gather` and `min`. A gather is an `Op.Gather` of its data and a place along each of the data's axes, each of the grid's clamped as the graph is made, `min(u32(max(i32(at), 0)), extent − 1)` in graph values, and each of a record's own numbers where the place is; so a view of a gather is pushed into its places, as one of a function is into its operands, and a field of the records gathered reads that field alone from their buffer. A view of a place is a place, a slice's start more, or 0 along an axis of 1. In a step's element a gather is `Input { slot }` over its places, which `shader.evaluated` hands `graph.cpu` worked out and graph_vulkan reads at; its data is a buffer, viewed with any pitch.

**Dispatch** past 65535 workgroups is 2-D (c3ea09540), and `numbers_test` runs a step past that line; kernels built by `shader` and passes keep the rule. 1080p is 32,400 groups of 64.

**SPIR-V.** graph's kernels are compute stages of `shader` (G1a), which `shader.spirv` writes, as it writes every pass's. A test that compiles a program checks every module through `graph_vulkan.modules(pipelines)` with `spirv_check` (C1).

### 3.3 Structs of several kinds

A struct of 4-byte numbers of several kinds (`Hit`, `Slot`, `Triangle`, `Material`, `Surface`, `History`) is a flow of `U32` words. `field` gives a view of the field's kind, `cast` between types of one size a view of another; neither copies. On the host, an output viewed as another kind is reinterpreted bit for bit; params and outputs of such structs are `Data.U32` words. G2 built it: a view of another kind is an `Op.Cast`, and a `View` holds its kind, which a step's input takes. Since G3a a field is a view even where its numbers are not one after another, and a field of a function of numbers is that function of the fields of what it is of, taken as bits where the kind changes.

### 3.4 Values given per run, and carried

A camera is `graph.param(Camera, 0, [])`, stretched to every pixel by views of pitch 0; the frames since the last cut are `graph.param(u32, 1, [])`. `camera_numbers` lays a camera out in `Camera`'s field order, which a test checks against `reflect.of(Camera)`.

**Carried** (G4): `graph.state(T, slot, dims)` is what the run before gave that slot's carry, zeros at first. `program.carrying(outputs, carried)` takes `Carry { state, next }` pairs; each `next` is a whole buffer, and a state and next of different shape or kind end the program. On the host `cpu.run_after` gives `Ran { outputs, state }`; on Vulkan each state is a buffer zeroed at compile, and the body's end copies each next into it. The host never writes state. The renderer carries the SVGF history (`state(svgf.History, 0, [H, W])`) and the camera before (`state(Camera, 1, [])`). History is unused where the frame number is 0, which the host sets at a cut.

**As built (G4).** `of(outputs)` is `carrying(outputs, [])`, and `cpu.run(program, params)` is a first run, `run_after` from `initial`, so neither changed for its callers. A run reads each state as it began, on both back ends: an output that views a state's buffer is first copied to one of its own, and so is a next that is not a whole buffer or is a state's, so two states may swap. `initial` gives each slot's zeros as one axis; `Ran.state` has each carried slot's next and the rest as given. `program.shown` writes a carry as `%0 <- %2 for the next run`. Until V3, `graph_vulkan.run` refused a program with a state.

### 3.5 Buffers by address, and the push words

`compile` makes every buffer with `SHADER_DEVICE_ADDRESS` usage from memory allocated with the device-address flag, asks each address once, and writes a **table**: for each slot, its address and its own count of words, an `Address(u32)`, written once at compile. A slot is the buffer's index in `Program.buffers`, always; pooling (V5) keeps it, and gives the entry the address of the memory it shares with its own count (§3.7), so a load past a value's end gives zero with or without pooling. No descriptor sets of buffers: lavapipe caps one at 128 MiB, and a 1080p `Surface` buffer is about 166 MB. `Compiled` holds the table, as it holds every buffer: the bridge destroys what nothing holds, and no command names a buffer reached only by its address (V1 found the table freed under a running body). Its entries, and the table's address in `Given`, are written as `reflect.bytes_of` lays an `Address` out, the layout a shader reads.

Every step, kernel or pass, gets `graph_vulkan.Given = struct { table: Address(Address(u32)), words: Arr(u32, 60) }`:

| Push word | What |
| --- | --- |
| 0 | the slot of the buffer filled, or of the first |
| 1 | its number of places |
| 2 … 2 + n − 1 | the slots of the n buffers it reads, in order |
| after them | the slots of other buffers it fills, then a pass's own numbers |

A kernel's shapes, offsets and pitches are constants of its shader; its slots come from push words, so steps differing only in buffers share a pipeline (`surfaces` and the walk, once each for all bounces), which the cache, keyed by a pipeline's stages, makes once. A pass's numbers past word 59 are an error, and a step of no places records nothing. **One pipeline layout** (S2c), the texture set's layout and the 256 bytes, is owned by `Pipelines`, so a pipeline serves any program.

**What `open` turns on** (K1), as per-feature structs, which R1 generated; the spec forbids mixing them with `Vulkan11/12/13Features` (VUID-VkDeviceCreateInfo-pNext-02830, pNext-06532). `open` picks the first device with every one:

| Struct or list | Members |
| --- | --- |
| core `PhysicalDeviceFeatures` | `shaderInt64`, `shaderInt16`, `textureCompressionBC`, `geometryShader` (`PrimitiveId`), `fragmentStoresAndAtomics`, `shaderSampledImageArrayDynamicIndexing` |
| `BufferDeviceAddressFeatures`; `DescriptorIndexingFeatures`; `ScalarBlockLayoutFeatures` | `bufferDeviceAddress`; `shaderSampledImageArrayNonUniformIndexing`; `scalarBlockLayout` |
| `VulkanMemoryModelFeatures` | `vulkanMemoryModel`, `vulkanMemoryModelDeviceScope` |
| `ShaderDemoteToHelperInvocationFeatures`; `SubgroupSizeControlFeatures` | `shaderDemoteToHelperInvocation`; `subgroupSizeControl`, `computeFullSubgroups` |
| `DynamicRenderingFeatures`, `Synchronization2Features` | as now |
| `16BitStorageFeatures`, `ShaderFloat16Int8Features` | `storageBuffer16BitAccess`, `shaderFloat16` |
| `AccelerationStructureFeaturesKHR`, `RayQueryFeaturesKHR`, `RayTracingPipelineFeaturesKHR`, with `VK_KHR_deferred_host_operations`, `VK_KHR_acceleration_structure`, `VK_KHR_ray_query` and `VK_KHR_ray_tracing_pipeline` (picture.volute's `ray_extensions` and ray query) | `accelerationStructure`, `rayQuery`, `rayTracingPipeline`: only where the device lists them, since ray tracing is not required (§10.34) |
| `CooperativeMatrixFeaturesKHR`, `ShaderBfloat16FeaturesKHR`, with their extensions | `cooperativeMatrix`; `shaderBFloat16Type`, `shaderBFloat16CooperativeMatrix`: only where the device lists them |

Properties are asked where they are needed, never carried in `Gpu`: `SubgroupSizeControlProperties` for required sizes and local-size limits, `FloatControlsProperties` for `SignedZeroInfNanPreserve`, which `pipelines` requires (lavapipe 26.2.5 and the 5090 have it; neither preserves f32 denormals). Limits that bind, each an error naming it: push word 59; local size, subgroup rules, eight attachments, workgroup memory; more than 4096 textures, or a device below 4096 in `maxPerStageDescriptorSamplers`, `maxPerStageDescriptorSampledImages`, `maxDescriptorSetSamplers` or `maxDescriptorSetSampledImages`.

### 3.6 Textures: the scene's set

Textures are not graph values. `graph_vulkan.textures` (V2) makes a scene's at load: device-local images in `GENERAL` with their levels as mips, filled from one staging buffer; one sampler per pair of wrap modes, linear filtering and mips, `maxLod` unclamped. The set has one binding of 4096 `COMBINED_IMAGE_SAMPLER`s, for every stage: texture i at element i, white after, so every element is written and no partial binding, update-after-bind or extension of `DescriptorSetLayoutCreateInfo` is needed; its layout is every scene's. A shader clamps an index to 4095 and marks it `NonUniform`. It is written at load and dropped after the last frame reading it, so nothing changes in flight. The hits raster's card pipeline, `surfaces` and the walk with the cards' cutout bind it; kernels and other passes bind nothing; `compile` takes no textures. Images rendered into are an operator's own.

**As built** (V2). A `Texture` is BC1, BC3, BC4 or BC5 blocks, UNORM or sRGB where Vulkan has both, or RGBA8; white is a 1×1 RGBA8 texture after the scene's, with its own repeating sampler. `textures` gives an error naming the texture whose format is not one of these, whose levels are none or more than its texels have, or whose level has other bytes than its texels take, and where there are more than 4096; it lays each level 16-byte aligned in staging and waits for the copies. `Textures` keeps the images, views and samplers it owns, so they last as long as it does. `graph_vulkan.sampling(textures, operator)` binds the set with the one layout at the compute and graphics bind points and then records `operator`, so a `pass` or a `raster` operator samples unchanged. In `shader`, `sampled_at(texture, uv, level)` samples at a level in any stage, scheduled as a load is, and `sampled(texture, uv)` at the level the derivatives give, which asks for `Derivatives` and takes its region's start as `ddx` does; each clamps the index to 4095, and the writer marks an index that is not a constant `NonUniform` (doc/shader.md's Write). `shader.texture_count`, 4096, is the one number both packages use.

### 3.7 Memory

V3 moved what the GPU reads each frame to device-local memory, keeping host-visible memory for staging and readback; before it, params, constants, outputs and the table were host-visible (e2e925f9c). `memory_for` takes flags in order of preference.

| Buffer | Memory | Written | How many |
| --- | --- | --- | --- |
| `Const`, the table | device-local | once, from staging | one |
| `Param` | device-local | each frame's upload | one |
| `State` | device-local, zeroed by `cmd_fill_buffer` | the body's copy | one |
| `Made` | device-local, pooled by liveness | its step | one |
| params' staging | host-visible, coherent | the host | per flight |
| readback | host-visible, coherent, cached where offered | each download | per flight |

**As built (V3).** Every buffer of the program and the table is device-local. A constant and the table are each copied from a staging buffer of their own, dropped once the setup is done. A flight's staging is a buffer for each param's buffer, and its readback one for each buffer that an output views, whole, so nothing is laid out at offsets; each is its own allocation. V5 pools made buffers.

**Pooling** (V5): steps run in order with a barrier after each, so a made buffer whose last reader has run lends its memory to a later one of at most its size; outputs and carried nexts never lend. `compile` notes last readers and gives out memory first-fit. Each value keeps its slot, its entry holding the shared address and its own count. At 1080p a bounce makes about 380 MB, so four bounces hold some 1.5 GB without pooling.

**As built (V5).** `graph_vulkan.lenders(program)` says, for each buffer, the buffer whose memory it is in, its own where it lends: over the steps in order, a buffer that a step fills borrows the first memory lent so far that holds as many words and whose last reader is an earlier step, or lends its own, the memories in the order lent. A buffer's last reader is the last step that reads or fills it, and is past every step for an output or a next; no step fills a param, a constant or a state, so each keeps memory of its own. An output or a next may borrow, but then lends to none. A memory is made for its lender, as large as the lender's buffer needs, so each borrower, of no more words, fits; every value keeps a `VkBuffer` of its own size bound to the start of the memory, so its slot's entry is that buffer's address, the memory's, with its own count, and an operator is handed a buffer of the value's own size. `pooling_test` finds a chain of 100 made values in 192 words where they took 6,464, a state carried five frames in 320 where it took 768, both as the host does, and a pass reading past a value's end in its lender's memory finding zeros; letting a step fill the memory it reads, or giving an entry its lender's count, makes those differ. Sponza's filtered frame at 720p, 52 buffers in 34 steps, holds its buffers in 404 MB, 28 memories, where they took 1,068 MB (865 MB where 2,358 at 1080p); on the 5090 the process takes 605 MiB of device memory where it took 1,239, its pictures are the same bit for bit, and a frame takes the same 10.5 to 10.8 ms.

### 3.8 Frames in flight

Made once: the layouts and pipelines (`Pipelines`); the textures, samplers and set (the scene); every buffer and the table (`Compiled`); operators' images; **the body**, one command buffer of every step and the state copies, recorded once with `SIMULTANEOUS_USE`. In each flight (frame `f` uses `f % in_flight`): params' staging, readback, an **upload** command buffer (barrier, staging → params), a **download** one (barrier, outputs → readback, barrier to host), and a fence made signalled.

`compile` makes the buffers and table, submits a setup that copies constants and the table and zeroes states, and records the body (operators make their pipelines through the cache); `frames(compiled, in_flight)` makes the flights. `submit(frames, frame, params)` checks the params, waits for and resets its flight's fence, writes the params, and submits `[upload, body, download]`. `outputs` waits and reads; read a frame's outputs before frame + `in_flight` is submitted. `run(compiled, params)` is frame 0 of frames of one flight.

**As built (V3).** The plan had `compile` take `in_flight` and `Compiled` hold the flights; `Frames` holds them instead, beside the `Compiled` that it runs, so what is made once and what each flight has are two values, and `compile` and `run` kept their signatures and every caller. The params are checked before the fence is waited for, so a frame given wrong params is not run and its flight runs the next. The setup submits without a fence and waits for the queue. `run` makes its flight each time it is called, and a program's states carry from one `run` to the next, as from one frame to the next. `frames_test` runs eight frames three in flight, carrying a count, a sum of the params and two `u32` states that swap, a param and three states read back, and a refused frame, against `graph.cpu.run_after`, on lavapipe and the 5090 under the layer with its synchronization checks.

**Where this departs from the brief**, which lists params, history, command buffers and descriptor sets as per-frame: history is made once, since each frame reads what the one before wrote; param buffers are made once, each flight staging into them in queue order; one table and the scene's one set; one body. These hold because every command buffer begins with a barrier from all before it (§3.9): flights overlap host and GPU, not two frames' GPU work. If frames ever overlap on the GPU, each flight gains its made and param buffers, a table and a body; states stay one, a semaphore ordering them.

**The bridge rule** (R1): a fence given to a submit holds what the queue runs until the fence is reset; without one the queue holds it; an unsignalled fence waits before it is destroyed; `vkWaitForFences` waits with timeout 2^64 − 1.

**A window, later**: a `window` package over GLFW; `open` takes extensions; each flight gains acquire and present semaphores and a copy of the picture into the acquired image, recorded once per swapchain image. A resize rebuilds and recompiles; the cache makes no pipeline twice.

### 3.9 Recording and synchronization

Every command buffer begins with a full barrier, from all commands and writes to all commands, reads and writes. The body: that barrier; for each step a kernel (bind, push `Given`, 2-D dispatch) or the operator's record, then a full barrier; then each carried next copied into its state. Copies of no bytes and steps of no places are left out everywhere. The barrier after every step is kept: correct, in one place, and frames are serial anyway; finer barriers change no interface. An operator records its own barriers between passes with `written_through`. As built (V3), `begun` records the first barrier, also in the setup and in the textures' upload, and every buffer has a word at least, so no copy is of no bytes.

### 3.10 Operators and passes

```volute
Operator = struct {
  name: Text,
  record: Fn (it: Recording, inputs: Span(Bound), filled: Span(Bound)) {IO} Result(Recording, Text),
};
Recording = struct { gpu: Gpu, commands: vulkan.CommandBuffer, pipelines: Pipelines, table: Address(Address(u32)) };
Bound = struct { buffer: vulkan.Buffer, slot: u32, dims: Span(usize) };
Pass = struct { shader: shader.Shader, own: Span(u32), places: usize };
pass (name: Text, built: Fn (inputs: Span(Bound), filled: Span(Bound)) Pass) Operator
# For an operator of several passes, as the sort (V4): a pass recorded, the barrier between
# passes, and the subgroups that its shaders are built for.
dispatched (it: Recording, pass: Pass, inputs: Span(Bound), filled: Span(Bound)) {IO} Result(Recording, Text)
written_through (commands: vulkan.CommandBuffer) {IO} unit
subgroups_of (gpu: Gpu) Subgroups
# For an operator that binds its own pipeline, as raster does (S3):
bind (gpu: Gpu, pipelines: Pipelines, commands: vulkan.CommandBuffer, stages: Span(shader.Shader), pushed: Span(u8)) {IO} Result(Pipelines, Text)
given_for (it: Recording, places: usize, inputs: Span(Bound), filled: Span(Bound), own: Span(u32)) Result(Span(u8), Text)
# graph_vulkan.raster, P2a: draws one after another into targets cleared to `cleared`, and into a depth
# cleared to 0 where their fragment stage is tested; a draw of no corners is left out.
Draw = struct { stages: Span(shader.Shader), culled: vulkan.CullModeFlags, first: usize, count: usize };
rendered (it: Recording, targets: Span(Target), cleared: Arr(u32, 4), draws: Span(Draw), pushed: Span(u8), filled: Bound, extent: vulkan.Extent2D) {IO} Result(Recording, Text)
```

`compile` calls each step's operator once, in order, as it records. A pipeline is made on a cache miss. The hits raster makes its two graphics pipelines through the cache and its attachments as it records; the body holds them. `graph_vulkan.raster` is an operator of this form since V1; S3 made `Drawing(V)`, which held SPIR-V words, into `Drawing(C, V)`, which holds the bodies of a vertex stage, its corners pulled, and a fragment stage, and binds their pipeline through the cache with `bind`, given `Given` from `given_for`. It makes, views, hands on and copies its images with graph_vulkan's `image_of`, `view_of`, `handed` and `region_at`, which the textures use too (V2). P2a split `rendered` out of `drew`, which is one draw of it, culling nothing: the hits raster records its four draws with it. A drawing pipeline takes its cull mode as it draws, and one whose fragment stage is `tested` (doc/shader.md) has a `D32_SFLOAT` depth, `GREATER` with writes, which `rendered` makes, clears to 0 and hands on with the depth aspect; `view_of` takes its aspect from the format, and `handed` is given it. `dispatched` records a pass through S2c's `dispatch`, which checks the device's limits, in a 2-D grid of workgroups as kernels are; with 0 places it records nothing, and puts no barrier after it: the step's barrier follows. A kernel is recorded as a pass of its own shader (G1a).

**Several values from one operator** (G3c, built): `graph.customs(op, inputs, made)` gives an `Op.Output { index }` per value of the step's `Op.Custom { op, made }`, one buffer each, made one after another, all in the step's `filled` as views of whole buffers, in order, after its inputs in the push words; `graph.custom` is customs of one. Scratch is more values the front end drops, so operators never allocate. The sort needs it first.

### 3.11 Sorting: radix passes

```volute
Sorted = struct { keys: Flow(u32), values: Flow(u32) };
by_key (keys: Flow(u32), values: Flow(u32)) Sorted     # stable; 0 or 1 pairs are themselves
operators () Span(Operator)
```

`graph_vulkan.sort` (V4) is an LSD radix sort of four 8-bit digits. Each digit is three kinds of step, passes of 256 invocations a workgroup: a **histogram** by workgroup atomics, its counts digit-major; an exclusive **scan** of them (2⌈log₂₅₆ c⌉ − 1 passes for c counts); a stable **scatter**, ordering each workgroup's pairs by eight one-bit splits, each a workgroup scan, and filling keys and values. Up to 256 pairs take 12 steps; up to 65,536, 20; up to 2^24, 28. The renderer's clusters take 20 steps up to 65,536 clusters, four million opaque triangles; Sponza has 3,552. Passes, not graph values: the user framed sorting as an operator of several passes; it needs workgroup memory and atomics; it is O(n) with a handful of pipelines, where a bitonic network of graph values was O(n log² n) with 78 kernels for 4096 keys. A host program that runs it gets `graph.cpu`'s error for a custom step.

**As built (V4).** `by_key` is one step, `graph_vulkan.sort`, of `graph.customs`: it fills the keys and values in order and, as scratch, the pairs between digits and one buffer of the counts of every level of the scan; values not of the keys' shape end the program. Its one operator builds its shaders for the device's subgroups, reads every count from `Bound.dims`, and records its passes with `dispatched`, `written_through` between them. A pair is an invocation, placed in its workgroup by subgroup and lane. The **histogram** stores each workgroup's counts at `digit · workgroups + workgroup`. The **scan** of each level but the last leaves each count the sum of those before it in its 256 and puts their total in the next level, down to one. The **scatter** adds the scan of each level at its workgroup's place there, so no pass adds totals back: a digit takes ⌈log₂₅₆ c⌉ scans where the plan had 2⌈log₂₅₆ c⌉ − 1, and up to 256, 65,536 and 2^24 pairs take 12, 16 and 20 passes. Its splits order words of `digit << 8 | place`; a pair goes to the scans' sum, plus its place less that of the first of its digit, which the word before it tells. A place past the pairs has digit 255, sorts after them and stores nothing. The workgroup scan sums its subgroups' totals in a loop: unrolled, the scatter's 256 gets in subgroups of 8 made a chain of effects whose walk overran the host's stack. Five pipelines serve every size: the histogram, the scan, and the scatter of 1, 2 and 3 levels. On the 5090 at `-c opt`, a frame sorting 65,536 hashed pairs takes about 0.2 ms more than one not sorting them, and 2^20 pairs about 0.5 ms; lavapipe sorts 65,536 in 1.3 ms.

### 3.12 Matrix products and cooperative matrices

`matmul [T] (a, b)` stays a reshape, a multiply and a sum, lowering to one folded step: `a` is `[..., m, k]`, `b` `[..., k, n]`, batch axes stretched; its slopes are `grad`'s. For `F16` and `BF16` it widens its operands: `convert(T, sum(convert(F32, a) · convert(F32, b)))`. Products of 16-bit numbers are exact in f32, the sum runs in f32 in order of `k`, and the conversion back is the one rounding, a map worked out in whatever step uses it. `F32`, `I32` and `U32` sum in `T` in order of `k`; integers wrap. The host does exactly this, and the general kernel, the folded step with `NoContraction`, agrees bit for bit on f32, i32, u32 and bf16 outside f32's denormals.

**Cooperative matrices** (H3). For a folded f32 sum whose element is the product of two widened loads of `F16` or `BF16`, graph_vulkan asks `get_physical_device_cooperative_matrix_properties_khr` for an entry with A and B of that kind, C and the result `F32`, Subgroup scope and no saturation, and takes the largest shape on `shader`'s menu it lists: 16×16×16 on the 5090 for f16 and bf16; 8×8×8 for f16 on this machine's lavapipe (Mesa 26.2.5, which has no bf16 entry; lavapipe first has the extension in 26.0). bf16 also needs `shaderBFloat16CooperativeMatrix`. f16 accumulators would change the meaning and are not taken; no device offers f32 inputs. The choice is `tile_for(gpu, kind) Option(Shape)`, which the test calls too.

The kernel is `doc/shader.md`'s: four subgroups two by two, each two by two tiles, a block of 4Mt × 4Nt per workgroup, X size four subgroups; dispatch `(⌈N / 4Nt⌉, ⌈M / 4Mt⌉, batch)`, the batch read from `Invocation.group[2]`. Each step of Kt: every invocation stages its share of A and B into one workgroup array through the operands' views, zero outside M, N and K; a barrier (`0x6108`, puts `NonPrivatePointer`); two tile loads of each operand and four multiply-adds; a barrier. After the loop the accumulators go to a workgroup array of f32, and each invocation writes its share of the block into the fold's f32 buffer, guarded by `m < M` and `n < N`. Nothing is a matrix in a storage buffer, so alignment and `cooperativeMatrixRobustBufferAccess` (false on NVIDIA) do not matter and any shape takes tiles. At 16×16×16 in f16: 4 KiB staging and 16 KiB of block, against lavapipe's 32 KiB.

### 3.13 What the Vulkan binding gains

Entries in the generator's lists, then `bazelisk run //packages/vulkan:generate`.

**R1** (`vulkan-additions`), as built: `bound` gains `vkCmdPushConstants`, `vkCmdFillBuffer`, `vkCmdSetCullMode`, `vkCreateFence`, `vkWaitForFences`, `vkResetFences`, `vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR` (also `pure`); `chained` gains the descriptor indexing, scalar block layout, 16-bit storage, float16/int8, memory model, cooperative matrix and bfloat16 features and `VkPhysicalDeviceSubgroupProperties`; the bridge gains the fence rule and `volute_vk__held_by`, which `fences_test` declares itself. `doc/vulkan.md` counts 64 commands, 115 records and 19 extending structs. Before R1: device addresses, `MemoryAllocateFlagsInfo`, acceleration structures, ray-tracing pipelines, `vkCreateSampler`, core features.

**K1** (`vulkan-features`) adds to `chained` `VkPhysicalDeviceShaderDemoteToHelperInvocationFeatures`, `VkPhysicalDeviceSubgroupSizeControlFeatures`, `VkPhysicalDeviceSubgroupSizeControlProperties`, `VkPhysicalDeviceFloatControlsProperties`, `VkPhysicalDeviceRayQueryFeaturesKHR` and `VkPipelineShaderStageRequiredSubgroupSizeCreateInfo`. The last extends a stage's create info, so `PipelineShaderStageCreateInfo` gains `next`, which graph_vulkan and the apps set to `vulkan.absent()`. `open` enables §3.5's features and extensions, as built in `graph_vulkan.features`; the ray-tracing ones and the cooperative matrix and bfloat16 ones only where the device lists them. Nothing extends `DescriptorSetLayoutCreateInfo`.

**S5** adds `vkGetAccelerationStructureDeviceAddressKHR` to `bound`. **H2** adds `"f16"` and `"bf16"` to `memory_scalars`, as C's `_Float16` and `__bf16`. Push constants are `reflect.bytes_of(given)` (L1), a `Span(u8)`.

## 4. The graph of one frame

`H × W` pixels; `B` bounces (4, 2 in CI); `C` clusters of 64; `K` cards.

| # | Value | Type and shape | Made by |
| --- | --- | --- | --- |
| 1 | `camera` | `Flow(Camera)` [] | param 0 |
| 2 | `frame` | `Flow(u32)` [] | param 1 |
| 3 | `before` | `Flow(Camera)` [] | state 1; next `camera` |
| 4 | `history` | `Flow(svgf.History)` [H, W] | state 0; next #20 |
| 5 | scene | [V], [T], [M], [], tree, [64C], [C], [K] | constants; textures in the set |
| 6 | `keys` | `Flow(u32)` [C] | graph values: `group << 31 \| bits(max(0, ‖eye − centre‖ − radius))` |
| 7 | `order` | `Flow(u32)` [C] | `sort.by_key(keys, place).values` (P5; before it, leaf order) |
| 8 | `hits₀` | `Flow(bvh.Hit)` [H, W] | **pass** `renderer.hits` |
| 9 | `rays₀` | `Flow(bvh.Ray)` [H, W] | graph values, a pack |
| 10 | `surface₀` | `Flow(Surface)` [H, W] | **pass** `renderer.surfaces`, `spread` = `camera.spread` |
| 11ₖ | `path_k` | `Flow(Bounce)` [H, W] | graph values, one kernel |
| 12ₖ | `rays_{k+1}` | `Flow(bvh.Ray)` [H, W] | `field(path_k, "ray")` copied whole |
| 13ₖ | `hits_{k+1}` | `Flow(bvh.Hit)` [H, W] | **pass** `bvh.closest.cards` |
| 14ₖ | `surface_{k+1}` | `Flow(Surface)` [H, W] | **pass** `renderer.surfaces`, `spread` = 0 |
| 15 | `illumination` | [H, W] | graph values: demodulated |
| 16–19 | guides, temporal, variance, `level₁ … level₅` | packs [H, W, …] | graph values (§4.6) |
| 20 | `history′` | [H, W] | graph values, a pack |
| 21 | `picture` | `Flow(u32)` [H, W] | graph values: tonemapped RGBA8. **The output.** |

About 3B + 12 kernels, 2B + 2 pass steps, and the sort, a step of 16 passes (V4). C, K and the texture count may be 0: such flows still have a buffer (§3.2), their draws are left out, and the set holds white.

```volute
frame (it: Scene, settings: Settings) Frame = (
  scene = constants(it);
  camera = graph.param(Camera, 0, span.empty());
  index = graph.param(u32, 1, span.empty());
  before = graph.state(Camera, 1, span.empty());
  history = graph.state(svgf.History, 0, array.span([settings.height, settings.width]));
  rays = camera_rays(camera, settings);
  first = surfaces(scene, rays, hits(scene, camera, front_to_back(it, camera), settings), graph.field(f32, camera, "spread"));
  paths = traced_paths(scene, settings, index, first, rays);
  filtered = svgf.filtered(
    demodulated(paths, first),
    guides(first),
    history,
    graph.field(Arr(f32, 16), before, "view_projection"),
    graph.eq(index, graph.number(the(u32, 0))),
  );
  Frame {
    picture = tonemapped(remodulated(filtered.color, first), settings.exposure),
    radiance = vec.packed(paths.radiance),
    carried = array.span([graph.carry(history, filtered.history), graph.carry(before, camera)]),
  }
);
```

**As built (P3b).** Without SVGF, whose history, camera before, demodulation and remodulation are P4's, `frame` has no states and its picture is `tonemapped(radiance, exposure)` of the radiance itself, whose numbers `Frame.radiance` packs for tests. The camera's rays meet their first surfaces as `albedo_frame`'s do, and `traced` recurses over the bounces: bounce k's rays are `field(path_k, "ray")`, which the walk and `surfaces` both read and graph copies whole once, a fix to `graph.program`, which copied a value handed to an operator for each operator that read it. At B bounces a frame of its picture and radiance has 2B + 2 passes and 2B + 6 kernels: the camera's rays, the clusters' leaf order, the camera's spread and a spread of 0, each bounce and its rays' copy, and the radiance and the picture (`frame_test`). Its params are the camera, 32 `f32`s, and the frame's number, one `u32`, which `params_of(camera, frame)` gives. Every surface after the first is read at level 0 of its textures (§10.16).

**As built (P4).** `frame` is the sketch above, its filter `filtered(light, first, history, before, index)`: the light from beyond the first surfaces, divided by what they reflect (§4.5), goes through `svgf.filtered` under their guides, the position, the shading normal, `t` as the depth, the material and whether the ray hit, with the history, state 0, and the view-projection of the camera before, state 1, fresh where the frame's number is 0; multiplied again by what the surfaces reflect, with their emission added, it is the light that the picture tonemaps and `Frame.filtered` packs for tests. A path that meets nothing gathers the sky alone, so its pixel gives the filter 0 and is the sky. `carried` gives the next frame svgf's history and this frame's camera, so a caller compiles `program.carrying(outputs, frame.carried)`. A frame of its picture has 2B + 14 kernels, nine of them svgf's; of its picture, radiance and filtered light 2B + 16 (`frame_test`); and two states, the history of H × W × 13 `u32`s and the camera of 32 `f32`s. The host builds svgf's kernels in about 9 s of an unoptimized test and 3.7 s at `-c opt`, on either device, so `cornell_test` takes 10 s where it took 1.4.

### 4.1 The camera and camera rays (graph values)

`Camera` is 32 f32 words from eye, target, up and `yfov` (P1). `spread = 2 tan(yfov / 2) / height`. `near` is 0.001: depth is as precise at any near plane, so it only clips. `view_projection` is column-major, reverse Z with an infinite far plane, y flipped for Vulkan: depth is `near / −z_view`, cleared to 0, compared `GREATER`. A ray goes through its pixel's centre, row 0 at the top: direction `normalize(forward + ((x + ½)/W · 2 − 1) · tan_half_width · right − ((y + ½)/H · 2 − 1) · tan_half_height · up)`, origin `position`, `t_min` 0, `t_max` ∞, `x` and `y` from `graph.place`. P2a built `camera_rays` as a pack of a ray's eight words, its direction normalized by `graph.vec`; `stages_test` checks a 5 × 3 frame's against the formula on the host.

### 4.2 `renderer.hits`: closest hits by rasterization (a pass)

Inputs in push order: `vertices`, `triangles`, `materials`, `camera`, `opaque`, `order`, `cards`; it fills `[H, W, 4]` words. It has no numbers of its own: a recording knows only its `Bound`s, so `operators(sides, textures)` makes the operator for the scene's `sides`, and C and K come from `Bound.dims`. Two graphics pipelines through the cache, each without vertex input state, one `R32G32B32A32_UINT` target (`shader.rgba32_uint`), and a `tested` fragment stage, so `D32_SFLOAT` depth `GREATER` with writes, and dynamic cull mode: **opaque**, which never demotes; **card**, whose `kept` is `opaque_at` of its material and uv, under a `Sampling` at the derivatives' level. `sampling` binds the scene's set for the whole operator. `front_face` is counter-clockwise: with y flipped, a triangle counter-clockwise from its front is so on the screen, whose area Vulkan, with y down, counts positive. `hits_test` checks it from both sides.

Recording, through `raster.rendered` (§3.10), makes an H × W colour attachment cleared to `(bits of ∞, 0, 0, bvh.none)` and depth cleared to 0. One rendering: the opaque pipeline culling back faces draws `sides.clusters · 192` vertices, then culling none `(C − sides.clusters) · 192` from first vertex `sides.clusters · 192`; the card pipeline likewise with `sides.cards · 3`; a draw of none is left out, and its pipeline is not made. Then the image is copied into the filled buffer.

**Vertices are pulled.** `Vertex.index` is Vulkan's `VertexIndex`, which for draws without indices starts at the draw's `firstVertex`, so the second and fourth draws continue the ranks of the first and third. Opaque: `rank = index / 192`, `triangle = opaque[order[rank] · 64 + index % 192 / 3]`; cards: `triangle = cards[index / 3]`. The corner is `triangles[triangle][index % 3]`, placed by `view_projection`. A padding triangle (`bvh.none`) reads past `triangles`, which gives 0, so each of its corners is vertex 0 and it covers nothing. Varyings: the triangle, flat, so no `PrimitiveId`; `bary`, (0, 0), (1, 0), (0, 1) at corners 0, 1, 2; the corner less the eye, which is all of the world position that a hit needs; the uv, which only the card's fragment stage reads, so link gives the opaque pipeline none.

**Fragments** give `(bits of length(corner − eye), bits of bary.x, bits of bary.y, triangle)`, four `u32`s; perspective-correct interpolation gives `bvh.Hit`'s barycentrics. The card shader keeps the pixel where `opaque_at(material, uv)` holds, sampling by derivatives; the walk's cutout is the same function at level 0. The stages read the vertices, triangles, materials and camera as records of their inputs' words, by `shader.as_records`.

**Front to back** (P5). `opaque` holds opaque triangles in the tree's leaf order, split stably into single- and double-sided, cut into clusters of 64. A key is the eye's distance to the cluster's sphere as f32 bits, sidedness in bit 31. The depth test, not the sort, makes the result right ("correctness does not depend on sorting"); the sort lets early depth rejection skip shading. Before P5 the order was the leaves', `graph.place([C], 0)`, as `hits_test`'s first scenes and `agreement_test` still give it.

**As built (P5).** `front_to_back(it, camera)` is the sort of the clusters' places by those keys, `sort.by_key(keys, place).values`: one kernel of graph values works the keys out from the spheres, read as records of four `f32`s, and the camera's position, the side `place ≥ sides.clusters` shifted into bit 31 and the bits of `max(0, ‖eye − centre‖ − radius)`, which order as the distances do. `frame` and `albedo_frame` draw their first hits in that order, and `operators` gives the sort's operator too. 0 or 1 clusters sort as themselves (§3.11), so a frame of them keeps the leaves' order, one kernel; one of two clusters or more has one kernel more, the keys, and the sort's step: at 2 bounces 7 steps of passes and 21 kernels (`frame_test`). `hits_test` draws five sheets of 64 triangles, 2, 3, 5, 6 and 7 from the eye, the first and fourth double-sided, each a cluster, which the leaves order back to front, 7, 5, 3 and then 6, 2, and the sort front to back, 3, 5, 7 and then 2, 6: the hits are the same word for word in either order, and of each sheet's 32 pixels 32, 20, 32, 8 and 27 are seen, where no nearer sheet is. The leaves' order is the plan's reverse order here. `surfaces_test`'s scene is a cluster of each side, so its albedo frame sorts two, and its words are as before. On the 5090 at `-c opt`, a frame sorting Sponza's 3,552 clusters, 16 passes, takes 0.11 ms where one working out their keys alone takes 0.03, so the sort takes about 0.08 ms; Sponza at 720p from inside, filtered, takes 10.92 ms a frame where it took 10.85 before P5, and unfiltered 6.77 where it took 6.71, over 2,048 frames each, as much as the sort costs and within the noise of a tenth of a millisecond: the opaque fragment stage only writes a hit, so early depth rejection has little to save.

### 4.3 `renderer.surfaces`: one shading path (a pass)

Inputs: `vertices`, `triangles`, `materials`, `sky`, `rays`, `hits`, `spread`; it fills `[N, 20]` words, one invocation a ray, binding the set. Records (scalar): `Vertex` 12 words; `triangles[i]` 4 (corners, material); `Material` 15 (a card's cutoff is above 0); `Surface` 20.

A miss gives `hit = 0` and the sky as emission. A hit: fetch the corners; `position = a + u(b − a) + v(c − a)`, exactly on the triangle; geometric normal `normalize(cross(b − a, c − a))` turned against the ray; the shading normal interpolated and turned likewise, normal-mapped in the interpolated tangent frame from the texture's x and y with `z = sqrt(1 − x² − y²)`, x and y scaled by `normal_scale`, then clamped into the view's hemisphere as enlighten's `clamp_shading_to_surface`. Textures are sampled at a ray-cone LOD (Akenine-Möller et al. 2019): width `t · spread`, LOD `0.5 log2(texel area / world area) + log2(width / |n_g · d|)`, clamped at 0; a `spread` of 0 reads level 0. Roughness is `max(roughness, 0.04)`; albedo the factor times the sRGB texture; roughness and metallic their factors times the texture's R and G (§6.3); emission the factor times its texture; `t` the hit's.

**As built (P2b).** The inputs are `vertices`, `triangles`, `materials`, `sizes`, `sky`, `rays`, `hits` and `spread`: a shader cannot ask a texture its size, so `constants` gives each texture's, `0.5 log2(width · height)`, the base-2 log of how many texels a unit of uv spans in it were it square, and a texture is sampled at `max(0, size + log2(t · spread / |n_g · d| · sqrt(uv area / world area)))`, one logarithm a surface and an add a texture, each area the length of its edges' cross. A pass of 64 invocations a workgroup reads its inputs as records by `shader.as_records` and stores at its place a `select` of the hit's surface and the miss's, which is zeros but the sky's emission, `t` too. Where the ray meets a triangle's back, the geometric normal and the shading normal are both turned around. A normal map bends in MikkTSpace's frame: the interpolated normal, the interpolated tangent and their cross times the tangent's sign, none normalized or made orthogonal, and the bent normal normalized once, so a tangent of no length bends nothing; a material without a normal map, `normal_scale` 0, gives the interpolated normal. The clamp is enlighten's, with its 1e−5. `albedo_frame` is camera rays, `hits` in leaf order, `surfaces` at the camera's spread, and each surface's albedo and emission in 8-bit sRGB words, the end of §4.7's tonemapping, which P3a builds again: the app's first picture.

### 4.4 Tracing a bounce: `bvh.closest` with the cards' cutout (a pass)

`walk.closest(scene.tree, rays, renderer.cards, [vertices, triangles, materials])`, of the module `bvh.walk`. `renderer.cards` cuts where `!opaque_at(material, uv)` at level 0, reading `triangles[hit.triangle]` and its corners' uvs through its inputs' words and interpolating `(1 − u − v) uv₀ + u uv₁ + v uv₂`. `walk.operators(renderer.cards, textures)` builds the passes for `bvh.closest.cards` and `bvh.occluded.cards`, the cutout's inputs at push words 5 to 7. Only tested triangles, the cards, are asked.

**As built (P3b).** The query is `renderer.closest(scene, rays)`, and `cards` is the renderer's own: it reads the records of its inputs by `shader.as_records` and weighs the corners' uvs as `surfaces` does, `uv₀ + u(uv₁ − uv₀) + v(uv₂ − uv₀)`, so the cut and the surface read one uv. `operators` gives both passes, recorded where the set is bound. `agreement_test` draws the hits test's scene at 64 × 64 from a little off the axis and walks the same rays: the walk meets the triangle drawn at all 4,096 pixels on lavapipe and 4,090 on the 5090. From on the axis, that scene's edges run through the middles of pixels, where the raster's rule of ties and the watertight test choose differently, at a few in a hundred of its 256 pixels.

### 4.5 BRDF sampling, roulette and the bounce record (graph values)

enlighten's `brdf.glsl` on `Vec3`s of flows: `α = max(r², 1e−4)`, `f0 = mix(0.04, albedo, metallic)`, Schlick `F`, GGX `D`, Smith `G1` and `G = G1(v) G1(l)`, `f = (1 − F)(1 − metallic) albedo / π + D G F / (4 (n·v)(n·l))`; lobe choice `p_spec = clamp(lum(f0) / (lum(albedo)(1 − metallic) + lum(f0)), 0.05, 0.95)`; pdf `(1 − p_spec)(n·l)/π + p_spec D G1(v) / (4 n·v)`. Where `u₀ < p_spec`, `h` is a visible GGX normal by spherical caps (Dupuy and Benyoub 2023) and `l = reflect(−v, h)`; else `l` is cosine-distributed; the frame is Duff et al. 2017's. `weight = f (n·l) / pdf`, 0 where `n·l`, `n_g·l`, `n·v` or `pdf` is not positive or the weight is not finite, by `select`.

**P3a, as built** (`renderer.brdf`): the pdf is a density over the whole sphere, so it is `max(n·l, 0)/π` for the cosine lobe and 0 for the specular one where `n·h ≤ 0`, and has no floor under `4 n·v`, since `G1(v)/(n·v)` stays finite as `n·v` falls; neither changes a weight that counts. The weight is `f · ((n·l)/pdf)`. The two lobes draw from the same two numbers, the spherical cap's `φ = (2u₁ − 1)π`, `z = (1 − u₂)(1 + s_z) − s_z`, and both directions are worked out, as `select` does. A white dielectric in a white furnace reflects 0.97 to 1.0 of it head on and up to 1.22 at 80° (roughness 0.3): the diffuse light less `F(v·h)` gains at grazing angles, as glTF's model does. `graph.cpu` works out a node in about a fifth of a microsecond, optimized or not, too slow for `brdf_test`'s 24 million samples and grid points, so the test writes the BRDF's formulas on the host, as `stages_test` writes the camera's, and checks `sampled` on `graph.cpu` against them bit for bit.

**Random numbers** are PCG hashes (Jarzynski and Olano 2020) in u32 graph values: `pcg(x)`: `s = x·747796405 + 2891336453`, `w = ((s >> ((s >> 28) + 4)) ^ s)·277803737`, `(w >> 22) ^ w`; `seed = pcg(x + y·W + frame·9781)`; `u(k, d) = unit(pcg(seed ^ pcg(4k + d + 1)))`, `unit(x) = f32(x >> 8) · 2⁻²⁴`; bounce k uses dimensions 0 to 3. In `renderer.random` (P3a) they are `pcg`, `seeds` and `uniform`; `pcg(4k + d + 1)` is the same at every place, so a program works it out as it is lowered.

**Each bounce is one kernel**, a pack `path_k`, reading `surface_k` and the record before (for k = 0 the camera's rays, throughput 1, radiance 0): `radiance_k = radiance_{k−1} + throughput_{k−1} ⊙ emission_k`; a BRDF sample toward `v = −direction_{k−1}`; from k = 2 roulette with `survival = clamp(max(throughput ⊙ weight), 0.05, 0.95)`; `throughput_k = throughput ⊙ weight / survival`, or 0 at a miss, a zero weight or roulette; the next ray from `position + geometric · max(1e−4, maxabs(position) · 2e−6)` along `l`, its `t_max` 0 where the path ended. The last surface adds `throughput_{B−1} ⊙ emission_B`. **Demodulation**: `illumination = (radiance − emission₀) / max(albedo₀, 0.001)` where the first ray hit, else 0.

**As built (P3b).** `bounced(surface, incoming, frame, k)` is that kernel, a pack of 14 words: the seeds come from the surface's shape and the frame's number; the `Patch` from the surface's normal, geometric normal, albedo, metallic and roughness; the sample from u(k, 0) to u(k, 2), and roulette from u(k, 3), which multiplies a path's throughput by `1 / survival` where it goes on and by 0 where it ends. A path goes on where its throughput's greatest part is above 0, so a miss, whose zero normal gives the BRDF's weight 0, ends it as a zero weight and roulette do, and its next ray has `t_max` 0, which the walk meets nothing along without walking. A dead path's later surfaces are misses, whose sky times its throughput of 0 adds nothing. `stages_test` checks a bounce on the host bit for bit against `brdf.sampled` of the same numbers: a hit gathering its emission, its throughput and ray, the offset of 2e−6 of the greatest coordinate; a miss gathering the sky and ending; and roulette on 1,024 paths at the third bounce, 731 of which go on.

**Demodulation, as built (P4)**, divides by what a surface reflects, `max(albedo₀ + 0.04 (1 − metallic₀), 0.001)`, its albedo and the 4% that its specular lobe reflects head on where it is not metal, which no albedo tints, and remodulation multiplies by the same. Divided by its albedo alone, a dark channel of a texture, such as the red and blue of Sponza's green banners, blew the specular light up by one over it, which the filter then spread to brighter texels: their borders orange and their edges magenta. A miss's path gathers the sky alone, `radiance = emission₀`, so its illumination is 0 without a case.

### 4.6 SVGF (graph values, `svgf`)

Schied et al. 2017, with enlighten's choices: (1) guides: position, shading normal, depth, material, hit; (2) reprojection by the last view-projection, four bilinear history taps, each counting where in the image, of the same material, `n · n′ ≥ 0.9` and `|position − position′| ≤ 0.01 · max(depth, 1)`, renormalized, length 0 where none counts or `fresh`; (3) `length′ = min(length + 1, 32)`, `α = max(0.2, 1 / length′)`, colour and luminance moments mixed by α; (4) variance `max(0, μ₂ − μ₁²)`, or a 7×7 estimate while `length′ < 4`; (5) five à-trous levels at steps 1 to 16, each a pack over 25 `shifted` taps with B3 weights, one kernel each: `w_z = exp(−|z_p − z_q| / (|∇z_p · (p − q)| + ε))` with ∇z by central differences, `w_n = max(0, n_p · n_q)^128` by seven squarings, `w_l = exp(−|l_p − l_q| / (4 sqrt(g₃ₓ₃(Var)) + ε))` with the 3×3 prefilter enlighten left out, outside taps and sky weighing 0, variance as `Σ h²w² Var / (Σ hw)²`; (6) level 1, the moments, length and guides become the history; (7) `color = level₅ · albedo₀ + emission₀`, or the sky. No history clamp: reprojection is exact in still scenes.

**As built (F1).** `svgf.filtered` gives level 5's colour and the next history; (7) is the renderer's. A tap of the history counts only before the last camera and where its length is above 0, which a miss keeps, and the reprojected length is 0 at a miss too. The guides that taps read, depth, normal, hit and ∇z, are one pack, `Around`; the mix is a pack of colour, moments and length; each level a pack of colour and variance, `Level`; so the frame's filter is nine kernels: the guides, the mix with its four `gather`s of the history, the first level's variance over 49 taps, five levels of 25 `shifted` taps each, and the history. A tap reads the fields of a shifted record, each a gather of that field alone (G3b). `w_z` adds 0.01 to its denominator and `w_l` 10⁻⁴; a pixel no tap weighs keeps its own colour and variance, and a 7×7 estimate where nothing weighs is 0, so misses beside hits stay finite.

**As built (P4)**, `svgf` departs from (3) and (6) for Sponza's PSNR (§8.1): a frame mixes into the history by `α = 1 / length′` alone, so a still scene's history is the mean of its first 32 frames, and each frame after them mixes in by a 32nd, where α of at least 0.2, which Schied et al. take for scenes that move, kept it at about nine frames' worth; and the history keeps the mix, not level 1, which the luminance weight darkened a little in each frame by keeping bright samples out, compounding through the history to 10% dark. `filtered_test` finds a pixel's colour after six frames their mean within a millionth. Sponza at 720p from inside, at an exposure of 8, against 4,096 frames accumulated, at the 64th frame: the plan's filter 36.3 dB, 10% dark and with coloured fringes; demodulated by reflectance (§4.5) 37.7; and mixed by `1 / length′` 40.0; and the history the mix, as built, 41.2 dB and 1% dark, 40.7 at the 32nd frame and 37.8 at the 8th. Accumulating alone gives 29.4 dB at 64 frames and 35.1 at 256. The Cornell box at 256², 4 bounces, gives 32.5 dB at the 16th frame on lavapipe and the 5090, where the plan's filter gave 29.0. The luminance weight still darkens what is filtered at a few frames: `cornell_test`'s eight frames at 2 bounces are 8% darker than the light, which the box's small light makes a firefly of.

### 4.7 Tonemapping (graph values)

Exposure, then Khronos PBR Neutral, then the sRGB transfer function, then each channel to 8 bits in `r | g << 8 | b << 16 | 255 << 24`: integer arithmetic in the kernel, a quarter of float readback. The host writes a PNG. P3a built it as `renderer.tonemap`'s `tonemapped`: a channel is clamped into [0, 1] after the transfer function and is `convert(u32, c · 255 + 0.5)`, so NaN is 0. That last stage is `srgb_words`, by which P2b's `albedo_frame` writes its words too.

## 5. `bvh`

### 5.1 Layout (R5, as built)

A node is two slots, each with its child's box (Aila and Laine), so one load tests both children: snail's `BvhSlot`.

| Record | Bytes | Meaning |
| --- | --- | --- |
| `Slot` | 32 | `count == 0`: the node `link`, slots `2·link`, `2·link + 1`; `count > 0`: a leaf of `count` triangles from `link`; an empty slot has `low` above `high` |
| `Triangle` | 48 | world corners in the scene's order; `id` the scene's index; `flags` |
| `Ray` | 32 | |
| `Hit` | 16 | `triangle == none`, `t = t_max` on a miss |

The root is node 0; one leaf's worth is node 0 with one empty slot; no triangles, two empty slots. Triangles are in leaf order with `id` naming the original. Both builders keep the scene's corner order and traversal writes `id`, so `u`, `v` mean what the raster's `bary` means. No instances: one level, still scenes. `built_test` checks the sizes 32, 48, 32, 16.

### 5.2 The CPU builder and the host walks (R5, as built)

Binned SAH (Wald 2007): 16 bins per axis over the middles' box; split cost `1 + (A_L N_L + A_R N_R) / A`, leaf `N`; a leaf at 48 levels or at most 4 triangles where splitting costs no less; coincident middles halved by index. The renderer flags card triangles `tested` and those of single-sided materials `single_sided`. The host walks recurse nearer-first, test with Woop, Benthin and Wald's watertight test (2013), widen box exits and the best hit by 1.0000004 (Ize 2013), keep the highest triangle of hits as near, fail box tests on NaN, and take a `Cut`; `brute_closest` checks them. A `Ray`'s `t_min` must be at least 0: `closest_here`, `occluded_here` and `brute_closest` stop the program, with a message, for one below 0 or NaN, and B1 and B2 require the same: B1's walk, which cannot stop the program, misses such a ray.

### 5.3 The GPU builder: an LBVH (B2)

Karras 2012: (1) triangle boxes and centroids, graph values; (2) scene bounds by two-level `min`/`max` folds; (3) 30-bit Morton codes, each axis spread by `(x | x << 16) & 0x030000FF`, `<< 8` and `0x0300F00F`, `<< 4` and `0x030C30C3`, `<< 2` and `0x09249249`; (4) `sort.by_key`, stable; (5) **topology**, a pass per inner node: `δ(i, j)` is `clz(kᵢ ^ kⱼ)`, or `32 + clz(i ^ j)` for equal codes, −1 outside; direction by `δ`; exponential and binary searches as `loop`s; links, counts, parents and which slot; (6) **refit** (Apetrei 2014), a pass per leaf: write the box into the parent's slot, add to its counter by a device-scope atomic (`0x6048`, `NonPrivatePointer`, `vulkanMemoryModelDeviceScope`); the second to arrive unions both slots and climbs; counters zeroed by `cmd_fill_buffer`; no invocation waits; (7) triangles gathered into leaf order. A tree of 0 or 1 triangles is constant. Depth is at most 30 + ⌈log₂ T⌉. Cost: about 10 kernels, the sort, two passes. The LBVH traces worse than SAH (snail: 4.4× slower at Hyde Street), so still scenes build on the CPU.

**As built (B2).** `bvh.grown.tree` takes these steps, and `bvh.grown.operators` gives the Vulkan form of its step with the sort's. A triangle's box is of its three corners gathered from `positions`, and the code is of the box's middle; the bounds fold rows of 256 middles, the last row filled out by a clamped gather, and then the rows. The codes are sorted with each triangle's index, and the triangles gathered into that order as `Triangle` records by one pack. The step `bvh.grown` reads the sorted codes and the triangles, and fills the slots, a word for each leaf and node naming the slot that holds it, and a counter for each node, in two passes. The topology, an invocation a node, stores where the slots of its two parts are and zeroes its counter, so nothing is filled by `cmd_fill_buffer`; the refit, an invocation a leaf, works its box out of its triangle and stores whole slots, box, link and count, as it climbs. Node `i` is the `i` of Karras's inner nodes, and each triangle a leaf of its own. A tree of one triangle is not constant, its box being a value: the topology stores an empty slot beside its leaf. One of none is `built`'s. The SPIR-V writer gives every read and store of a buffer that a stage writes `NonPrivatePointer`, so that the refit's slots ride its device-scope atomic. In all, 8 kernels (the middles, two levels of folds for each bound, the codes, the indices, the triangles), the sort and two passes. On the 5090 at `-c opt`, Sponza's 262,267 triangles grow in about 0.4 ms into 262,266 nodes 34 deep, where the SAH tree is 27 deep; walking 720p's 921,600 camera rays from inside takes about 0.9 ms through it and 0.35 ms through the SAH tree, every ray meeting the same triangle through both. `grown_test` and `trees_test` (§8.2) print the same on lavapipe and the 5090.

### 5.4 Traversal (a pass, B1)

`doc/shader.md`'s walk, one invocation a ray: a 64-entry stack in registers; both slots slab-tested against the inverse direction within `[t_min, best_t]`, exits widened; leaves tested in an inner loop by the watertight test in the host walk's order of operations; a candidate counting where `t_min < t < best_t`, the triangle not `single_sided` or met against its normal, and not `tested` or `cut` not holding; the highest triangle of ties; `t_max ≤ t_min` a miss; a `t_min` below 0 or NaN a miss, where the host walks stop the program, so no bound is widened for a negative `t_min` and the slab test enters at `max(enter, t_min)` as it is; the hit `(t, u, v, id)`. Occlusion stops at the first hit and writes 1 or 0. Push words: 0 the filled buffer, 1 the rays' count, 2 to 4 slots, triangles, rays, the cutout's inputs from 5.

The pass is `with_walk` in a compute stage: closest's shading is a `Shading(Hit)` whose `cut` is the cutout's, whose `hit` gives the hit and `missed` a miss; occluded's a `Shading(u32)` with `any`. So the frame's walk and a shader's traced rays are one walk, built once per cutout by `walk.operators`. One polarity serves the package: `Cut`, `Cutout.cut` and `Shading.cut` are each true where a hit on a tested triangle does not count.

**As built (B1).** `bvh.tracers` holds the walk and the names the tracers share (`Sampling`, `Nodes`, `Shading`, `Tracer`, `trace`, `with_walk`); `bvh.walk` holds the tree as values and the queries (`Tree`, `constant`, `Cutout`, `plain`, `closest`, `occluded`, `operators`). Neither is in `bvh` itself, whose records both import, and `Sampling` is `bvh.tracers`', not `shader`'s: the tracers are the first to ask for it. The stack is an array of 64 `u32`s that the loop carries, popped by taking each entry from the one below it and pushed by a `select` of each entry, so no entry is indexed at a staged place. The walk ends where the stack is empty, where any hit will do and one counts, or after visiting as many nodes as the tree has slots, so not even a tree whose links lead back up keeps it from ending. A node's leaves are tested where it is visited, the nearer's first, and its inner slots pushed, the nearer on top: another order than the host walks', in which the highest triangle of ties and the widened bounds find the same hits. The pass reads the tree and the rays as records of their buffers' words, by `shader.as_records`; it is a compute stage of 64 invocations a workgroup that asks nothing of subgroups, and `walk.operators` records both passes under `graph_vulkan.sampling`. Each module is about 5,100 words, and 5,600 where the cutout samples. `traced_test` and `cutout_test` (§8.2) print the same on lavapipe and the 5090.

**Tracers.** Queries (S5) and pipelines (S6) trace an acceleration structure of the same triangles as four instances, one per pair of sidedness and testing, each of one geometry, the custom index the group's start in a table of scene indices; only the tested geometry is not `OPAQUE`. Vulkan's default facing already matches glTF and R5's `single_sided`, so no instance flips it (§10.32). The frame uses neither.

**Precision.** A GPU may divide otherwise (2.5 units), so tests compare ids by agreement and `t` to relative 1e−5 where ids agree. The shear is a division, so a ray at an edge of two triangles meets the one its rounding puts it in: of `traversed_test`'s rays from seeded places to the box's edges, the 5090 meets the other triangle for 1,434 of 10,000, lavapipe for none, and `traced_test` leaves them out, with the rays it nudges off an axis by a denormal, which a GPU may flush to 0. Its rays through the middles of edges and the corners, where the arithmetic is exact, meet the triangle the host's do on both.

## 6. JSON, glTF and BCn

### 6.1 `json` (R2)

A recursive-descent reader over bytes, as `xml` is: every RFC 8259 value, all escapes, surrogate pairs as UTF-8 and a lone one as U+FFFD. It checks RFC 8259's number grammar itself and refuses `+1`, `01`, `.5`, `1.`, `inf`, `0x10`, then hands the bytes to `std.text.parse_f64`, which checks a looser grammar and calls the runtime's `volute_parse_f64` (`__mingw_strtod` on Windows, `strtod` elsewhere, both correctly rounded), the locale's decimal point put in. It refuses trailing bytes and nesting past 128; of two members with one name the first stands; errors say "at byte N". Sponza's 167 KB reads in about 2 ms.

### 6.2 `gltf` (R3)

Reads `.glb` (version 2) and `.gltf` with file or base64 `data:` buffers; PNG and JPEG images by uri or buffer view; accessors of every component type, normalized or not, with offsets and strides; indices of `u8`, `u16`, `u32` or none; the default scene's nodes by matrix or TRS, normals by the inverse transpose, tangents with `w` kept, mirrored nodes rewound; metallic-roughness, normal with scale, emissive with its strength, `alphaMode` and cutoff, `doubleSided`; wrap modes; perspective cameras. `gltf.space` makes flat normals, Lengyel tangents (the spec says *should* use MikkTSpace), zero uvs and the default material. It refuses sparse accessors, accessors without views, required extensions other than emissive strength, non-triangle modes, other image types, out-of-buffer views, stride 0, indices past the vertices, node cycles and GLB other than 2; it ignores occlusion, vertex colours, other uv sets, texture transforms, animation, skins, morphs and lights. `BLEND` is drawn as `MASK` at 0.5 by `renderer.scene`. Fixtures: Box.glb and BoxTextured (glTF-Sample-Assets at 6927e3f, CC BY 4.0, notices beside them), `models/quads.gltf` written by `models/quads.py`, and `models/refused/`.

### 6.3 Textures: channels, mips, coverage, BCn

| Slot or use | Channels | Mips | Format |
| --- | --- | --- | --- |
| 0: white | RGBA 1×1 | none | `BC1_RGB_SRGB` |
| 1: a flat normal | (128, 128) 1×1 | none | `BC5_UNORM` |
| Base colour, opaque | RGB | sRGB-correct | `BC1_RGB_SRGB` |
| Base colour, card | RGBA | sRGB colour, linear alpha scaled to keep level 0's coverage (Castaño 2010) | `BC3_SRGB` |
| Metallic-roughness | the file's G and B into R and G | linear | `BC5_UNORM` |
| Normal | X and Y; `z = sqrt(1 − x² − y²)` in the shader | linear, renormalized | `BC5_UNORM` |
| Emissive | RGB | sRGB | `BC1_RGB_SRGB` |

A material without a texture names slot 0, or slot 1 with `normal_scale` 0, so `surfaces` has no case for a missing texture. In the metallic-roughness texture R is roughness and G metallic. **stb_dxt** (v1.12) is built in R4: `stb.BUILD` gains `stb_dxt.h` and `stb_image_resize2.h`; `images` gains `halved`, `mipmapped`, `picked`, `coverage`, `with_coverage`; `bcn/encoders.c` calls stb_dxt's block encoders (`STB_DXT_HIGHQUAL`) behind `volute_bcn__encoded`, in C11 with `-ffp-contract=off`. Every level is encoded down to 1×1. BC7 would bring the first C++ source (§10.18).

**P1, as built.** A slot is a texture of the model and how a material reads it, so materials that read one alike share a slot; white and the flat normal are 1×1 textures made the same way, as base colour and as normals. A card's base colour keeps its first level's coverage at the least texel alpha that its test keeps, `⌈255 · cutoff / base colour alpha⌉`, and a `MASK` of cutoff 0 is opaque. Normals are renormalized at every level, the first too. On this machine Sponza's scene builds in 8.7 s at `-c opt` and 20 s unoptimized: 0.6 s to read the file, 0.5 s for its vertices, triangles, tree and clusters, and 7.6 s for its 71 textures, 80 MB of blocks, about 5 s of which is `images.picked` (§10.34).

## 7. CI

From C1 the x86_64 Linux job finds GPU tests by tag and runs them on Ubuntu's Mesa under the validation layer, as built:

```yaml
      # Every test tagged `gpu`, on Mesa's lavapipe, a driver that needs no
      # GPU, under the Khronos validation layer and its checks of
      # synchronization. The layer prints what it finds on stdout, which a
      # test compares with its .out. Tests run one at a time, since lavapipe
      # takes every core. Ray tracing is not required, so a test also tagged
      # `rays` runs only where this Mesa traces rays.
      - name: Test on lavapipe
        if: matrix.os == 'ubuntu-24.04'
        run: |
          sudo apt-get update
          sudo apt-get install --yes --no-install-recommends libvulkan1 mesa-vulkan-drivers vulkan-tools vulkan-validationlayers
          vulkaninfo --summary
          if vulkaninfo | grep -q VK_KHR_ray_tracing_pipeline; then
            gpu_tests='attr(tags, "\bgpu\b", tests(//...))'
          else
            echo "::notice::lavapipe has no VK_KHR_ray_tracing_pipeline here: the tests tagged rays were not run"
            gpu_tests='attr(tags, "\bgpu\b", tests(//...)) except attr(tags, "\brays\b", tests(//...))'
          fi
          bazelisk test --local_test_jobs=1 --test_env=VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation --test_env=VK_LAYER_VALIDATE_SYNC=1 \
            $(bazelisk query "$gpu_tests")
```

H3 adds, after it:

```yaml
      # Cooperative matrices: lavapipe has VK_KHR_cooperative_matrix from Mesa
      # 26.0. Only cooperative_test runs on the PPA's Mesa.
      - name: Test cooperative matrices on a newer lavapipe
        if: matrix.os == 'ubuntu-24.04'
        run: |
          if sudo add-apt-repository --yes ppa:kisak/kisak-mesa \
              && sudo apt-get update \
              && sudo apt-get install --yes --only-upgrade mesa-vulkan-drivers \
              && vulkaninfo | grep -q VK_KHR_cooperative_matrix; then
            vulkaninfo --summary
            bazelisk test //packages/graph_vulkan:cooperative_test
          else
            echo "::warning title=cooperative_test was not run::no lavapipe with VK_KHR_cooperative_matrix"
            echo "cooperative_test was not run: no lavapipe with VK_KHR_cooperative_matrix" >> "$GITHUB_STEP_SUMMARY"
          fi
```

- **Tags.** A test that needs a driver, or builds SPIRV-Tools through `spirv_check`, is `["manual", "gpu"]`. `bazel query` sees `manual` targets, `bazelisk test //...` does not, so no list is kept in `ci.yml`, and the other runners never build SPIRV-Tools. C1 tags the existing GPU tests and `fences_test`, and replaces AGENTS.md's list of them with the query. A test that needs ray tracing is also tagged `rays`, and CI runs those only where `vulkaninfo` lists the extensions, as it runs the traced picture today: ray tracing is not required (§10.34).
- **The layer** is Ubuntu's 1.3.275, with its checks of synchronization, which count what shaders read and write; any message fails a test. A message about what is not wrong is muted by its VUID (§10.24); C1 found none on Ubuntu's Mesa.
- **The cooperative test** is `["manual", "cooperative"]` and runs only in H3's step, gated on the PPA and the extension (which covers lavapipe's AVX2 need). A skip is a warning on the checks and a line in the run's summary; H3 is done only once the test has run there.
- **Time.** Tests run one at a time (`--local_test_jobs=1`), since llvmpipe takes every core. A GPU test should take at most 15 s on CI; one past 30 s gets a smaller scene or `timeout = "moderate"` (§8.1). About 30 GPU tests make the step some 5 to 10 minutes, plus minutes for SPIRV-Tools when the cache is evicted (§10.25). The job's cap is 45 minutes and its slowest run today 11.5; if it nears 30, the lavapipe step moves to a job of its own, beside the others. Since P4 `cornell_test` and `frames_test` filter, and take 10 s here, 9 of them the host building svgf's kernels (§10.36); `emissive_test` and `furnace_test` compile the radiance alone, which no filter is made for.
- **Mesa.** Ubuntu's 25.2.8 has device addresses, descriptor indexing, scalar layout, 16-bit storage, `shaderFloat16`, BC formats, dynamic rendering, synchronization2, ray query, acceleration structures and ray-tracing pipelines. The PPA's is unverified, so the step tests for the extension, not a version. Nix's lavapipe cannot load into a noble process (glibc); the other way works: noble's Mesa, loader and layer, unpacked from their packages with the libraries they need, run a program built here as CI's step does (C1).
- **The first picture.** `renderer`'s `frames_test` runs the app in this step on BoxTextured at 64 by 64 and checks the colours at chosen pixels (P2b): since P3b, two frames path traced under the sky, two in flight, and the colours of the second, filtered since P4; the PNGs it writes stay in the test's directory, and CI uploads nothing.
- **SPIRV-Tools** comes from the BCR (`spirv_tools` 2026.3) and builds under the hermetic clang without a warning, on the Linux runner only (§10.8).

## 8. Tests

### 8.1 How pictures are checked without flaky comparisons

- No image is compared across drivers in CI (CI's lavapipe on LLVM 20, this machine's on LLVM 21, NVIDIA).
- Exact checks are of words: ids, hit or miss, counts, keys, RGBA8 where the input is exact.
- +, −, ×, integer functions, comparisons, `select`, conversions and bitcasts agree with the host bit for bit, by `NoContraction` and `SignedZeroInfNanPreserve`, with numbers kept out of f32's denormal range, which neither device preserves. Division is allowed 3 units in the last place (Vulkan's 2.5); square roots 5, since Vulkan derives them from `inversesqrt` (2 units) and a division; lengths and normalizations 8, which add a dot product. Transcendentals keep `agree(…, 0.001)`.
- Statistical checks compare means and variances over regions with host values from the same graph code, printed as thresholded facts.
- Tests print words, counts or rounded numbers, never raw floats, and nothing on stderr. Pixels are chosen inside triangles.
- Every module a test builds passes `spirv_check`, through `graph_vulkan.modules` where graph_vulkan built it; every GPU test runs under the layer.
- Locally only: goldens by PSNR ≥ 40 dB against a 4096-frame host reference; timings on the 5090. As built (P4), the reference is 4,096 frames accumulated on the 5090, since the host works a node out in a fifth of a microsecond, and the PSNR is of 8-bit sRGB pictures at an exposure of 8, at which Sponza's inside is seen: at the app's exposure of 1 it is nearly black, a mean of 0.8 of 255, and gives 56 dB.

**Calibrate first** on this machine's lavapipe, which matches CI's features within about 2× its speed; pipeline creation is expected to dominate. On NixOS: `--test_env=LD_LIBRARY_PATH=<vulkan-loader>/lib`, and `VK_DRIVER_FILES=<mesa>/share/vulkan/icd.d/lvp_icd.x86_64.json` for lavapipe. **Timeouts**: `volute_test` is `small` (60 s); a test past 30 s here gets `timeout = "moderate"` or a smaller scene (`cornell_test` and `grown_test` may). New Vulkan code is also run by hand, as the binary, on the 5090 and this lavapipe with `VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation`, `VK_LAYER_VALIDATE_SYNC=1` and `VK_LAYER_SYNCVAL_SHADER_ACCESSES_HEURISTIC=1`, without which this machine's 1.4.363 layer does not count what shaders read and write, printing nothing. Under `bazelisk test` the layer loads here with `--test_env=XDG_DATA_DIRS`.

### 8.2 What each package tests

| Package | On the host (all four runners) | On lavapipe (`gpu`) | Locally |
| --- | --- | --- | --- |
| `std` | `std_text/03` (R2): `parse_f64` exact on integers, exponents, `+8`, `1.`, `.5`, `-0`, extremes and a tie, refusing `1x`, spaces, `inf`, `nan`, `0x1p3`, empty, `-`, `.`, `1e`, `1e+`, `--1`. `std_process/01` (R6): `one`, `two words`, `ünïcødé` | — | — |
| `json` | `read_test`: every kind, escapes, surrogates, order, a glTF's JSON. `refused_test`: RFC-refused numbers and 25 malformed texts with their byte; nesting past 128 | — | — |
| `gltf` | `read_test`: Box.glb, BoxTextured, `quads.gltf`'s features, counts, bounds and facing normals and tangents. `refused_test`: each refused file, missing files, bad base64, a cycle, not JSON, GLB 1 | — | Sponza: 103 primitives, 262,267 triangles, 25 materials, 3 MASK |
| `images`, `bcn` | `mips_test`: sizes, sRGB halving, coverage kept. `encoded_test`: exact solid, two-colour and alpha blocks; a picture not of whole blocks made whole; decodes within bounds. `misshapen_test`: a picture with fewer channels than its format reads ends the program (no `out`) | — | — |
| `shader` | each function against Volute's operators where Volute defines them, and the defined cases against `doc/shader.md`'s values; `Ty`; folding and sharing as text; `mixed`, `unpacked`; schedules as text; the chain's and phase walk's errors. `volute_error_test`s: a wrong field, a mixed comparison, `ddx` in compute, a `Writable` without the state, a get before a barrier, a put to an array being read, a misfit tile | `compute_test`: `sums`, a loop holding a branch, a load outside gives 0, a store outside is dropped; `square_test`. `raster_test`: a demote, an output of the wrong kind refused, the four-target G-buffer. `workgroups_test`, passes recorded by hand in the device's subgroups: a sum in two dispatches, a scan of 65,536 numbers in three, counts by atomics, a broadcast and a ballot, workgroup memory and a subgroup size refused. `queries_test`: the walk's hits at ≥ 99.9%, a single-sided triangle met from its front only, a fragment's shadow ray. The `picture_*` tests | subgroups of 32 on the 5090 |
| `graph` | typed functions against Volute's operators where defined, exact; defined cases against the stated values (division by 0, `MIN / −1`, shifts past 31, saturating and NaN conversions, `leading_zeros(0)`, NaN through `min` and `max`); `select` with ∞ and NaN arms; mixed structs by `field`; one kernel with shared values and several stores, by `program.shown`; a field of a map lowers to no buffer; `gather` clamped at both edges and from an empty axis; `shifted`; `place`; a fold over an empty axis; a carried counter and a moving average; `vec`; products of every kind; slopes of `select`, a product, `min`, `max`, `abs`, `pow`, `sin`, `cos`; `grad` through a `gather` traps | `numbers_test`: every function and kind against the host by §8.1, past the 2-D line | — |
| `graph_vulkan` | — | `pass_test`: a reversing pass; two programs sharing the cache. `frames_test` (V3): three in flight over 8 frames, a carried counter, sum and two swapping `u32` states, a refused frame, against the host. `textures_test` (V2): BC1 at each level and past the last, RGBA8 at each texel and past its edges by two pairs of wraps, white past the scene's and past 4095, sampled at a level by a pass; the BC1 by derivatives in a fragment stage at 1, 2, 4 and 8 texels to a pixel, each its level; each texture refused, and sampling by derivatives in compute refused by the writer. `sort_test` (V4): 0, 1, 2, 63, 64, 255, 256, 257, 1000, 65,536 and 65,537 pairs, keys that tie, keys of every digit of each byte, and 300 keys all of the last digit, each sorted as a merge sort on the host sorts it, in five pipelines. `pooling_test` (V5): 100 chained steps in two memories of made buffers, a state carried five frames two in flight, each against the host, and a load past a pooled value's end gives zero. `picture_test`. `products_test`: the general kernel on f32, i32, u32, bf16 equals the host's words. `features_test` | `cooperative_test` bf16 16×16×16 on the 5090; the sort's time on the 5090 (V4) |
| `graph_vulkan` (gated) | — | `cooperative_test`, in H3's step: f16 products of 1×1×1, 7×9×13, 33×17×40, 64×64×64, batch 3, transposed, within relative 1e−2 and NMSE 5e−4; prints `f16 cooperative: true` | — |
| `vulkan` | `values_test`, `generated_test` | `fences_test` (R1). Its `compute_test` moved to `shader` as `square_test` in S2c; the `picture_*_test`s move there in S6 | — |
| `bvh` | `built_test` (R5): sizes; over seeded and degenerate sets every triangle in one leaf, boxes hold what is under them, at most 4 a leaf, corners and flags kept. `traversed_test` (R5): host walks against brute force on 10,000 rays, with a cut, boxes from inside and out, rays of NaN and ∞ | `traced_test` (B1): `traversed_test`'s scenes and rays but two (§5.4), 65,536 seeded rays with a cut and without, a tree of no triangles and one of one, and rays whose `t_min` is below 0 or NaN, which miss; closest hits and occlusion in one program, against the host walks: ids at ≥ 99.9%, `t` within 1e−5, `u` and `v` within 1e−3, occlusion the same. `cutout_test` (B1): a quad of two tested triangles, each with a hole by the words of an input, before a wall, and again with the second's texture clear, sampled at level 0; the same untested, and alone. `grown_test` (B2): `built_test`'s scenes, a thousand triangles of one middle and two triangles among them (which `built_test` gained), grown on the GPU: every triangle in a leaf of its own, boxes hold what is under them, corners and flags kept, at most 30 + ⌈log₂ T⌉ nodes deep. `trees_test` (B2): `traced_test`'s scenes and rays walked through grown trees, against the host walks of built ones, as `traced_test` checks them | Sponza's tree grown in about 0.4 ms, and 720p's camera rays walked through it in about 0.9 ms where the SAH tree takes 0.35, on the 5090 at `-c opt` (B2) |
| `svgf` | `filtered_test` (F1), on `graph.cpu`: at 32×32 noise over an edge loses ≥ 3× deviation in a frame, means kept to 2%, no bleeding; over 34 frames at 4×4, length grows to 32 and stops, a moved guide disoccludes, `fresh` discards; a pixel's colour after six frames their mean within a millionth (P4) | through `renderer` | — |
| `renderer` | `lambert_test` (P3a): 4,096 directions that `cosine` draws on `graph.cpu` about each of ten normals, on each side of every axis, near the poles where the frame turns, and between, from Roberts' R2 sequence: of length 1 and above the normal, weighing the albedo within 1e−6, cosine 2/3 and its square 1/2 on average within 0.001, leaning no way. `brdf_test` (P3a): `sampled` on `graph.cpu` gives the bits of the BRDF's formulas written on the host, in 576 cases about four normals; by those, white, gold and a half-metallic red at roughness 0.3, 0.6 and 1, each seen at 0°, 30°, 60° and 80°: the mean weight of 131,072 samples from Roberts' R3 sequence is `∫ f cos` summed over a grid of 512 × 512 directions within 1% (0.14% at worst), from 0.95 to 1.25 of a white furnace for white and at most 1 for the others; the pdf summed over the sphere is 1 within 1%; no weight is not a number. `stages_test`: a camera's axes, tangents and spread, where its view-projection puts the target, the view's corners and a point twice as far, and `camera_numbers`' order against `reflect.of(Camera)` (P1); a 5 × 3 frame's rays, each from the eye from 0 to ∞, the middle one along the view, and each through its pixel's middle as the host works it out (P2a); PCG of five words, the seeds of a 4 × 3 frame and two dimensions they draw, and the tonemapped words of eight colours, one exposed 4 times as long, each as a reference in Python gives it, and of a NaN, black (P3a); a bounce at a hit, at a miss and, of 1,024 paths, at the third bounce, against `brdf.sampled` of the same numbers (P3b, §4.5); a first frame of 2 × 2 hits and misses filtered into its light within a millionth (P4). `scene_test` (P1): BoxTextured (K = 0), `quads.gltf`, and models made in the test: five materials, with clusters and cards of both sides, one a `MASK` of cutoff 0 among the clusters; cards alone (C = 0); nothing; and a card whose BC3 levels keep their coverage at the texel alpha that its base colour factor and cutoff set, whose metallic-roughness holds its picture's green and blue, and whose normals are made a length of 1 at each level. `frame_test` (P3b): the program of a frame of its picture and its radiance, of no cards (K = 0) at 2 and 4 bounces and of a card alone (C = 0) at 2: 2B + 2 passes, the hits, B + 1 surfaces and B walks, and 2B + 6 kernels; params 0, 32 `f32`s, and 1, one `u32`; no states; outputs of H × W `u32`s and H × W × 3 `f32`s. Since P4, of its filtered light too, carrying: 2B + 16 kernels; states 0, H × W × 13 `u32`s, and 1, 32 `f32`s; a third output of H × W × 3 `f32`s. Since P5, of two clusters too: the sort's step and 2B + 17 kernels | `hits_test` (P2a): at chosen pixels of 16 × 16, a triangle before a double-sided wall turned away, a single-sided triangle turned away culled, a checkered single-sided card whose holes show the wall, and a double-sided card turned away whose holes show nothing; the same without the cards (K = 0) and of the cards alone (C = 0); each hit the host walk's, `t` within a relative 1e−4 and `u` and `v` within 1e−4; every module valid. Since P5, five sheets of a cluster each, drawn in the leaves' order, back to front, and in the sort's, front to back, the single-sided first: the same hits, and each sheet seen where no nearer one is. `surfaces_test` (P2b): at chosen pixels of 16 × 16, each surface the host's within 1e−5 at the hit the GPU drew: where it is, its triangle's normal and its interpolated one, and a material that gives off light; a normal leaning behind its triangle turned into the hemispheres of its front and the view; a double-sided triangle seen from behind, both normals turned toward the ray; a normal map's bend; a checker of 32-texel cells sampled at the camera's cone, the mean of its cells within 0.02, and at a spread of 0, a cell's white; a miss, zeros but the sky; the albedo frame's words of the sky and of a white triangle, exact; every module valid. `frames_test` (P2b): the app on BoxTextured at 64 × 64, a corner the sky and the logo's grey, blue and green on the box's front, each pixel the nearest of those colours; since P3b, of the second of two frames path traced in the sky's light. `agreement_test` (P3b): the hits test's scene at 64 × 64 from a little off the axis, the walk with the cards' cutout meeting the triangle drawn at ≥ 99% of the pixels. `emissive_test` (P3b): a quad giving off (2, 3, 4) under a black sky, its pixels' radiance exactly (2, 3, 4) and the others' 0, at 16 × 16 and 2 bounces. `furnace_test` (P3b): a white quad under a white sky, seen head on: the mean of 8,192 paths, 8 frames of 32 × 32, the mean of as many throughputs of the first bounce that `bounced` works out on `graph.cpu` for the same surface, within 4σ of both. `cornell_test`: 64×64, 2 bounces, 8 frames, finite, halves within 10%, variance falling below a quarter; P3b built it but the variance: the Cornell box of `models/cornell.gltf`, 8 frames two in flight, every number finite, the mean of the first four within 10% of the last four's, the left wall red and the right green, and `determinism_test` as its last clause: the same frames one at a time give the same numbers, and two frames differ; every module valid. P4 built the rest, of the frames carrying their states: the light filtered finite, as bright as the light within 10% and its halves too, and each pixel varying over the last four frames less than a quarter as much as the light, about a three-thousandth; the same frames one at a time give the same numbers filtered too. | Sponza's scene: 8.7 s at `-c opt` (P1). Sponza's albedo at 1080p (P2b): the app in 4.7 s at `-c opt` on the 5090 and 4.6 s on lavapipe, about 0.3 s more than at 16 × 16 on each. P4, Sponza at 720p from inside, filtered, at an exposure of 8, against 4,096 frames accumulated on the 5090: 41.2 dB from the 64th frame (§4.6). P4, at `-c opt`, 4 bounces, filtered, a frame read back: the Cornell box at 256² in 0.59 ms on the 5090 and 26 ms on lavapipe, Sponza at 720p from inside in 10.8 ms and 560 ms, where unfiltered they take 0.35 and 10.4 ms, 6.6 and 360 ms. P5, at `-c opt` on the 5090: sorting Sponza's 3,552 clusters takes about 0.08 ms a frame; Sponza at 720p from inside, filtered, 10.92 ms a frame where it took 10.85 before P5. P3b, at `-c opt`, 4 bounces, a frame read back: the Cornell box at 256² in 0.3 ms a frame on the 5090 and 10.6 ms on lavapipe, BoxTextured in 0.3 and 5.3 ms, Sponza at 1080p from inside in 11.5 ms on the 5090 and 591 ms on lavapipe |
| `spirv_check` | — | `spirv_check_test` (C1): a block of two vec3s that only scalar layout packs is taken; one whose second vec3 overlaps its first, and a compute shader of no size, are refused | — |

Fixtures are small and vendored with licences; other scenes are `Model` values in Volute, so CI fetches nothing. The Cornell box is `packages/renderer/models/cornell.gltf`, which `models/cornell.py` writes, so that the app draws it as any scene (P3b): its six walls face in and are single-sided, so the camera before it sees through the front wall that keeps every path inside, and its light is a sixth of the ceiling at two fifths of the Cornell box's radiance, met more often by paths that only the BRDF draws. Sponza is never vendored.

## 9. The stack of pull requests

**Base.** main → #1144 (`images`) → #1145 (`std`) → `graph`, to be opened. The stack sits on `graph` in the table's order, one linear stack of drafts linked with `gh stack`, merged by nobody, building both documents.

**Done**, for every pull request: CI green on all four runners and in the lavapipe step under the layer; `//bazel:check` and `//bazel:format` change nothing; the documents it touches say what is true (`doc/graph.md`, `doc/vulkan.md`, `doc/shader.md`, this one, AGENTS.md); new Vulkan code run by hand on the 5090 and this lavapipe under validation with no message; nothing on stderr; each new package has its `sources` filegroup listed in `tests/BUILD.bazel`'s `DATA`.

**Sizes** are lines changed without generated files, documents and fixtures: S < 200, M 200–500, L 500–1000, XL above. A row planned here that grows past 1000 lines splits along its scope into two. R1 to R6 were built before this plan; R3 and R5 pass 1000 by their tests (R3's code is 970 lines, R5's 567) and stay whole, each one package that reviews whole, unless the user asks (§10.33). G2 passes it by its tests too, §8.2's rows of each function of each kind on the host and the GPU (its code is 599 lines), and stays whole unless the user asks.

**Builds from** names the rows whose code a pull request needs. Each is built in its own worktree from those rows, against this document's interfaces, and rebased into place once the row below is green.

| # | Branch | Scope | Tests | Done also means | Builds from | Size |
| --- | --- | --- | --- | --- | --- | --- |
| D1 | `renderer-design` | `doc/shader.md` and this document; AGENTS.md lists them | — | they agree with each other and with R1 to R6 | `graph` | S |
| R1 | `vulkan-additions` | §3.13's R1 lists; the fence rule; `volute_vk__held_by` | `values_test`, `generated_test`, `fences_test` | built; the apps print as before | `graph` | M: 270 and the bindings |
| R2 | `json` | `packages/json`; `parse_f64` over `volute_parse_f64` | `read_test`, `refused_test`, `std_text/03` | built; exact on all four runners | `graph` | L: 563 |
| R3 | `gltf` | `packages/gltf`, `gltf.space`, fixtures | `read_test`, `refused_test` | built | R2 | XL: 1,459, of which 232 tests and 256 the fixture script |
| R4 | `bcn` | `stb.BUILD`; `images` additions; `packages/bcn`, `encoders.c` | `mips_test`, `encoded_test`, `misshapen_test` | built | `graph` | L: 649 |
| R5 | `bvh` | records, `built`, host walks, brute force | `built_test`, `traversed_test` | built | `graph` | XL: 1,039, of which 471 tests |
| R6 | `process-arguments` | `std.process.arguments` over two externs; the runtime's `main.c` hands it `argc` and `argv`; Windows' `CommandLineToArgvW` with `shell32`; `volute_test`'s `args` | `std_process/01` | built; four runners | `graph` | S: 134 |
| P1 | `renderer-scene` | `Scene`, `scene` (mips, coverage, BCn, slots 0 and 1, clusters, sides, the tree and flags), `Settings`, `Camera`, `camera`, `camera_numbers` | `scene_test`; `stages_test`'s camera clauses | built; Sponza's scene builds locally in 8.7 s at `-c opt` | R3, R4, R5 | L: 1,000, of which 483 tests |
| L1 | `staging-language` | gaps 1 to 5; `volute_error_test` in `bazel/defs.bzl`, which compiles a program when the test runs and passes where the compiler stops with the error it names | `index_of` (`std_reflect/02`); `missing-field` (`std_reflect/04`; `06` of an array); `bytes_of` against `offset_of` (`std_reflect/03`; `05` refused); the instance field (`instances_and_search/03`); the two-way row's `cannot-infer` (`effects/05`), the one-way row's `f32 0 bool 1` (`effects/04`) and a closed row's `type-mismatch` (`effects/06`); errors as `volute_error_test`s | built; each test fails with `graph`'s compiler and passes with L1's | `graph` | L: 800, of which 192 tests |
| C1 | `gpu-checks` | `packages/spirv_check`; tags and the query, AGENTS.md's list replaced; the layer in CI; tests needing ray tracing tagged `rays` and run where the device offers it | `spirv_check_test`; every GPU test under the layer | no list in `ci.yml`; a pipeline made wrong on purpose failed in CI once | `graph` | M |
| K1 | `vulkan-features` | §3.13's K1 entries; `open` turns on §3.5's features and extensions | `features_test`: a device opens, its subgroup sizes are powers of two around the subgroup size and a compute stage may ask for one, f32 NaN, ∞ and −0 kept, and a device that lists no extension offers no optional group | graph_vulkan's tests pass on CI's lavapipe under the layer | R1 | M |
| S1a | `shader-nodes` | nodes, hashing, equality; `Ty` with `Unstaged`; the table of functions, its host evaluation guarded where Volute traps, its defined cases; `ordered`, `evaluated`, `shown` | functions and defined cases (§8.2) (`functions_test`); `Ty` of records; a value made twice is one node, and two made of an input and a constant whose ops' tags and numbers would cancel out are two (`nodes_test`) | built | L1 | L: 1011, of which 324 tests |
| S1b | `shader-values` | `Rep`, `Number`, `Arith`, `Bits`, `Integer`, `Compare`, vectors, smart constructors; `field`, `with`, `part`, arrays, `zero`, `select`, `mixed`; `unpacked` went to S1c, which has buffers | folding and sharing as text; `mixed` (`values_test`); field and comparison `volute_error_test`s (`wrong_field_test`, `mixed_comparison_test`) | built | S1a | L: 623, of which 69 tests |
| S1c | `shader-effects` | `State`, `After`, `Scope`; `branch`, `loop`; `Address`, `Writable`, checked accesses, each reading at `select(at < count, at, 0)`; `unpacked` | regions and effects as text (`effects_test`); a `Writable` without the state as a `volute_error_test` (`writable_without_state_test`) | built | S1b | M: 351, of which 118 tests |
| S2a | `shader-schedule` | the compute stage, `Invocation`; link for one stage, which compute needs none of; the schedule and its chain checks | schedules as text and the chain's two errors (`schedule_test`) | built | S1c | M: 479, of which 99 tests |
| S2b | `shader-writer` | the writer for compute: SPIR-V 1.6, `PhysicalStorageBuffer64`, the memory model, leaf types declared once, `NoContraction`, `SignedZeroInfNanPreserve`, capabilities from instructions | `spirv_check` on every shader S1 and S2a build; `written_test` on doc/shader.md's fused map, fold and store, which `compute_test` runs on the device | — | S2a, C1 | L |
| S2c | `shader-compute` | `Pipelines`, the layout, `modules`; graph_vulkan runs a `Shader` with push constants and checks limits; the `compute` app and `square.comp` move to shader's tests, with doc/vulkan.md's and AGENTS.md's words on them | `compute_test`: the kernels through one cache, sums in a loop that holds a branch, a load past the end giving 0 and a store past it dropped, a kernel run twice on one pipeline, two dispatches refused at limits; `square_test`; in CI under the layer | built; no `.comp` left | S2b, K1 | M: 243, of which 38 tests, and the app's 361 lines gone |
| V1 | `graph-vulkan-passes` | §3.5's addresses, table, `Given`; §3.10's operators and passes, a pass's `Shader` run through S2c's `dispatch` and cache; a kernel, still `graph_vulkan.spirv`'s words, given its push words as a pass is, its pipeline made for its step with the one layout and its words in `modules`; `raster` an operator keeping `Drawing(V)`, its pipeline made with the one layout | `pass_test`: a pass built with `shader` between kernels, a second program keeping the pass's pipeline, steps of no places recording nothing, 60 push words taken and 61 refused; `numbers_test`, `picture_test` unchanged | built | S2c | L: 545 lines added and 286 removed, 117 of them the test |
| G1a | `graph-vulkan-on-shader` | `graph_vulkan.kernels`, which holds `Given`, builds kernels with `shader` from the step's `Expr` read as an `f32` of the shader, for the device's subgroups: maps, folds as loops, views as word arithmetic, slots from push words; each kernel recorded as a pass of its own `Shader`, its pipeline through the cache; `spirv.volute` and V1's `kernel_dispatched` go, the 65535 workgroups to a row moving into graph_vulkan | graph_vulkan's tests unchanged but `pass_test`'s count of pipelines, 4 to 3, as its kernels share theirs; `numbers_test`, `picture_test` and `pass_test` check every module with `spirv_check` | built; one SPIR-V writer; the tests print the same on lavapipe and the 5090 | V1 | L: 234 lines added and 521 removed, of which `spirv.volute` 452 and the tests 72 |
| G1b | `graph-elements` | `Step.Kernel.element` a shader value made through shader's constructors as a program is lowered: inputs of the step's loads, fills as constants, a comparison as `f32(gt(a, b))`; `Function` shader's, slopes graph's own (`graph.slopes`); `graph.cpu` through `ordered`, `evaluated` and `worked_out`; graph_vulkan's `substituted` makes an element again over its loads, and reading `Expr` goes; `program.shown` writes an element as `shader.shown` does; shader's host `min` and `max` of floats `std.math`'s, as its writer's are | graph's suite on both back ends; a map's and a fold's programs as text (`elements_test`); `cpu_ops_views_broadcast_and_batched_matmul/01` and `symbolic_grad_and_second_derivative/01` expect shader's text, `mul(1, %0)` folded; `functions_test` checks `min` and `max` against `std.math` for every pair; `review_regressions/01`'s greatest number passes over a NaN | built; no other expected output changes but `functions_test`'s `min` and `max` of NaN; graph_vulkan's tests print the same on lavapipe and the 5090 | G1a | M: 242 lines added and 235 removed, of which the tests 64 |
| S3 | `shader-raster` | vertex and fragment stages: `Vertex`, `Pixel` without `sample`, state, outputs by shader's `Format`, depth, demote; `shader.link` with varyings; a derivative scheduled in its region; the cache keyed by a pipeline's stages, `bind` split out of `dispatch`; `Drawing(C, V)` with vertices pulled, its pipeline through the cache, `raster.drew` into targets of several formats; `corner.vert`, `pixel.frag`, their `.spv` and BUILD comment go | `picture_test` the same; `raster_test`: varyings linked, the format errors, a derivative in compute refused by the writer, a four-target G-buffer with demoted pixels; `ddx` in compute as a `volute_error_test` (`ddx_in_compute_test`); `schedule_test`'s derivative before a branch and a value used from another stage | built; graph_vulkan has no GLSL and no `.spv`; the GPU tests print the same on lavapipe and the 5090 | V1 | L: 1,192 lines added and 417 removed, 325 of them tests |
| G2 | `graph-numbers` | §3.1 for F32, I32, U32: shader's functions and the operators on flows of each kind, a comparison a `u32` 1 or 0, `select`, `convert`, `bitcast`; `Fill { bits }`, `place` (shader's `Op.Place` leaf), `number`; slopes; buffers on the host as words; shader's constructors fold a `bool`'s conversions; §3.3: a struct of several kinds is `U32` words, `field` and `cast` of another kind an `Op.Cast` view, `View.kind`; folds stay `f32` | `numbers_test`: each function of each kind against Volute's operators and the defined cases, `select`, places, a struct's fields; `slopes_test`: each new slope against nudging; graph_vulkan's `numbers_test`: every function of each kind against the host by §8.1, places past 65,535 workgroups and along a fold, a struct's fields | built; old tests' outputs unchanged, `elements_test`'s `f32(gt(a, b))` included; graph_vulkan's tests print the same on lavapipe and the 5090 | G1b | XL: 981 lines added and 203 removed, of which the tests 585; its code alone 599, L |
| G3a | `graph-buffers` | §3.2's buffer rule without `uses`, a product's operands held in buffers; views pushed into maps, a cast of one its bitcast; a reshape that only adds or drops axes of 1 keeps its pitches; `pack`, its element a composite of its parts stored one after another, their slopes; values of no places, `Buffer.count` at least 1; `graph.vec` | `kernels_test`: a pack's shared product worked out once, a field of a pack a view of its buffer and a field of a map no buffer, a product's operand worked out once, slopes through a pack, values of no places, `vec`, and a bounce's shading and ray as text; graph_vulkan's `numbers_test`: a pack of two kinds and its fields, and values of no places, against the host; `cpu_ops…/01` and `symbolic_grad…/01` expect their shared values worked out in one step, and `review_regressions/01` a 30-deep diamond in one | built; the bounce, 83 functions of numbers, lowers to one kernel; graph_vulkan's tests print the same on lavapipe and the 5090 | G2 | L: 658 lines added and 159 removed, of which the tests 315 |
| V2 | `graph-vulkan-textures` | §3.6: `Texture`, `Textures`, `textures`, `sampling`; shader's `sampled_at` in any stage and `sampled` by derivatives, indexes clamped to 4095 and `NonUniform`, and `texture_count` for both packages | `textures_test`: BC1 at each level, bytes by their wraps and white past the set, sampled by a pass; a fragment stage sampling by derivatives at 1 to 8 texels a pixel; the textures refused, and sampling by derivatives in compute refused by the writer | built; the test prints the same on lavapipe and the 5090 | S3, V1 | L: 845 lines added and 18 removed, 314 of them the test |
| P2a | `renderer-hits` | `constants` of what the hits read; camera rays; `renderer.hits` (§4.2): two pipelines, pulled vertices, four draws, leaf order, the operator made for the scene's `sides`; shader's `tested` fragment stage and `rgba32_uint`; graph_vulkan's depth, cull mode as it draws, and `raster.rendered` | `stages_test`'s ray clauses; `hits_test` but its order clause | built; the GPU tests print the same on lavapipe and the 5090 | G3a, V2, P1 | L: 753 lines added and 79 removed, of which the tests 312 |
| P2b | `renderer-surfaces` | `renderer.surfaces` (§4.3) with ray cones and normal maps, the sky and the textures' sizes in `constants`; `albedo_frame`; the app, one frame at a time; a `volute_test`'s `args` naming files of its `data` | `surfaces_test`; `frames_test`, the app in CI's step | built: **the first picture**, BoxTextured's albedo as a PNG in CI's step; Sponza's locally, at 1080p in 4.7 s at `-c opt`; the GPU tests print the same on lavapipe and the 5090 | P2a, R6 | L: 697 lines added and 21 removed, of which the tests 340 |
| B1 | `bvh-walk` | `Tree`, `constant`, `Cutout`, `plain`, `closest`, `occluded`, `operators` in `bvh.walk`; `Sampling`, `Nodes`, `Shading`, `Tracer`, `trace`, `with_walk` in `bvh.tracers`; the walk as a pass made with `with_walk`; `shader.as_records` | `traced_test`, `cutout_test` | built; the tests print the same on lavapipe and the 5090 | G3a, V2, R5 | L: 913 lines added and 5 removed, of which the tests 472 |
| G4 | `graph-carried` | §3.4: `state`, `carry`, `carrying`, `initial`, `Ran`, `run_after`; `of` and `cpu.run` kept | `carried_test`: a counter, a moving average, two states that swap, a first run, states refused | built | G3a | M: 230 lines added and 34 removed, 84 of them the test; its code alone 180, S |
| V3 | `graph-vulkan-frames` | §3.7's placement, staging, readback; §3.8's flights as `Frames`, `frames`, `submit`, `outputs`, `run` a frame of one flight; states zeroed and carried; `compile` kept | `frames_test`; graph_vulkan's other tests unchanged | built; three in flight give the host's outputs and state on lavapipe and the 5090 | G4, V1, R1 | M: 353 lines added and 119 removed, 122 of them the test |
| P3a | `renderer-brdf` | PCG, the BRDF and its sampling (§4.5), tonemapping (§4.7), as graph values in `renderer.random`, `renderer.brdf` and `renderer.tonemap`; `sampled` reads a `Patch` (§2) | `lambert_test`, `brdf_test`; `stages_test`'s tonemap and PCG clauses | built; `brdf_test` checks `graph.cpu`'s samples bit for bit against the BRDF's formulas on the host, which its statistics use | G3a | L: 721 lines added and 5 removed, of which the tests 459 |
| P3b | `renderer-paths` | `Bounce`, roulette, radiance; the cards' cutout (§4.4); the paths; two frames in flight; graph copies a value handed to operators once | `frame_test`; `stages_test`'s bounce; `emissive_test`, `furnace_test`, `cornell_test` but SVGF, with `determinism_test` its last clause; `agreement_test`; `frames_test` path traced | built: **the first path-traced picture**, BoxTextured's in CI's step; the Cornell box and Sponza at 1080p locally, Sponza in 11.5 ms a frame on the 5090 at `-c opt`; the GPU tests print the same on lavapipe and the 5090 | P2b, P3a, B1, V3 | L: 749 lines added and 74 removed, of which the tests 538 and 30, the code alone 211 and 44; and the Cornell box's script, 219 lines, and its glTF |
| G3b | `graph-gathers` | clamped `gather`, `shifted`; `Folder.Min`; slopes of `place`, `gather`, `min`; views pushed into gathers and places; `shader.evaluated` hands `given` its node's inputs | `gathers_test`: a gather clamped at both edges, of records, and from an empty axis; `shifted` as one step; a field of a gather reading that field alone; `min`, of no numbers, and its slope shared among ties; a place passes no slope. `gathered_slope_test`: `grad` through a `gather` traps. graph_vulkan's `numbers_test`: a clamped gather, a shift, `min` and fields of a gather against the host | built; folds stay of `f32`s; graph_vulkan's tests print the same on lavapipe | G3a | M: 428 lines added and 136 removed, of which the tests 180 |
| F1 | `svgf` | `packages/svgf` (§4.6), its `sources` in `tests/BUILD.bazel`'s `DATA` | `svgf`'s row: `filtered_test` | built; the test takes 10 s here unoptimized | G3b | M: 473 lines, of which the test 192 |
| P4 | `renderer-svgf` | demodulation, history, the camera before, remodulation; `Frame.filtered` and `carried`, `filtered`; demodulation by reflectance (§4.5); svgf's mix by `1 / length′` and its history of the mix (§4.6); `graph.vec`'s `/` | `cornell_test` whole; `frame_test`'s states; `stages_test`'s filter; `filtered_test`'s mean | built: each pixel of the Cornell box varies over four frames about a three-thousandth as much filtered; Sponza at 720p 41.2 dB from the 64th frame on the 5090, in 10.8 ms a frame at `-c opt`; the GPU tests print the same on lavapipe and the 5090 | P3b, F1, G4 | S: 188 lines added and 80 removed, of which the tests 101 and 47 |
| S4 | `shader-workgroups` | workgroup memory's phases: `shared`, `put`, `get`, `synced`, `phased`, and the phase walk of the scheduled steps; atomics, `added_to` in workgroup memory and in a `Writable(u32)`; subgroup sum, scan, broadcast, ballot, `invocations`, `subgroup_size`; a compute stage's `subgroups`, asked for whenever it uses them or reads its subgroup or lane, and the `shared_bytes` of its arrays, which graph_vulkan asks for with full subgroups and checks with the subgroup rules and workgroup memory against the device; the sum and scan | `workgroups_test`, its passes recorded by hand as `compute_test`'s are: a sum in two dispatches, three dispatches with barriers scanning 65,536 numbers, counts by atomics, a broadcast and a ballot, workgroup memory and a subgroup size refused; a get before a barrier and a put to an array being read as `volute_error_test`s; `phases_test`'s host-build errors; `written_test` names the kernels that ask for a size; subgroups of 32 by hand | built; `workgroups_test` prints the same on lavapipe, in subgroups of 8, and on the 5090, in 32 | S2c | XL: 1,070 lines added and 126 removed, of which the tests 530 and 18; its code alone 540 and 108, L |
| G3c | `graph-customs` | `customs`, `Shaped`, `Op.Output`; `Step.Custom.filled` a span of views, each whole of its buffer; `Step.Kernel.buffer` named `filled` | `customs_test`: a pass halving a value into two in one step, a kernel reading both after it, the host's error, every module through `spirv_check` | built; graph_vulkan's other tests print the same on lavapipe | G3a | S: 163 lines added and 31 removed, of which the test 105 |
| V4 | `graph-vulkan-sort` | `graph_vulkan.sort` (§3.11); `dispatched`, `written_through` and `subgroups_of` exported (§3.10) | `sort_test` | built; `sort_test` prints the same on lavapipe, in subgroups of 8, and on the 5090, in 32 | S4, G3c | L: 548 lines added and 37 removed, of which the test 174; the sort 333, and graph_vulkan 41 and 37, of which 37 and 37 move three definitions into its public API |
| P5 | `renderer-front-to-back` | cluster keys, their sort, `order` into `hits` | `hits_test`'s order clause; `frame_test` of two clusters | built; the sort of Sponza's 3,552 clusters takes about 0.08 ms on the 5090 at `-c opt`; the GPU tests print the same on lavapipe and the 5090 | P4, V4 | S: 145 lines added and 34 removed, of which the tests 107 and 16 |
| B2 | `bvh-grown` | `bvh.grown`'s `tree` (§5.3) and `operators`; the writer's `NonPrivatePointer` on a buffer a stage writes | `grown_test`, `trees_test`; `built_test`'s two new scenes | built; the GPU tests print the same on lavapipe and the 5090; Sponza's tree grows in about 0.4 ms on the 5090 at `-c opt` | B1, V4, S4, G3b | L: 508 lines added and 94 removed, of which the tests 216 and 88; its code alone 292 and 6, M |
| S5 | `shader-queries` | where the device offers ray queries: query operations on the chain; four single-geometry instances with their table; `vkGetAccelerationStructureDeviceAddressKHR` bound; `with_queries` in compute and fragment | `queries_test` | — | B1, K1 | L |
| S6 | `shader-pipelines` | where the device offers ray-tracing pipelines: ray-tracing stages, `Kinds`, the table, depth 1, the capture rule; the `picture` app and its five shaders move to shader's tests, with doc/vulkan.md's sections on them, its `glslc` paragraph and AGENTS.md's line on the apps | the copied, drawn and traced pictures unchanged; two kinds; the alpha any-hit; a hit shader using a ray-generation value is an error | **no GLSL and no SPIR-V file is left** | S5, S3 | L |
| V5 | `graph-vulkan-pooling` | §3.7's pooling, each value keeping its slot and count; `lenders` | `pooling_test`; others unchanged | built; the GPU tests print the same on lavapipe and the 5090; Sponza's frame at 720p holds its buffers in 404 MB where it took 1,068, its process 605 MiB of the 5090's memory where 1,239, its pictures and time unchanged | V3 | M: 269 lines added and 25 removed, of which the test 141; its code alone 109 and 18, S |
| H1 | `half-floats` | `f16` and `bf16` from `537c6daf9` (and its WIP commit), ported onto `core_*`: conversions, arithmetic, `Display`, `reflect` names, `_Float16` and `__bf16` at externs, LLVM on all four targets | its own tests on four runners | — | `graph` | L |
| H2 | `graph-halves` | `F16`, `BF16` kinds (§3.1): `Data`, `Element`, 2-byte buffers, 16-bit loads, rounding, f32 folds; `memory_scalars` through V3's staging and readback; `Number` instances and 16-bit floats in the writer; `matmul` polymorphic, widening 16-bit operands | graph's suite in f16 against f32; `products_test` | `matmul` takes `Flow(f16)` and `Flow(bf16)` | H1, G3a, S2b, V3 | L |
| H3 | `cooperative-matrices` | shader's tiles; the kernel (§3.12) and menu; `tile_for`; graph_vulkan takes it for widened 16-bit products; CI's kisak step | `cooperative_test` in CI's step and here (8×8×8 f16); bf16 16×16×16 on the 5090 by hand; unoffered shapes take the general kernel; a misfit tile as a `volute_error_test` | f16 and bf16 products on tiles where offered; `cooperative_test` ran in CI's step at least once | H2, S4 | L |

**The critical path** to the first picture is L1 → S1a → S1b → S1c → S2a → S2b → S2c → V1 → G1a → G1b → G2 → G3a → P2a → P2b. C1 and K1 go beside L1, green before S2b and S2c; S3, V2, P1 and R6 beside the path, green before P2a and P2b. The first path-traced picture is P3b.

**Waves:** now, from `graph`'s head: D1, L1, C1, K1 and H1 (R1 to R6 and P1 are built). After L1: S1a to S2a in turn; S2b after C1; S2c after K1. After S2c: V1 and S4. After V1: G1a, then G1b, G2, G3a; and S3, then V2. After G3a: P3a, G3b, G3c, G4, B1 (with V2, R5) and P2a (with V2, P1), then P2b. Then V3 after G4; P3b after P2b, P3a, B1, V3; F1 after G3b; P4 after P3b and F1. After S4 and G3c: V4, then P5 and B2. S5 after B1, then S6; V5 after V3; H2 and H3 at the top. Some work starts ahead of its base against these interfaces: the BRDF and SVGF against G2's and G3's names, the passes' shader code against S1's.

**If the night runs short**, each boundary is worth reviewing: R1 to R6 and P1; L1 to S2c, compute shaders in Volute; V1 to G3a, graph on `shader`; P2b the first picture, P3b the first path-traced one.

## 10. Risks and open questions

Each states the decision taken if no one answers.

1. **The user listed BVH build among the shaders.** The LBVH is graph values where it is a function of places, and passes for the sort, topology and refit (§5.3); still scenes build on the CPU. If lavapipe's device-scope atomics misbehave, the refit falls back to relaxation passes of graph values. As built (B2), they do not: lavapipe and the 5090 grow trees that hold what is under them, Sponza's among them.
2. **The radix sort** is new code on lavapipe's subgroups of 8. Its workgroup of 256 is exactly 8 × 32, which a test checks; if its splits cost too much, a subgroup match replaces them. As built (V4), `sort_test` runs on lavapipe in subgroups of 8, and the splits keep 65,536 pairs to about 0.2 ms on the 5090.
3. **Front to back costs a step of 16 passes a frame** (V4; the plan had 20). Kept, as asked, and timed locally. As built (P5), it sorts Sponza's 3,552 clusters in about 0.08 ms on the 5090, and Sponza's frame at 720p takes 10.92 ms where it took 10.85: the opaque fragment stage only writes a hit, so early depth rejection saves little. If it costs more than it saves once shading is heavier, sort coarser clusters.
4. **Traversal culls single-sided back faces**, as enlighten's queries did, so light can pass a wall's back. Follow glTF; if a scene leaks, leave `single_sided` off in the tree only.
5. **A field of a pack is a view, not its part**: taking the part would work the stage out again in every later step. Fields of maps and gathers are pushed down; for slopes a pack's field passes to its parts.
6. **Each bounce copies its rays** for traversal: accepted; views with a record pitch if it matters. P3b: once, which the walk and `surfaces` both read; graph copied a value for each operator that read it until then.
7. **§3.2's rule works values out again** in each step using them: one rule; a buffer for "used by two folds" waits for a measurement.
8. **SPIRV-Tools may not build** under the hermetic clang (`-Werror`, `-Wconversion`, `-Wshadow`, `-Wundef`). It builds (C1) without a warning, with `-Werror` too, which the BCR's patch drops. Its generators start under `python3`, which `.bazelrc` finds on NixOS. Only the Linux runner builds it.
9. **The kisak PPA's Mesa is unverified.** Only H3 adds it, after the other GPU tests, for `cooperative_test` alone; a skip is a warning, and H3 waits until the test has run once in CI.
10. **`graph` still moves names.** L1, C1, K1 and P1 start from its final head; pull requests take the names they find.
11. **Pipelines compile slowly on lavapipe** (about 40 for the frame). Calibrate first; the cache makes each once; CI keeps clusters at 64 or below.
12. **Lowering recurses as deep as a chain** (a crash at 12,000 with an 8 MB stack); the deepest here is a few hundred. Noted in `doc/graph.md`.
13. **Host and GPU differ near ties and in division**: `NoContraction`, the host walk's operations, the highest triangle of ties, agreement counts.
14. **`OpFConvert` to f16 rounds as the device chooses**: f16 within one unit; bf16 by integer code, exact.
15. **`BLEND` as `MASK` at 0.5**: kept; stochastic opacity fits the cutout later.
16. **Bounces read level 0**, as enlighten: kept; carry the travelled distance if noisy.
17. **Tangents are Lengyel's**, as R3 built; vendor `mikktspace.c` if an asset needs it.
18. **No BC7**: it would bring the first C++ source (`bc7e_scalar`, `extern "C"`, `-std=c++17`, a guard since `volute_runtime.h` has no `extern "C"`).
19. **Demodulation and no history clamp** depart from enlighten, as the paper and snail; each is undone where written. P4 demodulates by what a surface reflects, not its albedo (§4.5), and mixes by `1 / length′` into a history of the mix (§4.6), for a still scene; a scene that moves may want α's floor of 0.2 back, and level 1 in the history.
20. **A cut resets the frame number** and so the random sequence: accepted; a `fresh` param if not.
21. **No sky texture or sun**: accepted; one more texture and a few lines of `surfaces`.
22. **Frames run one after another on the GPU** (§3.8): history, params, table and body made once.
23. **60 push words** after the table: an error past them.
24. **Validation layers in CI.** Ubuntu's 1.3.275 layer predates the 1.4 headers and may not know what the code chains where a device lists it, such as `VK_KHR_unified_image_layouts`, which `picture.volute` enables where offered, and R1's bfloat16 features. Run it from C1; a message about what is not wrong is muted by its VUID in `VK_LAYER_MESSAGE_ID_FILTER` in CI's step, with a comment saying why, so the rest of validation stays on. New GPU code also runs under a current layer by hand. C1 ran every GPU test on noble's Mesa 25.2.8, loader and 1.3.275 layer, unpacked here, with synchronization checked: no message, so nothing is muted. Mesa 26.2.5 offers `VK_KHR_unified_image_layouts`, and the 1.3.275 layer refuses its features in `vkCreateDevice`'s chain as an unknown structure (`VUID-VkDeviceCreateInfo-pNext-pNext`); that is the VUID to mute if CI's Mesa gains the extension.
25. **CI's cache is over 10 GB**, so SPIRV-Tools is sometimes rebuilt, taking minutes: accepted (§7).
26. **`halves`** gave conversions, arithmetic, `Display`, `reflect` names, `_Float16` and `__bf16` at externs and LLVM lowering on four targets, on `graph` before `core_*`, with an unreviewed WIP commit. H1 (`half-floats`, as `halves` is taken) ports both and tests all of these on x86-64, under qemu for aarch64 Linux and under Wine for x86-64 Windows; macOS passes `half` and `bfloat` in its float registers as aarch64 Linux does, and computes `f16` natively. Optimizing for AArch64, LLVM rounds to a `bf16` by adding to its bits, and looks for a NaN first only in an `f32` that may signal, so a NaN whose payload is nearly full, from an `f64`, an `f16` or an operation, becomes a zero; each conversion to a `bf16` chooses its NaN itself. H1 to H3 go last.
27. **Building the graph hashes constants** (10 to 200 ms for Sponza at `-O2`): once per scene and size; the app runs at `-c opt`.
28. **The set is fixed at 4096**: one layout for every scene; more is an error; `pipelines` checks the device's limits.
29. **Staged code is written with combinators**, longer than GLSL, until the syntax design, which comes once staging works, in the user's words; its questions and work are `doc/shader.md`'s gap 7. A payload's type comes from an argument: L1 reports a row split two ways only where the action writes its implicits (`doc/shader.md`'s gap 5).
30. **Small pieces.** `shader`'s first rows are planned as S1a to S1c and S2a to S2c, graph's largest as G1a, G1b and G3a to G3c, and the renderer's as P2a, P2b, P3a, P3b: 45 rows. A row still passing 1000 lines splits along its scope.
31. **The raster draws hits, not a G-buffer.** The user asked for a G-buffer rasterizer, and enlighten wrote one. The raster writes a visibility buffer, one `R32G32B32A32_UINT` target holding a `bvh.Hit`, which `surfaces` turns into what a G-buffer would hold. Decision: the visibility buffer: one shading path for first hits and bounces, one record from raster and traversal that `agreement_test` compares, 16 bytes a pixel. The renderer then specializes by material (the card pipeline's demote, the cutout staged into the walk) and device (subgroup size, tile shapes); targets by format are exercised only by S3's test, and vertex attributes not at all. A G-buffer, if wanted, is S3's test's shader moved into `renderer.hits`.
32. **Facing in acceleration structures.** Vulkan's Ray Traversal chapter makes a ray meet a triangle's front where its ray-space area is negative, which is where the ray travels against `(b − a) × (c − a)`: "clockwise in a left-handed system" is counter-clockwise in glTF's right-handed one. So the default is glTF's and R5's, no instance flips it, and `queries_test` checks a single-sided triangle from both sides.
33. **R3 and R5 are past 1000 lines** by their tests. Kept whole: the user chose to keep R3 one pull request, and R5 stays whole with it.
34. **Ray tracing is not required.** In the user's words: "no need to use hardware RT pipelines, we should have a compute shader fallback path." The frame traces with the compute walk (B1), which every device runs; `open` turns on the ray-tracing features and extensions only where the device lists them; queries (S5) and pipelines (S6) are used only there, and their tests are tagged `rays`, which CI runs only where `vulkaninfo` lists the extensions.
35. **Sponza's scene takes 8.7 s to build** (§6.3), about 5 s of it in `images.picked`, which divides twice for each sample it copies. Accepted: P1 takes `images` as R4 built it; a `picked` that copies a texel at a time, tried outside the tree, picks Sponza's textures in 0.6 s where it takes 5.1 s, which would halve the time.
36. **The host takes seconds to build svgf's kernels**: about 9 s in an unoptimized test and 3.7 s at `-c opt`, the same on lavapipe and the 5090, so a test that filters takes 10 s where it took 1.4 (P4). Accepted while two tests filter; find where `graph_vulkan.kernels` spends it before more do.
37. **svgf darkens what it filters at a few frames**: its luminance weight keeps bright samples out, 8% of the light in `cornell_test`'s eight frames at 2 bounces, whose small light makes fireflies, and 1% of Sponza's at 64 frames. Accepted; the history of the mix keeps it from compounding (§4.6).

## 11. Sources

- **The user's renderers**: `tsnl/enlighten` main-v1 (`brdf.glsl`, SVGF, per-material cull mode, ray queries' culling and any-hit alpha); snail's tracer at `07e8313` (`bvh`, `rays`, `svgf` shaders, `tracer.md`, #945), its first LBVH at `0e4e701f0`; resin #252 and its `CustomNode`.
- **Papers**: Schied et al. 2017; Karras 2012; Apetrei 2014; Wald 2007; Woop, Benthin and Wald 2013; Ize 2013; Dupuy and Benyoub 2023; Duff et al. 2017; Jarzynski and Olano 2020; Akenine-Möller et al. 2019; Castaño 2010; Khronos PBR Neutral.
- **The Vulkan specification**: its precision table, float controls, and the Ray Traversal chapter's facing.
- **`doc/shader.md`** and its sketches under `/tmp/claude-1000/shader_sketches/`, not in the repository.
- **Tonight's research**, scratch that may be gone: `/tmp/claude-1000/research/renderer/` and `/tmp/claude-1000/research/coopmat/`. SPIR-V numbers checked against SPIRV-Headers 1.4.357; float controls and subgroup properties read from `vulkaninfo` on lavapipe 26.2.5 and the 5090 (driver 595.104.02).
