"""The runnable programs of tests/programs and examples, as NAME=FILE:DEPS, by what they need."""
import re, sys
from pathlib import Path
root = Path(sys.argv[1]); want = sys.argv[2]
build = (root / "tests/programs/BUILD.bazel").read_text()
errors = set(re.findall(r'"([\w/]+)": "[\w-]+",', build[build.index("ERRORS = {"):build.index("# A program prints exactly")]))
deps = {m[0]: re.findall(r'"([^"]+)"', m[1]) for m in re.findall(r'"([\w/]+)": \[([^\]]*)\]', build[build.index("DEPS = {"):build.index("DATA = {")])}
for f in sorted([*(root / "tests/programs").glob("*/*.volute"), *(root / "examples").glob("*.volute")]):
    name = f"{f.parent.name}/{f.stem}"
    if name in errors: continue
    d = deps.get(name, []); src = f.read_text()
    fibers = bool(re.search(r"\b(await|Task|Cont)\b", re.sub(r"#.*", "", src))); c = [x for x in d if x.startswith(":")]
    group = "fibers" if fibers else "c" if c else "plain"
    if want in (group, "all"): print(f"{name}={f}:{','.join(x.rsplit('/', 1)[-1] for x in d if x.startswith('//'))}")
