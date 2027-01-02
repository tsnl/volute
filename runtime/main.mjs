#!/usr/bin/env node
import { readFile } from "node:fs/promises";
import { hosts } from "./runtime/node.mjs";
import { run } from "./runtime/program.mjs";

const program = await readFile(new URL("program.wasm", import.meta.url));
// A `main` that gives a `unit` returns nothing.
const result = (await run(program, hosts)) ?? 0;
const isStatus = 0 <= result && result <= 255;
if (!isStatus) console.error(`main returned ${result}, which is not an exit status`);
process.exitCode = isStatus ? result : 1;
