/* What the commands in commands.c are written with: a Vulkan handle as an
   object that holds what must outlive it, and what a command's arguments
   need until it returns. */

#ifndef VOLUTE_VULKAN_BRIDGE_H
#define VOLUTE_VULKAN_BRIDGE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "volk.h"
#include "volute_runtime.h"

/*
 * Objects
 *
 * A Vulkan handle with what the driver may still read through it. Volute
 * drops a handle at its last use, which may come before the driver's: a
 * pipeline is last named when it is bound, and read when the queue runs the
 * command buffer. So an object holds what it was made from or handed, and is
 * destroyed, before any of those, when its own handle and every holder are
 * gone.
 */

typedef struct Object Object;

struct Object {
    uint64_t handle;
    /* The device a child was made on; it is held, directly or through a pool. */
    Object *device;
    void (*destroy)(Object *);
    size_t refs;
    Object **held;
    size_t held_count;
    size_t held_capacity;
    /* For memory: its size, and whether the host can map it. */
    uint64_t size;
    bool is_mappable;
};

_Static_assert(sizeof(VkBuffer) == sizeof(void *), "a Vulkan handle is one pointer");

#define HANDLE(Type, object) ((Type)(uintptr_t)((Object *)(object))->handle)
#define DEVICE(object) HANDLE(VkDevice, ((Object *)(object))->device)

Object *object_new(void *handle, Object *device, void (*destroy)(Object *));
void object_hold(Object *object, Object *held);
/* Let go of what `object` holds, from the one at `first` on. */
void object_release_held(Object *object, size_t first);
void object_release(void *object);
/* The object of the handle at `index` in a span of handles. */
Object *object_at(const VoluteSpan *handles, size_t index);

/* A handle as an extern returns one alone, and as one is in a struct or a span. */
VoluteHostRef handle_of(Object *object);
void *boxed(Object *object);

/* What a command that can fail gives, a `Result(T, VkResult)`: of a handle,
   of a span, and of nothing. */
typedef VOLUTE_RESULT(void *, int32_t) HandleResult;
typedef VOLUTE_RESULT(VoluteSpan, int32_t) SpanResult;
typedef VOLUTE_RESULT_OF_UNIT(int32_t) UnitResult;

/*
 * Calls
 *
 * What a command's arguments need until it returns, and the objects among
 * them, which whatever the command makes or fills must hold.
 */

typedef struct Block Block;

typedef struct {
    Block *blocks;
    Object **noted;
    size_t noted_count;
    size_t noted_capacity;
} Call;

void *call_allocate(Call *call, size_t count, size_t size);
void call_end(Call *call);

/* `object`, noted. */
Object *note(Call *call, void *object);
/* `holder` holds what was noted from the `from`th on, itself excepted. */
void hold_noted(Call *call, Object *holder, size_t from);

const char *c_string(Call *call, const VoluteSpan *text);
const char *const *c_strings(Call *call, const VoluteSpan *texts);
void text_of(VoluteSpan *out, const char *string);
/* The Vulkan handles of a span of handles, each noted. */
void *vk_handles(Call *call, const VoluteSpan *handles);
/* `link` goes where `next` points, and what comes after it goes in its pNext. */
const void **chained_at(const void **next, void *link);

/* A place in a buffer, as Volute's `DeviceAddress` is: the address of it in
   device memory, with the buffer noted. No buffer is no address. */
typedef struct {
    const VoluteHostRef *buffer;
    uint64_t offset;
} DeviceAddress;

VkDeviceAddress address_of(Call *call, const DeviceAddress *given);
/* The number that an instance refers to an acceleration structure by. */
VkDeviceAddress structure_address(Object *structure);

void die(const char *command, const char *problem);

/*
 * What the registry does not say
 */

/* Find the system's Vulkan, before the first instance is made. */
void load_vulkan(void);
/* Memory knows its size and whether the host can map it. */
void memory_allocated(Object *memory, Object *device, uint64_t size, uint32_t type_index);
/* `vkMapMemory` gives an address, which Volute has no use for: these map,
   copy and unmap. Memory that the host cannot map, or a range past its end,
   is VK_ERROR_MEMORY_MAP_FAILED. */
void write_memory(UnitResult *out, void *device, void *memory, uint64_t offset, const void *data, size_t size);
void read_memory(SpanResult *out, void *device, void *memory, uint64_t offset, size_t count, size_t size,
                 const char *type_name);

/* The name of a `VkResult`, in commands.c. */
const char *result_name(int32_t result);

#endif
