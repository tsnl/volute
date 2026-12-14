# Vulkan

`vulkan` (`src/vulkan.volute`, the Bazel target `//src:vulkan`) is Vulkan as its
C API has it: the same objects, commands and structs, under the same names, in
Volute's values. `app/vulkan_compute.volute` uses it to square numbers on the
GPU.

- [Generating the bindings](#generating-the-bindings)
- [From C to Volute](#from-c-to-volute)
- [Lifetimes](#lifetimes)
- [Effects](#effects)
- [What is bound](#what-is-bound)
- [What is not yet](#what-is-not-yet)
- [Building and running](#building-and-running)

## Generating the bindings

The Vulkan-Headers archive pinned in `MODULE.bazel` supplies both the C
headers and `registry/vk.xml`. After a version bump or a change to the bound
subset, run these commands and commit the two generated files.

```sh
bazelisk run //src/vulkan:generate
bazelisk test //src/vulkan:generated_test
```

1. [The registry reader](../src/vulkan/registry.volute) uses
   [common.xml](xml.md) to read handles, structures, commands and enum
   groups. It skips aliases and Vulkan SC declarations and writes the rows
   of each declaration together in `bazel-bin/src/vulkan/registry.tsv`.
2. [The generator](../src/vulkan/generate.py) selects the compute commands,
   fields and groups. It takes types, lengths, enum values, bit positions
   and return codes from those rows. It writes the public module
   [vulkan.volute](../src/vulkan.volute) and the matching C layouts,
   declarations and wrappers in [bindings.h](../src/vulkan/bindings.h).
3. [The bridge](../src/vulkan/bridge.c) includes that header. It supplies
   defaults, converts nested values, and keeps objects alive across calls.
   The registry cannot tell when the last Volute reference to a submitted
   command buffer may be released.

For a command that only passes scalar values and handles through to Vulkan
and returns `void` or `VkResult`, add its name to `COMMANDS` and `DIRECT`.
For a command with ownership or marshalling work, add the adapter in
the bridge. Add the fields a new
structure exposes to `STRUCTS` in the order both languages will use.
The test regenerates both files and compares them byte for byte. Normal
application builds use the checked-in files and do not run the XML reader.

## From C to Volute

Whoever knows Vulkan knows this module: a name here is Vulkan's without its
`vk`, `Vk` or `VK_`, in Volute's case.

| Vulkan | Volute |
| --- | --- |
| A command, `vkCreateBuffer` | A function, `create_buffer`, that takes the command's parameters in order |
| A handle, `VkBuffer` | A handle type, `Buffer = extern struct;` |
| A struct, `VkBufferCreateInfo` | A struct, `BufferCreateInfo`, of the same fields less `sType` and `pNext` |
| A count and a pointer, `bindingCount` and `pBindings` | One `Span`, `bindings` |
| `const char *` | `Text` |
| An output parameter, and a pointer to fill | The function's result |
| A `…Flags` and its `…FlagBits` | `Flags(Bit)` and its values: `a \| b` has the bits of both, and `has(set, wanted)` asks for them |
| An enum, `VkDescriptorType` | A struct of its number, `DescriptorType`, and a value for each case, `descriptor_type_storage_buffer` |
| `vkDestroy…` and `vkFree…` | Nothing: see [Lifetimes](#lifetimes) |
| A command returning `VkResult` | `Result(T, Status)` with the output or the signed status code |

`VK_SUCCESS` gives `Ok`, with `()` for a command with no output. Every
other code, including `VK_INCOMPLETE` during enumeration, gives `Err`.
`Status.raw` preserves the exact `i32` even for an extension code without
a named constant. For instance, a caller can retry without a missing
extension by matching `error == vulkan.error_extension_not_present`.
The compute example uses its own `require` helper to trap on failure.
The bridge still treats invalid SPIR-V byte counts, invalid memory type
indices and failure of its own allocator as fatal.

A struct that Volute and Vulkan lay out alike is Vulkan's own, as
`MemoryType` and `DescriptorPoolSize` are. A flag set of one kind is not one of
another: `BufferUsageFlags` is `Flags(BufferUsageFlagBits)`, a type of its own
with the size of a `u32`.

Some commands have a more convenient shape in Volute.

- `enumerate_physical_devices(instance)` returns a
  `Result(Span(PhysicalDevice), Status)`. The bridge makes both Vulkan calls
  and each device keeps the instance alive. `allocate_descriptor_set` and
  `allocate_command_buffer` allocate one object per call.
- An address is of no use in Volute, so `vkMapMemory` is `write_memory_f32`
  and `read_memory_f32`, which map, copy and unmap.
- `queue_submit` takes the command buffers of one `VkSubmitInfo`, with no
  semaphore and no fence, and `queue_wait_idle` waits for them.

The C is `src/vulkan/bridge.c`. It reaches Vulkan through
[volk](https://github.com/zeux/volk), which loads the system's Vulkan when a
program first makes an instance: nothing is linked, and a program that never
calls `create_instance` runs on a machine with no Vulkan at all.

## Lifetimes

A handle is destroyed when nothing holds it any more. No program calls
`vkDestroyBuffer`, and none can destroy a device before its buffers.

Volute drops a value at its last use, which may come before the driver's last
use of what the value stands for: a pipeline is last named where it is bound,
and read when the queue runs the command buffer. So each object in the bridge
holds what the driver may still read through it:

| An object | holds |
| --- | --- |
| A physical device | its instance |
| A device | its physical device |
| What is made on a device | that device |
| A pipeline layout | its set layouts |
| A pipeline | its layout |
| A descriptor set | its pool, its layout, and the buffers written to it |
| A buffer | the memory bound to it |
| A command buffer | its pool, and each pipeline, layout and set bound in it |
| A queue | each command buffer it was handed, until `queue_wait_idle` |

An object is destroyed after its handle and its holders are gone, and before
what it holds. A queue waits for what it is running before it lets go, and a
device waits before it is destroyed.

## Effects

Vulkan is where Volute's functions divide in two ([Effects](language.md#effects)
in the language reference).

A command is a `Π!`. It changes what the driver holds, or its answer depends
on the machine the program runs on, so it happens while the program runs, in
the order written, and only a `λ!` calls it:

```volute
create_buffer = extern Π! (device: Device, info: BufferCreateInfo) Result(Buffer, Status) from "volute_vk__create_buffer";
```

What only reads an object that cannot change is a `Π`:
`get_physical_device_properties`, `get_physical_device_queue_family_properties`,
`get_physical_device_memory_properties`, `get_buffer_memory_requirements` and
`get_device_queue`. So are the structs a command takes, which are plain values
built by plain functions: most of a Vulkan program describes what is to be
done, and describing has no effect.

Most of what a GPU is for has no effect either. The squares of some numbers
are the same on every run, and a program that asks for them should not have to
be a `λ!` all the way up. `trust` is where that is said, once, around the
commands that work them out:

```volute
squares = λ (gpu: Gpu, kernel: Kernel, values: Span(f32)) Span(f32) => trust(
  λ! () => (
    count = span.len(values);
    source = host_buffer(gpu, count);
    target = host_buffer(gpu, count);
    require(vulkan.write_memory_f32(gpu.device, source.memory, 0, values));
    run(gpu, kernel, source, target, count);
    require(vulkan.read_memory_f32(gpu.device, target.memory, 0, count))
  ),
);
```

The promise holds because the buffers are made inside and never seen outside.
What stays a `λ!` is what truly is one: finding a device, which depends on the
machine, and, when there is a window, showing a frame in it.

## What is bound

Enough to run a compute shader.

| | |
| --- | --- |
| Instances | `create_instance` |
| Physical devices | `enumerate_physical_devices`, `get_physical_device_properties`, `get_physical_device_queue_family_properties`, `get_physical_device_memory_properties` |
| Devices and queues | `create_device`, `get_device_queue`, `queue_submit`, `queue_wait_idle`, `device_wait_idle` |
| Shaders and pipelines | `create_shader_module`, `create_descriptor_set_layout`, `create_pipeline_layout`, `create_compute_pipeline` |
| Descriptors | `create_descriptor_pool`, `allocate_descriptor_set`, `update_descriptor_sets` |
| Buffers and memory | `create_buffer`, `get_buffer_memory_requirements`, `allocate_memory`, `bind_buffer_memory`, `write_memory_f32`, `read_memory_f32` |
| Commands | `create_command_pool`, `allocate_command_buffer`, `begin_command_buffer`, `end_command_buffer`, `cmd_bind_pipeline`, `cmd_bind_descriptor_sets`, `cmd_dispatch` |

A shader is SPIR-V: `ShaderModuleCreateInfo { code = include_bytes("square.spv") }`.
`app/shaders/square.spv` is `square.comp` compiled by `glslc`.

## What is not yet

- Images, render passes, graphics pipelines, surfaces and swapchains.
- Fences, semaphores and events; `pNext` and what extensions add to a struct;
  push constants; the instance flag that MoltenVK needs to be listed.
- Memory read and written as other than `f32`.
- Commands outside the compute subset, extension constants and aliases.
- Tensors. `tensor` runs on the CPU until it has a backend written with this
  module.

## Building and running

Bazel downloads the Vulkan headers and volk. A program needs a Vulkan loader
and a driver where it runs, and no more:

```sh
bazelisk run //app:vulkan_compute
bazelisk test //app:vulkan_compute_test
```

The test is tagged `manual`, since `bazelisk test //...` runs on machines with
no Vulkan; CI runs it on Linux with Mesa's lavapipe, a driver that needs no
GPU. On NixOS the loader is not where a program built by Bazel looks, so name
it: `--test_env=LD_LIBRARY_PATH=<vulkan-loader>/lib`, or `LD_LIBRARY_PATH` for
`bazelisk run`.

The Khronos validation layer checks every command, and so checks the bridge:
name it in `enabled_layer_names`, or set
`VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation`.
