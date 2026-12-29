// SPIKE: WebGPU behind two externs. Each is `Suspending`, so the program that calls it simply waits.
export function gpuHost(gpu, tools) {
  let device, heapOfTexels, pages; const { put, text, words, enc, span } = tools;
  const suspending = (f) => new WebAssembly.Suspending(f);
  return {
    gpu_open: suspending(async (out) => { const adapter = await gpu.requestAdapter(); if (!adapter) throw new Error("no WebGPU adapter"); device = await adapter.requestDevice({ requiredFeatures: ["texture-compression-bc"].filter((f) => adapter.features.has(f)) }); device.onuncapturederror = (e) => console.error("GPU: " + e.error.message);
      const i = adapter.info ?? {}; put(out, enc.encode([i.vendor, i.architecture, i.device, i.description].filter(Boolean).join(" ") || "a device")); }),
    // The texture heap: an array of pages for each class of format, and the table that finds a picture's levels in them.
    gpu_table: (table, side, layersBc1, layersRgba8) => { const bc = device.features.has("texture-compression-bc"); const T = GPUTextureUsage.TEXTURE_BINDING | GPUTextureUsage.COPY_DST;
      pages = [device.createTexture({ size: [side, side, bc ? layersBc1 : 1], format: bc ? "bc1-rgba-unorm-srgb" : "rgba8unorm", usage: T }), device.createTexture({ size: [side, side, layersRgba8], format: "rgba8unorm", usage: T })];
      const held = words(table).slice(); const buffer = device.createBuffer({ size: held.byteLength, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_DST }); device.queue.writeBuffer(buffer, 0, held);
      heapOfTexels = [{ binding: 0, resource: { buffer } }, { binding: 1, resource: device.createSampler({ magFilter: "linear", minFilter: "linear" }) }, ...pages.map((t, i) => ({ binding: 2 + i, resource: t.createView({ dimension: "2d-array" }) }))]; },
    gpu_tile: (kind, x, y, page, width, height, bytesPerRow, texels) => device.queue.writeTexture({ texture: pages[kind], origin: [x, y, page] }, span(texels).slice(), { bytesPerRow }, [width, height, 1]),
    gpu_run: suspending(async (out, code, pushed, heap, groups) => {
      const source = text(code), given = words(pushed).slice(), held = words(heap).slice();
      device.pushErrorScope("validation");
      const module = device.createShaderModule({ code: source });
      const pipeline = await device.createComputePipelineAsync({ layout: "auto", compute: { module, entryPoint: "main" } }).catch(async (e) => { const info = await module.getCompilationInfo(); throw new Error(e.message + "\n" + info.messages.slice(0, 4).map((m) => `${m.lineNum}: ${m.message}`).join("\n")); });
      const storage = device.createBuffer({ size: held.byteLength, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_SRC | GPUBufferUsage.COPY_DST });
      const uniform = device.createBuffer({ size: 256, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      const back = device.createBuffer({ size: held.byteLength, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST });
      device.queue.writeBuffer(storage, 0, held); device.queue.writeBuffer(uniform, 0, given);
      const commands = device.createCommandEncoder(), pass = commands.beginComputePass();
      pass.setPipeline(pipeline); pass.setBindGroup(0, device.createBindGroup({ layout: pipeline.getBindGroupLayout(0), entries: [{ binding: 0, resource: { buffer: storage } }, { binding: 1, resource: { buffer: uniform } }] }));
      if (source.includes("@group(1)")) pass.setBindGroup(1, device.createBindGroup({ layout: pipeline.getBindGroupLayout(1), entries: heapOfTexels }));
      pass.dispatchWorkgroups(groups); pass.end(); commands.copyBufferToBuffer(storage, 0, back, 0, held.byteLength); device.queue.submit([commands.finish()]);
      await back.mapAsync(GPUMapMode.READ); const result = new Uint8Array(back.getMappedRange().slice(0));
      const wrong = await device.popErrorScope(); if (wrong) throw new Error(wrong.message);
      put(out, result, 4); }),
  };
}
