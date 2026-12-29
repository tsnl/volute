// A program on Node, its GPU Dawn's, from npm's `webgpu` package at WEBGPU_PACKAGE.
import fs from "node:fs"; import { createRequire } from "node:module"; import { host } from "./host.mjs"; import { gpuHost } from "./gpu.mjs";
const dawn = createRequire(import.meta.url)(`${process.env.WEBGPU_PACKAGE}/dist/${process.platform}-${process.arch}/dawn.node`);
Object.assign(globalThis, dawn.globals); const gpu = dawn.create([]);
const h = host((b) => fs.writeSync(1, b)); const env = { ...h.env, ...gpuHost(gpu, h.tools) };
const { instance } = await WebAssembly.instantiate(fs.readFileSync(process.argv[2]), { env: new Proxy(env, { get: (t, k) => t[k] ?? (() => { throw new Error("no host function " + String(k)); }) }) });
h.bind(instance.exports); const t0 = performance.now(); await WebAssembly.promising(instance.exports.run)(); console.error(`${(performance.now() - t0).toFixed(0)} ms, leaks ${h.leaks()}`); process.exit(0);
