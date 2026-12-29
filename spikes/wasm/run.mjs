import fs from "node:fs"; import { host } from "./host.mjs";
const [file, ...args] = process.argv.slice(2);
const chunks = []; const h = host((b) => chunks.push(b.slice()), args);
const flush = () => { if (chunks.length) fs.writeSync(1, Buffer.concat(chunks)); };
const { instance } = await WebAssembly.instantiate(fs.readFileSync(file), { env: new Proxy(h.env, { get: (t, k) => t[k] ?? (() => { throw new Error("no host function " + String(k)); }) }) });
h.bind(instance.exports);
const t0 = performance.now();
try { instance.exports.run(); } catch (e) { flush(); console.error(String(e.stack).split("\n").slice(0, 6).join("\n")); process.exit(134); }
const t1 = performance.now(); flush();
if (process.env.TIME) console.error(`run ${(t1 - t0).toFixed(1)} ms, memory ${(instance.exports.memory.buffer.byteLength / 1048576).toFixed(0)} MiB`);
if (h.leaks()) { console.error(`leak: ${h.leaks()} blocks`); process.exit(2); }
