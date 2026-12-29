#!/usr/bin/env node
import { readFile } from "node:fs/promises";
import { run } from "./runtime/program.mjs";

const result = await run(await readFile(new URL("program.wasm", import.meta.url)));
const isStatus = 0 <= result && result <= 255;
if (!isStatus) console.error(`main returned ${result}, which is not an exit status`);
process.exitCode = isStatus ? result : 1;
