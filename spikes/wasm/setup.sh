# Source this from spikes/wasm: a patched copy of the compiler, a copy of `shader` with the WGSL writer, and the tools.
# Needs nix, and `bazelisk build //src/volute:volutec` first.
export VOLUTE_ROOT=$(git rev-parse --show-toplevel)
export VOLUTE_RUNFILES=$(readlink -f "$VOLUTE_ROOT/bazel-bin/src/volute/volutec.runfiles")
export PY="$VOLUTE_RUNFILES/rules_python++python+python_3_14_x86_64-unknown-linux-gnu/bin/python3"
if [ ! -d src ]; then
  mkdir -p src pkgs && cp -r "$VOLUTE_ROOT/src/volute" src/ && cp -r "$VOLUTE_ROOT/packages/shader" pkgs/
  (cd src && patch -p1 < ../leaves.patch)
fi
cp wgsl.volute sample.wgsl pkgs/shader/src/shader/
export NODE=$(nix build --no-link --print-out-paths nixpkgs#nodejs_26)/bin/node
export BUN=$(nix build --no-link --print-out-paths nixpkgs#bun)/bin/bun
# Node's WebGPU is Dawn, from npm's `webgpu`. On NixOS it finds Vulkan by LD_LIBRARY_PATH.
if [ ! -f npm/package/package.json ]; then
  mkdir -p npm && curl -sSL -o npm/webgpu.tgz https://registry.npmjs.org/webgpu/-/webgpu-0.6.2.tgz
  [ "$(sha256sum npm/webgpu.tgz | cut -d' ' -f1)" = 77a6be6513b9f7c2e94425620ce603efb38cdc5d0393e1b31a1b0c8479330ffd ] && tar xzf npm/webgpu.tgz -C npm
fi
export WEBGPU_PACKAGE=$PWD/npm/package
export LD_LIBRARY_PATH=$(nix build --no-link --print-out-paths nixpkgs#vulkan-loader)/lib
