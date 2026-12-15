# Vulkan

`vulkan` (the package `packages/vulkan`, the Bazel target `//packages/vulkan`)
is Vulkan as its C API has it: the same objects, commands and structs, under
the same names, in Volute's values. It is written from `vk.xml`, the registry
that Vulkan is specified in, by a Volute program.
`packages/vulkan/app/picture.volute` uses it to draw a triangle, to trace rays
at the same one, and to copy a picture, and `graph_vulkan` to run the compute
shaders that `shader` builds, as `packages/shader/kernels.volute` does to
square numbers on the GPU.

- [From C to Volute](#from-c-to-volute)
- [What extends a record](#what-extends-a-record)
- [Failures](#failures)
- [Lifetimes](#lifetimes)
- [Effects](#effects)
- [Images, and what uses them](#images-and-what-uses-them)
- [Rendering](#rendering)
- [Ray tracing](#ray-tracing)
- [How it is written](#how-it-is-written)
- [What is bound, and what is not yet](#what-is-bound-and-what-is-not-yet)
- [Building and running](#building-and-running)

## From C to Volute

Whoever knows Vulkan knows this module: a name here is Vulkan's without its
`vk`, `Vk` or `VK_`, in Volute's case, and a type follows from the one in the
registry by this table.

| Vulkan | Volute |
| --- | --- |
| A command, `vkCreateBuffer` | A function, `create_buffer`, that takes the command's parameters in order |
| A handle, `VkBuffer` | A handle type, `Buffer = extern struct;` |
| A struct, `VkBufferCreateInfo` | A struct, `BufferCreateInfo`, of the same members less `sType` |
| `pNext` | `next`, a `Span` of the structs that extend the record: see [What extends a record](#what-extends-a-record) |
| A union, `VkClearValue` | An enum with a case for each member: `ClearValue.Color { color = … }` |
| The member that says which member of a union is meant, `geometryType` | Nothing: the case says it |
| A member or parameter, `pQueueFamilyIndices` | The same in Volute's case, without the `p` of a pointer: `queue_family_indices` |
| A count and a pointer, `bindingCount` and `pBindings` | One `Span`, `bindings` |
| A pointer to one struct that may be null, `pApplicationInfo` | A `Span` of one or of none: `only(info)`, `absent()` |
| A handle that may be null | An `Option` of the handle |
| `const char *` and `char[N]` | `Text` |
| A fixed array, `float blendConstants[4]` | `Arr(f32, 4)`, and `float matrix[3][4]` is `Arr(f32, 12)`, one row after another |
| A bit field, `uint32_t mask:8` | The number it is a part of: `u32` |
| `VkBool32` | `bool` |
| `pAllocator` | Nothing: Vulkan's own allocator |
| An output parameter, and a pointer to fill | The function's result |
| An array that Vulkan fills, asked for twice to count it | A `Span`, asked for once |
| A `…Flags` and its `…FlagBits` | `Flags(Bit)` and its values: `a \| b` has the bits of both, `has(set, wanted)` asks for them, and `none()` is no bit |
| Flags of 64 bits, `VkAccessFlags2` | `Flags64(Bit)`, with `\|` and `==`; the registry names the set of no bit, `access_2_none` |
| An enum, `VkDescriptorType` | A struct of its number, `DescriptorType`, and a value for each of its values, `descriptor_type_storage_buffer` |
| `VK_BUFFER_USAGE_STORAGE_BUFFER_BIT` | `buffer_usage_storage_buffer` |
| A number that Vulkan names, `VK_WHOLE_SIZE` | `whole_size` |
| `VkDeviceAddress`, and a union of that and a host address | `DeviceAddress`, a buffer and an offset in it: see [Ray tracing](#ray-tracing) |
| `VkRenderPass`, `VkFramebuffer` and `subpass` | Nothing: see [Rendering](#rendering) |
| `vkDestroy…` and `vkFree…` | Nothing: see [Lifetimes](#lifetimes) |
| A `VkResult` that a command returns | A `Result` of what the command makes: see [Failures](#failures) |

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

An array that the registry lets be left out does not say its own count: the
record has the count as Vulkan does, and the array is as long. So a pipeline
whose viewports are set while drawing says `viewport_count = 1` and
`viewports = absent()`. Arrays that share a count are as long as each other,
or the command ends the program.

One thing has no Volute of its own: an address in the host's memory.
`vkMapMemory` is therefore `write_memory_f32` and `read_memory_f32`, which
map, copy and unmap, and the same of `u32` and of `u8`.

## What extends a record

A record that Vulkan extends through `pNext` has a `next`: a span of the
structs that go there, in the order they are linked. Each is a case of an enum
that is named for the record, so only what extends a record goes in it:

```volute
vulkan.GraphicsPipelineCreateInfo {
  next = vulkan.only(
    vulkan.GraphicsPipelineCreateInfoNext.PipelineRenderingCreateInfo {
      it = vulkan.PipelineRenderingCreateInfo {
        view_mask = 0,
        color_attachment_formats = vulkan.only(vulkan.format_r8g8b8a8_unorm),
        depth_attachment_format = vulkan.format_undefined,
        stencil_attachment_format = vulkan.format_undefined,
      },
    },
  ),
  …
}
```

The registry says which struct extends which. The generator has a list of
those that are bound, and a struct joins `next` by its name in that list:
adding one changes no record that a program already writes.

Where Vulkan fills a struct through the `pNext` of the one it gives, as
`vkGetPhysicalDeviceFeatures2` and `vkGetPhysicalDeviceProperties2` do, each
struct is asked for by a function of its own, `get_` and its name:

```volute
limits = vulkan.get_physical_device_ray_tracing_pipeline_properties_khr(physical_device);
```

## Failures

A command that returns a `VkResult` gives a `Result` of what it makes, with
the `VkResult` for its error:

```volute
create_buffer = extern Fn (device: Device, create_info: BufferCreateInfo) {IO} Result(Buffer, VkResult) from "volute_vk__create_buffer";
```

`VkResult` has the registry's values: `error_device_lost`,
`error_out_of_pool_memory`. It is the one type that keeps its `Vk`, since
`Result` is the prelude's. A program may look at a failure, and `check` is for
one that does not: it gives what was made, and on a failure ends the program
with `vulkan: a command failed: VK_ERROR_OUT_OF_DEVICE_MEMORY`.

```volute
refused (made: Result(vulkan.Instance, vulkan.VkResult)) Text = match (made) {
  Result(vulkan.Instance, vulkan.VkResult).Ok => "made all the same",
  Result(vulkan.Instance, vulkan.VkResult).Err { error } =>
    if (error == vulkan.error_layer_not_present) "no such layer" else "another failure",
};
```

A second success, such as `VK_TIMEOUT`, is an `Ok` as `VK_SUCCESS` is. So
`wait_for_fences` takes no timeout: it waits until the fences are signalled.

The C writes the `Result` itself. An enum has a layout that C can write
([Externs](language.md#externs-and-host-interop)), and `volute_runtime.h` has
it for a `Result` as `VOLUTE_RESULT(T, E)`, so the function that an extern
names is all there is to a command:

```c
void volute_vk__create_buffer(HandleResult *out, void *device, const BufferCreateInfo *create_info) {
    …
    VkResult result = vkCreateBuffer(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        …
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
}
```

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
| A buffer or an image | the memory bound to it |
| An acceleration structure | what it was built from: the buffers of its geometry, and the scratch |
| Memory | the acceleration structures of the instances written to it |
| A command buffer | each handle of a `cmd_…` that names it, and the buffer of each address |
| A fence | what a queue was handed to run with it, until `reset_fences` |
| A queue | what it was handed to run without a fence, until `queue_wait_idle` |

An object is destroyed after its handle and its holders are gone, and before
what it holds. A queue waits for what it is running before it lets go, and a
device waits before it is destroyed, as does a fence that is not signalled,
since what it was handed may still run. All but the first row are not in the
registry: the generator has them as a list.

So a program that runs a frame after another, each with a fence that it waits
for and resets, holds no more after the last than after the first.

A command buffer that is recorded again, and memory that instances are
written to again, hold what they held before as well, until they are
destroyed.

## Effects

Vulkan is where Volute's pure and `{IO}` functions meet
([Implicits and effects](language.md#implicits-and-effects) in the language
reference).

A command requires `{IO}`. It changes what the driver holds, or its answer
depends on the machine the program runs on, so it happens while the program
runs, in the order written, and only a function with `{IO}` calls it.

What only reads an object that cannot change is pure: the properties and
features of a physical device, what memory a buffer or an image needs, how
much room an acceleration structure needs, and `get_device_queue`. The
registry does not say which commands these are, so the generator has them as
a list too. The records a command takes are plain values
built by plain functions: most of a Vulkan program describes what is to be
done, and describing has no effect.

Most of what a GPU is for has no effect either. The squares of some numbers
are the same on every run, and a program that asks for them should not have to
carry `{IO}` all the way up. `trust` is where that is said, once, around the
commands that work them out, as `packages/shader/kernels.volute` says it:

```volute
squares (gpu: Gpu, values: Span(f32)) Span(f32) = trust(
  lambda () {IO} => (
    count = span.len(values);
    source = filled_buffer(gpu, words_of(values));
    target = filled_buffer(gpu, span.alloc(count, the(u32, 0)));
    ran = run(gpu, …, array.span([source, target]));
    span.map(read_back(gpu, ran, 1, count).words, math.f32_of_bits)
  ),
);
```

The promise holds because the buffers are made inside and never seen outside.
What keeps `{IO}` is what truly has host effects: finding a device, which
depends on the machine, and, when there is a window, showing a frame in it.

## Images, and what uses them

An image is made with `create_image`, bound to memory with
`bind_image_memory`, and seen through a view from `create_image_view`.
`vulkan` binds `VkImageLayout` with all the values the registry gives it, and
every member and parameter that is a layout is there as Vulkan has it. What a
program writes in them is a choice, and the examples make the one that modern
Vulkan allows: an image is in `image_layout_general` for as long as there is
anything in it. Where the driver has `VK_KHR_unified_image_layouts`, they ask
for it, and that layout is then as good as any other for each use.

What remains of a transition is who waits for whom. `cmd_pipeline_barrier_2`
takes a `DependencyInfo` of barriers for memory, for buffers and for images,
each with the stage and the access before it and after it, in flags of 64
bits. Only an image's first use, when there is nothing in it, says that it was
in `image_layout_undefined`:

```volute
handed (commands: vulkan.CommandBuffer, image: vulkan.Image, old_layout: vulkan.ImageLayout, before: Use, next: Use) {IO} = vulkan.cmd_pipeline_barrier_2(
  commands,
  vulkan.DependencyInfo {
    dependency_flags = vulkan.none(),
    memory_barriers = vulkan.absent(),
    buffer_memory_barriers = vulkan.absent(),
    image_memory_barriers = vulkan.only(
      vulkan.ImageMemoryBarrier2 {
        src_stage_mask = before.stage,
        src_access_mask = before.access,
        dst_stage_mask = next.stage,
        dst_access_mask = next.access,
        old_layout = old_layout,
        new_layout = vulkan.image_layout_general,
        src_queue_family_index = vulkan.queue_family_ignored,
        dst_queue_family_index = vulkan.queue_family_ignored,
        image = image,
        subresource_range = …,
      },
    ),
  },
);
```

`packages/vulkan/app/picture.volute` hands its picture on like this:

| The picture goes | from | to |
| --- | --- | --- |
| to be drawn into | nobody, with nothing in it | color attachment output, writing |
| to be traced into | nobody, with nothing in it | the ray tracing shaders, writing as storage |
| to be filled from a buffer | nobody, with nothing in it | a copy, writing |
| to be read back | whoever wrote it | a copy, reading |

Buffers and memory wait the same way: a top-level acceleration structure for
the one below it to be built, and the rays for the top one.

## Rendering

Rendering is `cmd_begin_rendering` into image views, with no render pass and
no framebuffer. `vulkan` has neither handle, and no `render_pass`, `subpass`
or `framebuffer` in the records that Vulkan has them in.

- A device asks for `dynamic_rendering` and `synchronization_2` in its `next`.
- A graphics pipeline says what it renders into in its own `next`, as a
  `PipelineRenderingCreateInfo` of formats.
- `RenderingInfo` names the views, each with what happens to it when rendering
  begins and ends, and what it is cleared to: a `ClearValue`.
- Vertex and index buffers are bound with `cmd_bind_vertex_buffers` and
  `cmd_bind_index_buffer`, the viewport and the scissor are set with
  `cmd_set_viewport` and `cmd_set_scissor`, and `cmd_draw` and
  `cmd_draw_indexed` draw.

The `drawn` entry of the example does this, into a picture that it then
copies to a buffer and prints.

## Ray tracing

`vulkan` binds the acceleration structures and the ray tracing pipelines of
`VK_KHR_acceleration_structure` and `VK_KHR_ray_tracing_pipeline`.

These commands take addresses in device memory, and an address does not say
which buffer it is in. Volute drops a buffer at its last use, so a bare
address could be read after its buffer was gone. A `DeviceAddress` is
therefore a buffer and an offset in it: whatever reads the address holds the
buffer.

```volute
DeviceAddress = struct { buffer: Option(Buffer), offset: u64 };
```

No buffer is no address, for what Vulkan lets be left out. Where the number
matters, to find a place that is aligned as the driver asks,
`get_buffer_device_address` gives it. An instance refers to an acceleration
structure in the same way: its `acceleration_structure_reference` is the
structure, and the memory that instances are written to holds it.

The `traced` entry of the example goes through all of it:

1. A geometry is a case of `AccelerationStructureGeometryDataKHR`: triangles,
   boxes or instances.
2. `get_acceleration_structure_build_sizes_khr` says how much room a
   structure and its building need. `create_acceleration_structure_khr` makes
   one in a buffer, and `cmd_build_acceleration_structures_khr` builds it,
   with a span of ranges for each structure.
3. `write_memory_acceleration_structure_instance_khr` writes the instances of
   the top-level structure into the buffer that it is built from.
4. `create_ray_tracing_pipelines_khr` takes the shaders and their groups.
   `get_ray_tracing_shader_group_handles_khr` gives what the driver calls each
   group by, which the program writes into the shader binding table.
5. A descriptor write has the top-level structure in its `next`, and
   `cmd_trace_rays_khr` takes the four parts of the table.

## How it is written

`packages/vulkan/generate.volute` is a Volute program that reads `vk.xml` with
`xml`, a parser in `packages/xml` that gives a tree of the standard library's
`std.list`s, and prints the two files that `vulkan` is:

- `packages/vulkan/src/vulkan.volute`: the constants, handles, enumerations,
  flags, records and commands.
- `packages/vulkan/commands.c`: for each record, the C that is laid out as
  Volute lays it out and what turns one into Vulkan's; for each command, the
  function that an extern in `vulkan.volute` names.

Both are committed, as the parser tree-sitter generates is. `bazelisk run
//packages/vulkan:generate` writes them from the registry in the Vulkan headers
that `MODULE.bazel` pins, and `bazelisk test //packages/vulkan:generated_test`
fails when they are not what the generator writes.

The generator starts from a list of commands and follows the registry from
there: the records in their parameters, the records in those and the structs
that extend them, and the handles, enumerations and flags that any of them
names, each with every value that the registry's own block, the versions of
Vulkan and its extensions give it. A new command is its name in that list.

Three files are written by hand:

- `packages/vulkan/src/vulkan/base.volute`: `Flags`, `Flags64`, `VkResult`,
  `check`, and `none`, `absent`, `only` and `words`, the bytes of a SPIR-V
  module as the
  32-bit words Vulkan takes.
- `packages/vulkan/bridge.c`: objects and what they hold, memory, and addresses.
- The lists at the top of the generator, for what the registry does not say:
  which commands have no effect, which structs are bound of those that extend
  another, what holds what once a command has run, what is for a render pass,
  what a parameter is always given, and how the few handles that
  `vkDestroy…(device, handle, NULL)` does not destroy are destroyed.

An enum goes to C as the union that
[the language reference](language.md#externs-and-host-interop) says it is, so
a union of Vulkan's and the `next` of a record are ordinary C on the other
side: a `switch` on the case.

It is a program that runs when the bindings are regenerated, not while a
program that imports `vulkan` compiles. Two things would have to change for
that: what is worked out while compiling cannot yet read a span or a text, and
a module's bindings are written, not computed.

The C reaches Vulkan through [volk](https://github.com/zeux/volk), which loads
the system's Vulkan when a program first makes an instance: nothing is linked,
and a program that never calls `create_instance` runs on a machine with no
Vulkan at all.

## What is bound, and what is not yet

Enough to run a compute shader, to render into an image, to trace rays, and
to run frame after frame: 64 of Vulkan's commands, with the 121 records, 25
handles, 37 enumerations, 49 flag sets and 37 constants they reach, and 25
structs that extend a record.

| | |
| --- | --- |
| Instances | `create_instance` |
| Physical devices | `enumerate_physical_devices`, `enumerate_device_extension_properties`, `get_physical_device_properties`, `get_physical_device_properties_2`, `get_physical_device_features_2`, `get_physical_device_queue_family_properties`, `get_physical_device_memory_properties`, `get_physical_device_cooperative_matrix_properties_khr`, and a `get_…` for each struct of features and properties that is bound |
| Devices and queues | `create_device`, `device_wait_idle`, `get_device_queue`, `queue_submit`, `queue_wait_idle` |
| Fences | `create_fence`, `wait_for_fences`, `reset_fences` |
| Shaders and pipelines | `create_shader_module`, `create_descriptor_set_layout`, `create_pipeline_layout`, `create_compute_pipelines`, `create_graphics_pipelines`, `create_ray_tracing_pipelines_khr`, `get_ray_tracing_shader_group_handles_khr` |
| Descriptors | `create_descriptor_pool`, `allocate_descriptor_sets`, `update_descriptor_sets` |
| Buffers and memory | `create_buffer`, `get_buffer_memory_requirements`, `get_buffer_device_address`, `allocate_memory`, `bind_buffer_memory`, and `write_memory_…` and `read_memory_…` of `f32`, `u32` and `u8` |
| Images | `create_image`, `get_image_memory_requirements`, `bind_image_memory`, `create_image_view`, `create_sampler` |
| Acceleration structures | `create_acceleration_structure_khr`, `get_acceleration_structure_build_sizes_khr`, `cmd_build_acceleration_structures_khr`, `write_memory_acceleration_structure_instance_khr` |
| Commands | `create_command_pool`, `allocate_command_buffers`, `begin_command_buffer`, `end_command_buffer`, `cmd_bind_pipeline`, `cmd_bind_descriptor_sets`, `cmd_push_constants`, `cmd_pipeline_barrier_2` |
| Compute | `cmd_dispatch` |
| Copies and fills | `cmd_copy_buffer`, `cmd_copy_image`, `cmd_copy_buffer_to_image`, `cmd_copy_image_to_buffer`, `cmd_fill_buffer` |
| Drawing | `cmd_begin_rendering`, `cmd_end_rendering`, `cmd_set_viewport`, `cmd_set_scissor`, `cmd_set_cull_mode`, `cmd_bind_vertex_buffers`, `cmd_bind_index_buffer`, `cmd_draw`, `cmd_draw_indexed` |
| Rays | `cmd_trace_rays_khr` |

The examples and `packages/vulkan/fences.volute` run these, but for
`create_sampler`, `device_wait_idle`, `cmd_push_constants`, `cmd_fill_buffer`,
`cmd_set_cull_mode` and `cmd_draw`, and for most of what asks a physical
device about itself. Of that they call `enumerate_device_extension_properties`,
`get_physical_device_queue_family_properties`,
`get_physical_device_memory_properties`, and the `get_…` of the features of
dynamic rendering and of the two structs of properties that ray tracing has;
`graph_vulkan.features` calls the `get_…` of the features that
`graph_vulkan.open` asks about, and `packages/graph_vulkan/features.volute`
those of the subgroup, subgroup size control and float controls properties.

What the generator does not write yet. It leaves out of a record, with a
`# Without` line above it, a member like these that may be null, and it
refuses a command that needs one, by name, when it is run:

- A struct that extends a record and is not in the generator's list.
- A function pointer, a count that is a sum, as that of a sample mask is, and
  an array of pointers to one record each.
- An address in the host's memory, where Vulkan takes that or one in device
  memory.
- A command that gives a scalar through a pointer, or one record beside a
  `VkResult`; and what a second success, such as `VK_TIMEOUT`, says beside what
  was made.
- A handle in a record that Vulkan fills.

And what is not bound at all:

- A window: surfaces, swapchains and presenting, with the semaphores that go
  with them. The records have their handles, which a program writes as none.
- Render passes and framebuffers, which rendering has no use for.

## Building and running

Bazel downloads the Vulkan headers and volk. A program needs a Vulkan loader
and a driver where it runs, and no more:

```sh
bazelisk run //packages/vulkan:picture_drawn
bazelisk test $(bazelisk query 'attr(tags, "\bgpu\b", tests(//packages/vulkan/...)) except attr(tags, "\brays\b", tests(//...))')
bazelisk test $(bazelisk query 'attr(tags, "\brays\b", tests(//packages/vulkan/...))')
```

The picture is of a triangle, the same whether it is drawn or traced:

```
................
.......##.......
......####......
.....######.....
....########....
...##########...
..############..
.##############.
```

Drawing needs Vulkan 1.3, and tracing a driver with ray tracing pipelines.
These tests are tagged `manual` and `gpu`: `bazelisk test //...` runs on
machines with no Vulkan, and the query finds them by the tag. The traced one
is also tagged `rays`, which the second query finds, for a driver that lists
`VK_KHR_ray_tracing_pipeline`. CI runs the tests tagged `gpu` on Linux with
Mesa's lavapipe, a driver that needs no GPU, under the validation layer: those
also tagged `rays` only where that Mesa traces rays. On NixOS the loader is not
where a program built by Bazel looks, so name it:
`--test_env=LD_LIBRARY_PATH=<vulkan-loader>/lib`, or `LD_LIBRARY_PATH` for
`bazelisk run`. `bazelisk test //packages/vulkan:values_test` needs no driver:
it looks at what the module has of the registry.

The shaders of the picture are in `packages/vulkan/app/shaders`, with the
SPIR-V that `glslc --target-env=vulkan1.3 triangle.vert -o triangle.vert.spv`
and its like make of them. A compute shader is Volute, not GLSL: `shader`
builds it and `graph_vulkan` runs it, as
`bazelisk test //packages/shader:compute_test //packages/shader:square_test`
does (doc/shader.md).

The Khronos validation layer checks every command, and so checks the bridge:
name it in `enabled_layer_names`, or set
`VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation`, and
`VK_LAYER_VALIDATE_SYNC=1` for it to check who waits for whom. Ubuntu's
1.3.275 layer then counts what shaders read and write; that of the Vulkan SDK
1.4.363 does so only with `VK_LAYER_SYNCVAL_SHADER_ACCESSES_HEURISTIC=1` as
well. The layer prints what it finds on stdout, so a test run under it fails
on any message. A test is given them with `--test_env`; on NixOS the loader
finds the layer by `XDG_DATA_DIRS`, which a test is given with
`--test_env=XDG_DATA_DIRS`.
