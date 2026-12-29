// Do the rasterizer's needs fit core WebGPU? A triangle list pulled from the heap by address, the triangle's
// number without `primitive-index`, an integer target, a depth test, and the picture put back into the heap.
import { createRequire } from "node:module";
const dawn = createRequire(import.meta.url)(`${process.env.WEBGPU_PACKAGE}/dist/${process.platform}-${process.arch}/dawn.node`); Object.assign(globalThis, dawn.globals);
globalThis.gpu = dawn.create([]); // kept, since Dawn crashes once it is collected
const adapter = await gpu.requestAdapter(); const device = await adapter.requestDevice(); // no optional feature
console.log(adapter.info?.description || adapter.info?.vendor || "adapter");
const W = 20, H = 12, U = GPUBufferUsage, T = GPUTextureUsage;
// The heap: corners at word 0 (x, y, z each), then the picture from word `out` on, tightly packed.
const corners = [-1, -1, 0.2, 1, -1, 0.2, -1, 1, 0.2, /* a nearer one over its corner */ -1, -1, 0.8, 0, -1, 0.8, -1, 0, 0.8];
const out = corners.length, heapWords = new Uint32Array(out + W * H * 2); heapWords.set(new Uint32Array(new Float32Array(corners).buffer));
const heap = device.createBuffer({ size: heapWords.byteLength, usage: U.STORAGE | U.COPY_SRC | U.COPY_DST }); device.queue.writeBuffer(heap, 0, heapWords);
const scoped = async (what, run) => { device.pushErrorScope("validation"); const r = await run(); const e = await device.popErrorScope(); console.log(`${what}: ${e ? "refused: " + e.message.split("\n").filter((l) => l.trim()).slice(-1)[0].trim().slice(0, 150) : "accepted"}`); return r; };
const code = `
@group(0) @binding(0) var<storage, read> heap: array<u32>;
struct V { @builtin(position) at: vec4<f32>, @location(0) @interpolate(flat, either) triangle: u32 }
@vertex fn vs(@builtin(vertex_index) i: u32) -> V { let b = i * 3u; return V(vec4<f32>(bitcast<f32>(heap[b]), bitcast<f32>(heap[b + 1u]), bitcast<f32>(heap[b + 2u]), 1.0), i / 3u); }
@fragment fn fs(v: V) -> @location(0) vec2<u32> { return vec2<u32>(v.triangle + 1u, bitcast<u32>(v.at.z)); }`;
const module = device.createShaderModule({ code });
const pipeline = await scoped("vertex pulling from the heap, flat triangle number, rg32uint target, greater-depth test", () => device.createRenderPipelineAsync({ layout: "auto", vertex: { module }, fragment: { module, targets: [{ format: "rg32uint" }] }, primitive: { topology: "triangle-list" }, depthStencil: { format: "depth32float", depthWriteEnabled: true, depthCompare: "greater" } }));
const color = device.createTexture({ size: [W, H], format: "rg32uint", usage: T.RENDER_ATTACHMENT | T.TEXTURE_BINDING }); const depth = device.createTexture({ size: [W, H], format: "depth32float", usage: T.RENDER_ATTACHMENT });
// Texture to heap by a compute pass, since a copy pads each row to 256 bytes.
const packing = await scoped("picture packed into the heap by a compute pass", () => device.createComputePipelineAsync({ layout: "auto", compute: { module: device.createShaderModule({ code: `
@group(0) @binding(0) var<storage, read_write> heap: array<u32>; @group(0) @binding(1) var picture: texture_2d<u32>;
@compute @workgroup_size(8, 8) fn main(@builtin(global_invocation_id) g: vec3<u32>) { let size = textureDimensions(picture); if (g.x >= size.x || g.y >= size.y) { return; } let t = textureLoad(picture, g.xy, 0); let w = ${out}u + 2u * (g.y * size.x + g.x); heap[w] = t.x; heap[w + 1u] = t.y; }` }) } }));
const back = device.createBuffer({ size: heapWords.byteLength, usage: U.MAP_READ | U.COPY_DST });
await scoped("draw, pack and copy back in one submission", async () => {
  const c = device.createCommandEncoder(); const r = c.beginRenderPass({ colorAttachments: [{ view: color.createView(), loadOp: "clear", storeOp: "store", clearValue: [0, 0, 0, 0] }], depthStencilAttachment: { view: depth.createView(), depthLoadOp: "clear", depthStoreOp: "store", depthClearValue: 0 } });
  r.setPipeline(pipeline); r.setBindGroup(0, device.createBindGroup({ layout: pipeline.getBindGroupLayout(0), entries: [{ binding: 0, resource: { buffer: heap } }] })); r.draw(6); r.end();
  const p = c.beginComputePass(); p.setPipeline(packing); p.setBindGroup(0, device.createBindGroup({ layout: packing.getBindGroupLayout(0), entries: [{ binding: 0, resource: { buffer: heap } }, { binding: 1, resource: color.createView() }] })); p.dispatchWorkgroups(Math.ceil(W / 8), Math.ceil(H / 8)); p.end();
  c.copyBufferToBuffer(heap, 0, back, 0, heapWords.byteLength); device.queue.submit([c.finish()]); });
await back.mapAsync(GPUMapMode.READ); const got = new Uint32Array(back.getMappedRange());
for (let y = 0; y < H; y++) console.log("   " + Array.from({ length: W }, (_, x) => ".12"[got[out + 2 * (y * W + x)]]).join(""));
// What does not fit: writing the heap from a fragment stage while the vertex stage reads it.
await scoped("the heap read by the vertex stage and written by the fragment stage of one pass", async () => {
  const both = device.createShaderModule({ code: `@group(0) @binding(0) var<storage, read> heap: array<u32>; @group(0) @binding(1) var<storage, read_write> same: array<u32>;
@vertex fn vs(@builtin(vertex_index) i: u32) -> @builtin(position) vec4<f32> { return vec4<f32>(bitcast<f32>(heap[i]), 0.0, 0.0, 1.0); } @fragment fn fs() -> @location(0) vec2<u32> { same[0] = 1u; return vec2<u32>(1u, 1u); }` });
  const p2 = device.createRenderPipeline({ layout: "auto", vertex: { module: both }, fragment: { module: both, targets: [{ format: "rg32uint" }] } });
  const c = device.createCommandEncoder(); const r = c.beginRenderPass({ colorAttachments: [{ view: color.createView(), loadOp: "clear", storeOp: "store" }] }); r.setPipeline(p2);
  r.setBindGroup(0, device.createBindGroup({ layout: p2.getBindGroupLayout(0), entries: [{ binding: 0, resource: { buffer: heap } }, { binding: 1, resource: { buffer: heap } }] })); r.draw(3); r.end(); device.queue.submit([c.finish()]); });
process.exit(0);
