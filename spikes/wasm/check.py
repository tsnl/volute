"""check.py ROOT OUTDIR ENGINE...: runs each module and compares it with its golden output, as bazel/run_program.py does."""
import concurrent.futures as cf, subprocess, sys, os, json, tempfile
from pathlib import Path
root, out, engine = Path(sys.argv[1]), Path(sys.argv[2]).resolve(), sys.argv[3:]
def one(w):
    name = w.stem.replace("__", "/")
    base = root / ("examples" if name.startswith("examples/") else "tests/programs") / (name.removeprefix("examples/"))
    expected = base.with_suffix(".out")
    args = ["one", "two words", "ünïcødé"] if name == "std_process/01" else []
    with tempfile.TemporaryDirectory() as d:
        try: r = subprocess.run([*engine, str(w), *args], capture_output=True, cwd=d, timeout=120)
        except subprocess.TimeoutExpired: return name, "timeout", ""
    err = r.stderr.decode(errors="replace")
    if not expected.exists():
        return name, "ok" if r.returncode not in (0, 2) else f"should fail, exit {r.returncode}", err
    if r.returncode or err: return name, f"exit {r.returncode}", err
    return name, "ok" if r.stdout == expected.read_bytes() else "output differs", r.stdout.decode(errors="replace")[:400]
with cf.ThreadPoolExecutor(20) as ex: res = list(ex.map(one, sorted(out.glob("*.wasm"))))
bad = [r for r in res if r[1] != "ok"]
print(f"{len(res) - len(bad)} of {len(res)} pass")
for n, why, more in bad: print("  ", n, "|", why, "|", more.strip().replace("\n", " / ")[:330])
