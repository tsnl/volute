#!/usr/bin/env node
import { readFile } from "node:fs/promises";
import { hosts } from "./runtime/node.mjs";
import { run } from "./runtime/program.mjs";

const { result = 0, live } = await run(await readFile(new URL("program.wasm", import.meta.url)), hosts);
const isStatus = 0 <= result && result <= 255;
if (live !== 0n) {
  // The compiler's mistake, and so what `main` gave is not to be relied on.
  console.error(`leak: blocks still held at the end: ${live}`);
  process.exitCode = 2;
} else {
  if (!isStatus) console.error(`main returned ${result}, which is not an exit status`);
  process.exitCode = isStatus ? result : 1;
}
