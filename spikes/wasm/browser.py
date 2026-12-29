"""browser.py ROOT OUTDIR BROWSER...: every module run in a page of a real browser, each checked against its golden output."""
import http.server, json, subprocess, sys, tempfile, threading, time, os
from pathlib import Path
root, out, browser = Path(sys.argv[1]), Path(sys.argv[2]).resolve(), sys.argv[3:]
names = [w.stem for w in sorted(out.glob("*.wasm"))]; done = threading.Event(); got = {}
PAGE = """<!doctype html><script type=module>
import { host } from "/host.mjs"; const names = %s; const all = {}, times = {};
for (const n of names) { const parts = []; let why = "";
  try { const h = host((b) => parts.push(b.slice()), n.startsWith("std_process") ? ["one", "two words", "ünïcødé"] : []);
    const { instance } = await WebAssembly.instantiate(await (await fetch("/w/" + n)).arrayBuffer(), { env: new Proxy(h.env, { get: (t, k) => t[k] ?? (() => { throw new Error("no host function " + String(k)); }) }) });
    h.bind(instance.exports); const t0 = performance.now(); instance.exports.run(); times[n] = Math.round(performance.now() - t0); if (h.leaks()) why = "leak"; } catch (e) { why = String(e).slice(0, 200); }
  all[n] = { out: await new Blob(parts).text(), why }; }
await fetch("/done", { method: "POST", body: JSON.stringify({ ua: navigator.userAgent, all, times }) });
</script>""" % json.dumps(names)
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        p = self.path
        body, kind = (PAGE.encode(), "text/html") if p == "/" else ((Path(__file__).parent / "host.mjs").read_bytes().replace(b'import fs from "node:fs";', b"const fs = {};"), "text/javascript") if p == "/host.mjs" else ((out / (p[3:] + ".wasm")).read_bytes(), "application/wasm") if p.startswith("/w/") else (b"", "text/plain")
        self.send_response(200); self.send_header("Content-Type", kind + "; charset=utf-8" if "wasm" not in kind else kind); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        got.update(json.loads(self.rfile.read(int(self.headers["Content-Length"])))); self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers(); done.set()
s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory() as d:
    url = f"http://127.0.0.1:{s.server_port}/"
    p = subprocess.Popen([a.replace("PROFILE", d) for a in browser] + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = done.wait(240); p.terminate(); time.sleep(1)
if not ok: sys.exit("no answer from the browser")
print(got["ua"]); bad = []
if os.environ.get("TIMES"): print({k: v for k, v in got["times"].items()}); sys.exit()
for n, r in got["all"].items():
    name = n.replace("__", "/"); base = root / ("examples" if name.startswith("examples/") else "tests/programs") / name.removeprefix("examples/"); e = base.with_suffix(".out")
    if not (e.exists() and r["why"] == "" and r["out"] == e.read_text(encoding="utf-8") or not e.exists() and r["why"] not in ("", "leak")): bad.append((name, r["why"] or "output differs"))
print(f"{len(names) - len(bad)} of {len(names)} pass"); [print("  ", *b, sep=" | ") for b in bad]
