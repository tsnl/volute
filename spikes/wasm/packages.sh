# Run after setup.sh: the packages' programs that need no GPU and no C, each against its golden, on Node.
P=$VOLUTE_ROOT/packages
jobs="graph__demo=$P/graph/app/demo.volute:graph,shader"
for t in carried elements kernels numbers slopes; do jobs="$jobs graph__$t=$P/graph/$t.volute:graph,shader"; done
for t in built traversed refused; do jobs="$jobs bvh__$t=$P/bvh/$t.volute:bvh,graph,shader"; done
for t in functions nodes values effects schedule; do jobs="$jobs shader__$t=$P/shader/$t.volute:shader"; done
for t in read refused; do jobs="$jobs json__$t=$P/json/$t.volute:json"; done
for t in stages lambert brdf; do jobs="$jobs renderer__$t=$P/renderer/$t.volute:renderer,graph,shader,vulkan,graph_vulkan,bvh"; done
jobs="$jobs vulkan__module=$P/vulkan/generate.volute:xml@module vulkan__bridge=$P/vulkan/generate.volute:xml@bridge"
printf '%s\n' $(echo "$jobs") | xargs $PY compile.py out/pkg --no-loops
XML=$(find -L "$(dirname "$(readlink -f "$VOLUTE_ROOT/bazel-out")")/../../external" -maxdepth 4 -path '*vulkan_headers/registry/vk.xml' 2>/dev/null | head -1)
for f in out/pkg/*.wasm; do
  n=$(basename "$f" .wasm); package=${n%%__*}; program=${n##*__}; golden=$P/$package/$program.out
  $NODE run.mjs "$f" > out/pkg/out.txt 2> out/pkg/err.txt < "${XML:-/dev/null}"; code=$?
  if [ -f "$golden" ]; then
    cmp -s "$golden" out/pkg/out.txt && [ $code = 0 ] && [ ! -s out/pkg/err.txt ] && echo "$n: golden" || echo "$n: DIFFERS, exit $code"
  else
    echo "$n: no golden, exit $code, $(wc -c < out/pkg/out.txt) bytes"
  fi
done
