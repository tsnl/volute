"""SPIKE driver: compile.py OUTDIR [--no-loops] NAME=FILE[:dep,dep] ...  (front end is main's own)."""
import concurrent.futures as cf, json, os, sys, time, traceback
from pathlib import Path
ROOT = Path(os.environ["VOLUTE_ROOT"]); HERE = Path(__file__).parent
R = Path(os.environ["VOLUTE_RUNFILES"])
sys.path[:0] = [str(HERE / "src"), str(HERE), str(R / "_main/tree-sitter-volute/bindings/python"), *map(str, R.glob("rules_python++pip+*/site-packages"))]
from volute import anf_gen, ast_gen, cli, core_gen, cst_gen, modules, mono_gen, vocab
import wasm_emit
PACKAGES = {"svgf": ["graph", "shader"], "xml": [], "json": [], "images": [], "bcn": ["images"], "shader": [], "graph": ["shader"], "bvh": ["graph", "graph_vulkan", "shader"], "gltf": ["json", "images"], "vulkan": [], "spirv_check": [], "graph_vulkan": ["graph", "shader", "vulkan"], "renderer": ["bcn", "bvh", "gltf", "graph", "graph_vulkan", "images", "shader", "vulkan"]}
def lower(file, deps, entry="main"):
    packages = {n: cst_gen.Package((HERE / "pkgs" / n / "src") if (HERE / "pkgs" / n).exists() and os.environ.get("SPIKE_PKGS") else ROOT / "packages" / n / "src", tuple(d)) for n, d in PACKAGES.items()}
    c = cst_gen.Parser().parse_program(Path(file), tuple(deps), packages, vocab.build_config("x86_64-unknown-linux-gnu"))
    parsed = ast_gen.lower(c)
    return anf_gen.lower(mono_gen.specialize(core_gen.elaborate(parsed, modules.resolve(parsed), entry)))
def one(job):
    name, file, deps, out, loops, entry = job
    def go():
        t0 = time.time(); program = lower(file, deps, entry); t1 = time.time()
        if os.environ.get('WRITE_LL'):
            from volute import llvm_gen
            u = llvm_gen.emit(program); (Path(out) / (name + '.ll')).write_text(u.ir); (Path(out) / (name + '_ffi.c')).write_text(u.ffi)
            t1 = time.time()
        data, m = wasm_emit.emit(program, self_loops=loops, atomic=not os.environ.get('PLAIN_COUNTS')); t2 = time.time()
        path = Path(out) / (name.replace("/", "__") + ".wasm"); path.write_bytes(data)
        res.update(ok=True, bytes=len(data), front=round(t1 - t0, 3), back=round(t2 - t1, 3), stats=m.stats, imports=[*m.imports])
    res = {"name": name, "ok": False}
    try:
        cli.run_with_large_stack(go)
    except NotImplementedError as e: res["why"] = f"unsupported: {e}"
    except Exception as e: res["why"] = f"{type(e).__name__}: {str(e)[:300]}"; res["trace"] = traceback.format_exc()[-1500:]
    return res
if __name__ == "__main__":
    out = sys.argv[1]; args = sys.argv[2:]; loops = "--no-loops" not in args; os.makedirs(out, exist_ok=True)
    jobs = []
    for a in args:
        if a.startswith("--"): continue
        name, rest = a.split("=", 1); rest, _, entry = rest.partition("@"); file, _, deps = rest.partition(":")
        jobs.append((name, file, [d for d in deps.split(",") if d], out, loops, entry or "main"))
    with cf.ProcessPoolExecutor(20) as ex: results = list(ex.map(one, jobs))
    json.dump(results, open(Path(out) / "compile.json", "w"), indent=1)
    ok = [r for r in results if r["ok"]]
    print(f"compiled {len(ok)} of {len(results)}")
    from collections import Counter
    print(Counter(r["why"][:110] for r in results if not r["ok"]).most_common(20))
