"""gpupage.py MODULE BROWSER...: one module run in a page with WebGPU, what it prints, and how long it took."""
import http.server, json, subprocess, sys, tempfile, threading, time, os
from pathlib import Path
here = Path(__file__).parent; module, browser = Path(sys.argv[1]).resolve(), sys.argv[2:]; done = threading.Event(); got = {}
PAGE = b"""<!doctype html><script type=module>
import { host } from "/host.mjs"; import { gpuHost } from "/gpu.mjs"; const parts = []; let why = "", ms = 0;
console.error = (m) => { why += m + "\\n"; };
try { const h = host((b) => parts.push(b.slice())); if (!navigator.gpu) throw new Error("no navigator.gpu"); const env = { ...h.env, ...gpuHost(navigator.gpu, h.tools) };
  const { instance } = await WebAssembly.instantiate(await (await fetch("/m")).arrayBuffer(), { env: new Proxy(env, { get: (t, k) => t[k] ?? (() => { throw new Error("no host function " + String(k)); }) }) });
  h.bind(instance.exports); const t0 = performance.now(); await WebAssembly.promising(instance.exports.run)(); ms = performance.now() - t0; if (h.leaks()) why += "leak"; } catch (e) { why += String(e) + "\\n" + (e.stack ?? "").slice(0, 600); }
await fetch("/done", { method: "POST", body: JSON.stringify({ ua: navigator.userAgent, out: await new Blob(parts).text(), why, ms }) });
</script>"""
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body, kind = {"/": (PAGE, "text/html"), "/m": (module.read_bytes(), "application/wasm"), "/gpu.mjs": ((here / "gpu.mjs").read_bytes(), "text/javascript"), "/host.mjs": ((here / "host.mjs").read_bytes().replace(b'import fs from "node:fs";', b"const fs = {};"), "text/javascript")}.get(self.path, (b"", "text/plain"))
        self.send_response(200); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        got.update(json.loads(self.rfile.read(int(self.headers["Content-Length"])))); self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers(); done.set()
s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
    if "firefox" in browser[0]: (Path(d) / "user.js").write_text('user_pref("dom.webgpu.enabled", true); user_pref("gfx.webgpu.ignore-blocklist", true);')
    p = subprocess.Popen([a.replace("PROFILE", d) for a in browser] + [f"http://localhost:{s.server_port}/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = done.wait(120); p.terminate(); time.sleep(1)
if not ok: sys.exit("no answer from the browser")
print(got["ua"].split(") ")[-1], f"{got['ms']:.0f} ms"); print(got["out"], end=""); print(got["why"][:1800])
