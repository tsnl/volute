# Vulkan

`vulkan` (`src/vulkan.volute`, the Bazel target `//src:vulkan`) is Vulkan as its
C API has it: the same objects, commands and structs, under the same names, in
Volute's values. It is written from `vk.xml`, the registry that Vulkan is
specified in, by a Volute program. `app/vulkan_compute.volute` uses it to
square numbers on the GPU. [The rendering example](../app/vulkan_render.volute)
draws into an offscreen image and traces rays into the same pixels.

- [From C to Volute](#from-c-to-volute)
- [Failures](#failures)
- [Lifetimes](#lifetimes)
- [Effects](#effects)
- [How it is written](#how-it-is-written)
- [Images and synchronization](#images-and-synchronization)
- [Graphics and ray tracing](#graphics-and-ray-tracing)
- [Coverage](#coverage)
- [Building and running](#building-and-running)

## From C to Volute

Whoever knows Vulkan knows this module: a name here is Vulkan's without its
`vk`, `Vk` or `VK_`, in Volute's case, and a type follows from the one in the
registry by this table.

| Vulkan | Volute |
| --- | --- |
| A command, `vkCreateBuffer` | A function, `create_buffer`, that takes the command's parameters in order |
| A handle, `VkBuffer` | A handle type, `Buffer = extern struct;` |
| A struct, `VkBufferCreateInfo` | A struct, `BufferCreateInfo`, with a generated `sType` and selected typed `next` fields |
| A member or parameter, `pQueueFamilyIndices` | The same in Volute's case, without the `p` of a pointer: `queue_family_indices` |
| A count and a pointer, `bindingCount` and `pBindings` | One `Span`, `bindings` |
| A pointer to one struct that may be null, `pApplicationInfo` | A `Span` of one or of none: `only(info)`, `absent()` |
| A handle that may be null | An `Option` of the handle |
| `const char *` and `char[N]` | `Text` |
| A fixed array, `float blendConstants[4]` | `Arr(f32, 4)` |
| `VkBool32` | `bool` |
| `pAllocator` | Nothing: Vulkan's own allocator |
| An output parameter, and a pointer to fill | The function's result |
| An array that Vulkan fills, asked for twice to count it | A `Span`, asked for once |
| A `…Flags` and its `…FlagBits` | `Flags(Bit)` and its values: `a \| b` has the bits of both, `has(set, wanted)` asks for them, and `none()` is no bit |
| An enum, `VkDescriptorType` | A struct of its number, `DescriptorType`, and a value for each of its values, `descriptor_type_storage_buffer` |
| `VK_BUFFER_USAGE_STORAGE_BUFFER_BIT` | `buffer_usage_storage_buffer` |
| `vkDestroy…` and `vkFree…` | Nothing: see [Lifetimes](#lifetimes) |
| A `VkResult` | An `Outcome`: see [Failures](#failures) |

A record has every member that the table gives a type, and Volute has no
member that may be left out, so a call writes each one:

```volute
buffer = check(
  vulkan.create_buffer(
    gpu.device,
    vulkan.BufferCreateInfo {
      flags = vulkan.none(),
      size = size,
      usage = vulkan.buffer_usage_storage_buffer,
      sharing_mode = vulkan.sharing_mode_exclusive,
      queue_family_indices = vulkan.absent(),
    },
  ),
);
```

A flag set of one kind is not one of another: `BufferUsageFlags` is
`Flags(BufferUsageFlagBits)`, a type of its own with the size of a `u32`.

For host-visible memory, `write_memory_f32`, `read_memory_f32`,
`write_memory_bytes` and `read_memory_bytes` map a range, copy and unmap it.
Use coherent memory for these operations. A shader table uses a
`DeviceAddress` containing its buffer and byte offset so the command can
retain the buffer until the GPU finishes reading it.

## Failures

A command that returns a `VkResult` gives an `Outcome` of what it makes:

```volute
Outcome = λ (T: Type) => enum { Success { value: T }, Failure { command: Text, result: Result } };
```

`Result` is the `VkResult`, with the registry's values: `error_device_lost`,
`error_out_of_pool_memory`. A program may look at a failure, and `check` is for
one that does not: it gives what was made, and on a failure ends the program
with `vulkan: vkCreateBuffer: VK_ERROR_OUT_OF_DEVICE_MEMORY`.

```volute
describe = λ (outcome: vulkan.Outcome(vulkan.Instance)) Text => match (outcome) {
  vulkan.Outcome(vulkan.Instance).Success => "made an instance",
  vulkan.Outcome(vulkan.Instance).Failure { command, result } =>
    if (result == vulkan.error_layer_not_present) "no such layer" else command,
};
```

The C wrappers use the [tagged result ABI](language.md#results-and-options-in-c)
for handles, spans and unit. Their error payload is the driver's numeric
`VkResult`. The Volute wrapper attaches the command name to a failure.
For a failed batch of pipelines the wrapper destroys any pipelines that
Vulkan already created before returning the error.

## Lifetimes

A handle is destroyed when nothing holds it any more. No program calls
`vkDestroyBuffer`, and none can destroy a device before its buffers.

Volute drops a value at its last use, which may come before the driver's last
use of what the value stands for: a pipeline is last named where it is bound,
and read when the queue runs the command buffer. So each object in the bridge
holds what the driver may still read through it:

| An object | holds |
| --- | --- |
| What a command makes | what it was made from, the `parent` that the registry names, and every handle the command was handed, in its records and its spans too |
| A descriptor set | the handles written to it |
| A buffer or image | the memory bound to it |
| An acceleration structure | its backing buffer and the geometry instances reference |
| A command buffer | each handle of a `cmd_…` that names it |
| A queue | what it was handed to run, until `queue_wait_idle` |

An object is destroyed after its handle and its holders are gone, and before
what it holds. A queue waits for what it is running before it lets go, and a
device waits before it is destroyed. The last three rows are not in the
registry: the generator has them as a list.

## Effects

Vulkan is where Volute's functions divide in two ([Effects](language.md#effects)
in the language reference).

A command is a `Π!`. It changes what the driver holds, or its answer depends
on the machine the program runs on, so it happens while the program runs, in
the order written, and only a `λ!` calls it.

What only reads an object that cannot change is a `Π`:
`get_physical_device_properties`, `get_physical_device_queue_family_properties`,
`get_physical_device_memory_properties`, `get_buffer_memory_requirements` and
`get_device_queue`. The registry does not say which commands these are, so the
generator has them as a list too. The records a command takes are plain values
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
    check(vulkan.write_memory_f32(gpu.device, source.memory, 0, values));
    run(gpu, kernel, source, target, count);
    check(vulkan.read_memory_f32(gpu.device, target.memory, 0, count))
  ),
);
```

The promise holds because the buffers are made inside and never seen outside.
What stays a `λ!` is what truly is one: finding a device, which depends on the
machine, and, when there is a window, showing a frame in it.

## How it is written

Run `bazelisk run //src/vulkan:generate` after changing the registry pin or
generator. [The generator](../src/vulkan/generate.volute) reads the Vulkan
headers' `vk.xml` with [`common.xml`](xml.md). Starting from `bound`, it follows
each command's parameter types through the records, handles, enums and flags
they use. It reads additional enum values from core features and the selected
extension blocks. The registry's flag type determines whether a mask is 32
or 64 bits.

The two generated files are [the Volute module](../src/vulkan.volute) and
[the C command wrappers](../src/vulkan/commands.c). The Python launcher runs
the two Volute writers and formats the module. Both files are committed.
`bazelisk test //src/vulkan:generated_test` regenerates and compares them.

The generator supplies the ownership rules, effect annotations and supported
`pNext` chains. [The base module](../src/vulkan/base.volute) defines typed
flags and outcomes. [The C bridge](../src/vulkan/bridge.c) owns handles and
temporary storage. [Additional declarations](../src/vulkan/commands.volute.in)
cover mapped memory and [ray tracing helpers](../src/vulkan/rays.c) where
Vulkan takes raw addresses or bit fields. [volk](https://github.com/zeux/volk)
loads the system driver at instance creation.

## Images and synchronization

Create an image, query its memory requirements, allocate and bind memory,
then make a view. A new image starts in `image_layout_undefined`.
`cmd_pipeline_barrier_2` takes a `DependencyInfo` with spans of memory,
buffer and image barriers. Set the first image barrier's `old_layout` to
`image_layout_undefined` to discard the previous contents. Set it to
`image_layout_general` for each subsequent access that must preserve them.
The bridge supplies `GENERAL` for every destination layout, rendering
attachment, image descriptor and copy. The module still exports all distinct
image layout values from the pinned registry.

The rendering example records the following dependencies on a single queue.
Each row identifies the producer and consumer of a resource.

| Resource | Source stage and access | Destination stage and access |
| --- | --- | --- |
| New image | None | Color attachment output, write |
| Color image when tracing | Color attachment output, write | Ray tracing shader, storage read and write |
| Image for readback | Last writer, color or ray shader | Copy, transfer read |
| Readback buffer | Copy, transfer write | Host, read |
| Triangle structure | Acceleration structure build, write | Acceleration structure build, read |
| Scene | Acceleration structure build, write | Ray tracing shader, acceleration structure read |

Supply `queue_family_ignored` for both family indices on the same queue.
Stages and accesses use `Flags64` so `pipeline_stage_2_copy` and
`access_2_shader_storage_write` retain their high bits.

## Graphics and ray tracing

Request Vulkan 1.3 with `make_api_version(1, 3, 0)`. Query
`get_physical_device_features_2` and enable `dynamic_rendering` and
`synchronization_2` in `DeviceCreateInfo.next`. For a compute-only device
the extra chain can be `absent()`. The example's `features` function shows
the full chain.

`create_graphics_pipelines` uses `GraphicsPipelineCreateInfo.next` for the
formats in `PipelineRenderingCreateInfo`. Use `cmd_begin_rendering` with
attachment views, bind a pipeline, set the viewport and scissor, draw, and
call `cmd_end_rendering`. The path uses dynamic rendering throughout.
`clear_value` holds four floats. The first float gives a depth clear.

For rays, enable `ray_tracing_extensions` and chain the buffer device address,
acceleration structure and ray tracing pipeline features. Allocate addressable
buffer memory with `MemoryAllocateFlagsInfo`. The example does the following.

1. Build a bottom-level structure from non-indexed XYZ `f32` triangles with
   `cmd_build_triangles_khr`, then a top-level structure from transformed
   instances with `cmd_build_instances_khr`. The bridge sizes storage and
   aligns scratch memory using the device's reported requirements.
2. Bind the storage image and acceleration structure descriptors. Use
   `WriteDescriptorSet.next` for the acceleration structures.
3. Call `create_ray_tracing_pipelines_khr` and fetch the shader group handles.
   Align the table regions using the handle size, handle alignment and
   base alignment reported by the physical device.
4. Bind the pipeline and descriptor set, then dispatch `cmd_trace_rays_khr`.

## Coverage

The bindings cover the compute example, offscreen dynamic rendering,
vertex and index buffers, direct and indexed draws, images, views, samplers,
buffer and image copies, synchronization2 and KHR ray pipelines. The ray
build helpers currently handle triangle geometry and instances. Presentation,
arbitrary extension chains, custom sample masks and shader group capture
replay are outside this set. The generator marks unsupported optional
members with a `# Without` line and rejects unsupported required members.

## Building and running

Bazel fetches Vulkan headers and volk. Running the examples requires a loader
and a driver. Graphics needs Vulkan 1.3 with dynamic rendering and
synchronization2. The ray test additionally needs KHR ray tracing pipelines
and acceleration structures.

```sh
bazelisk run //app:vulkan_compute
bazelisk test //app:vulkan_compute_test //src/vulkan:error_test
bazelisk test //app:vulkan_graphics_test
bazelisk test //app:vulkan_rays_test
```

The graphics test reads back two red pixels. The ray test adds green on a
hit and blue on a miss. Both compare all eight floating-point channels.
To refresh the checked-in SPIR-V, run the following from the repository root.

```sh
for stage in vert frag rgen rmiss rchit; do
  glslc --target-env=vulkan1.2 app/shaders/triangle.$stage -o app/shaders/triangle.$stage.spv
done
```

Driver tests are tagged `manual`. Linux CI runs compute, error handling and
graphics on Mesa, and runs the ray test where the driver advertises support.
On NixOS pass `--test_env=LD_LIBRARY_PATH=<vulkan-loader>/lib`.
For validation, pass `--test_env=VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation`
and `--test_env=VK_LAYER_VALIDATE_SYNC=1` with the Khronos layer installed.
