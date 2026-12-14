# Vulkan

`vulkan` (`src/vulkan.volute`, the Bazel target `//src:vulkan`) is Vulkan as its
C API has it: the same objects, commands and structs, under the same names, in
Volute's values. It is written from `vk.xml`, the registry that Vulkan is
specified in, by a Volute program. `app/vulkan_compute.volute` uses it to
square numbers on the GPU.

- [From C to Volute](#from-c-to-volute)
- [Failures](#failures)
- [Lifetimes](#lifetimes)
- [Effects](#effects)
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
| A struct, `VkBufferCreateInfo` | A struct, `BufferCreateInfo`, of the same members less `sType` and `pNext` |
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

One thing has no Volute of its own: an address. `vkMapMemory` is therefore
`write_memory_f32` and `read_memory_f32`, written by hand, which map, copy and
unmap.

## Failures

A command that returns a `VkResult` gives a `Result` of what it makes, with
the `VkResult` for its error:

```volute
create_buffer = extern Π! (device: Device, create_info: BufferCreateInfo) Result(Buffer, VkResult) from "volute_vk__create_buffer";
```

`VkResult` has the registry's values: `error_device_lost`,
`error_out_of_pool_memory`. It is the one type that keeps its `Vk`, since
`Result` is the prelude's. A program may look at a failure, and `check` is for
one that does not: it gives what was made, and on a failure ends the program
with `vulkan: a command failed: VK_ERROR_OUT_OF_DEVICE_MEMORY`.

```volute
refused = λ (made: Result(vulkan.Instance, vulkan.VkResult)) Text => match (made) {
  Result(vulkan.Instance, vulkan.VkResult).Ok => "made all the same",
  Result(vulkan.Instance, vulkan.VkResult).Err { error } =>
    if (error == vulkan.error_layer_not_present) "no such layer" else "another failure",
};
```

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
| A buffer | the memory bound to it |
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

`src/vulkan/generate.volute` is a Volute program that reads `vk.xml` with
`xml`, a parser in `src/xml.volute` that gives a tree of `list`s
(`src/list.volute`), and prints the two files that `vulkan` is:

- `src/vulkan.volute`: the handles, enumerations, flags, records and commands.
- `src/vulkan/commands.c`: for each record, the C struct laid out as Volute
  lays it out and what turns one into Vulkan's; for each command, the function
  that an extern in `vulkan.volute` names.

Both are committed, as the parser tree-sitter generates is.
`bazelisk run //src/vulkan:generate` writes them from the registry in the
Vulkan headers that `MODULE.bazel` pins, and
`bazelisk test //src/vulkan:generated_test` fails when they are not what the
generator writes.

The generator starts from a list of commands and follows the registry from
there: the records in their parameters, the records in those, and the handles,
enumerations and flags that any of them names, each with every value that the
registry's own block and the versions of Vulkan give it. A new command is its
name in that list.

Three files are written by hand:

- `src/vulkan/base.volute`: `Flags`, `VkResult`, `check`, and `none`, `absent`, `only`
  and `words`, the bytes of a SPIR-V module as the 32-bit words Vulkan takes.
- `src/vulkan/bridge.c`: objects and what they hold, and memory.
- The lists at the top of the generator, for what the registry does not say:
  which commands have no effect, what holds what once a command has run, and
  how the few handles that `vkDestroy…(device, handle, NULL)` does not destroy
  are destroyed.

It is a program that runs when the bindings are regenerated, not while a
program that imports `vulkan` compiles. Two things would have to change for
that: what is worked out while compiling cannot yet read a span or a text, and
a module's bindings are written, not computed.

The C reaches Vulkan through [volk](https://github.com/zeux/volk), which loads
the system's Vulkan when a program first makes an instance: nothing is linked,
and a program that never calls `create_instance` runs on a machine with no
Vulkan at all.

## What is bound, and what is not yet

Enough to run a compute shader: the 27 commands that
`app/vulkan_compute.volute` uses or sits beside, with the 37 records, 22
handles, 8 enumerations and 21 flag sets they reach.

| | |
| --- | --- |
| Instances | `create_instance` |
| Physical devices | `enumerate_physical_devices`, `get_physical_device_properties`, `get_physical_device_queue_family_properties`, `get_physical_device_memory_properties` |
| Devices and queues | `create_device`, `get_device_queue`, `queue_submit`, `queue_wait_idle` |
| Shaders and pipelines | `create_shader_module`, `create_descriptor_set_layout`, `create_pipeline_layout`, `create_compute_pipelines` |
| Descriptors | `create_descriptor_pool`, `allocate_descriptor_sets`, `update_descriptor_sets` |
| Buffers and memory | `create_buffer`, `get_buffer_memory_requirements`, `allocate_memory`, `bind_buffer_memory`, `write_memory_f32`, `read_memory_f32` |
| Commands | `create_command_pool`, `allocate_command_buffers`, `begin_command_buffer`, `end_command_buffer`, `cmd_bind_pipeline`, `cmd_bind_descriptor_sets`, `cmd_dispatch` |

What the generator does not write yet. It leaves out of a record, with a
`# Without` line above it, a member like these that may be null, and it
refuses a command that needs one, by name, when it is run:

- `pNext`, and so what an extension adds to a record. The values an extension
  adds to an enumeration or a flag set are not there either: only Vulkan's own
  versions are read.
- A union, a function pointer, a bit field, and a count that is a sum.
- A command that gives a scalar through a pointer, or a record beside a
  `VkResult`; and what a second success, such as `VK_TIMEOUT`, says beside what
  was made.
- A handle in a record that Vulkan fills.

And what no generator will write:

- Memory read and written as other than `f32`.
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
