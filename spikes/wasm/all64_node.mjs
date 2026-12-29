import fs from "node:fs"; import { all64 } from "./all64.mjs"; console.log(await all64(fs.readFileSync(new URL("all64.wasm", import.meta.url))));
