/* The part of `vulkan` that is not written from the registry: objects, what a
   call holds, and memory, which Vulkan maps to an address and Volute copies. */

#include "bridge.h"

#include <stdio.h>
#include <stdlib.h>

void die(const char *command, const char *problem) {
    fprintf(stderr, "vulkan: %s: %s\n", command, problem);
    abort();
}

static void *allocate(size_t count, size_t size) {
    void *memory = calloc(count ? count : 1, size);
    if (!memory) die("the bridge", "out of host memory");
    return memory;
}

static void grow(Object ***objects, size_t count, size_t *capacity) {
    if (count < *capacity) return;
    *capacity = *capacity ? *capacity * 2 : 4;
    *objects = realloc(*objects, *capacity * sizeof **objects);
    if (!*objects) die("the bridge", "out of host memory");
}

/*
 * Objects
 */

Object *object_new(void *handle, Object *device, void (*destroy)(Object *)) {
    Object *object = allocate(1, sizeof *object);
    object->handle = (uint64_t)(uintptr_t)handle;
    object->device = device;
    object->destroy = destroy;
    object->refs = 1;
    return object;
}

void object_hold(Object *object, Object *held) {
    grow(&object->held, object->held_count, &object->held_capacity);
    held->refs += 1;
    object->held[object->held_count++] = held;
}

void object_release_held(Object *object, size_t first) {
    for (size_t i = first; i < object->held_count; ++i) object_release(object->held[i]);
    object->held_count = first;
}

void object_release(void *pointer) {
    Object *object = pointer;
    if (--object->refs) return;
    object->destroy(object);
    object_release_held(object, 0);
    free(object->held);
    free(object);
}

VoluteHostRef handle_of(Object *object) {
    VoluteHostRef ref = { object, object_release };
    return ref;
}

void *boxed(Object *object) {
    return volute_host_ref(object, object_release);
}

/*
 * Calls
 */

struct Block {
    Block *next;
};

void *call_allocate(Call *call, size_t count, size_t size) {
    if (size && count > (SIZE_MAX - sizeof(Block)) / size) die("the bridge", "array too large");
    Block *block = allocate(1, sizeof *block + (count ? count : 1) * size);
    block->next = call->blocks;
    call->blocks = block;
    return block + 1;
}

void call_end(Call *call) {
    while (call->blocks) {
        Block *next = call->blocks->next;
        free(call->blocks);
        call->blocks = next;
    }
    free(call->noted);
}

Object *note(Call *call, void *object) {
    grow(&call->noted, call->noted_count, &call->noted_capacity);
    call->noted[call->noted_count++] = object;
    return object;
}

void hold_noted(Call *call, Object *holder, size_t from) {
    for (size_t i = from; i < call->noted_count; ++i) {
        if (call->noted[i] != holder) object_hold(holder, call->noted[i]);
    }
}

const char *c_string(Call *call, const VoluteSpan *text) {
    char *string = call_allocate(call, text->len + 1, 1);
    if (text->len) memcpy(string, text->data, text->len);
    return string;
}

const char *const *c_strings(Call *call, const VoluteSpan *texts) {
    const char **strings = call_allocate(call, texts->len, sizeof *strings);
    for (size_t i = 0; i < texts->len; ++i) {
        strings[i] = c_string(call, (const VoluteSpan *)texts->data + i);
    }
    return strings;
}

void text_of(VoluteSpan *out, const char *string) {
    size_t length = strlen(string);
    void *bytes = volute_alloc_span(out, length, 1, "Span(u8)");
    if (bytes) memcpy(bytes, string, length);
}

void *vk_handles(Call *call, const VoluteSpan *handles) {
    void **vk = call_allocate(call, handles->len, sizeof *vk);
    for (size_t i = 0; i < handles->len; ++i) {
        Object *object = ((const VoluteHostRef *const *)handles->data)[i]->value;
        vk[i] = HANDLE(void *, note(call, object));
    }
    return vk;
}

/*
 * What the registry does not say
 */

VkResult load_vulkan(void) {
    static bool is_loaded;
    if (is_loaded) return VK_SUCCESS;
    VkResult result = volkInitialize();
    is_loaded = result == VK_SUCCESS;
    return result;
}

void memory_allocated(Object *memory, Object *device, uint64_t size, uint32_t type_index) {
    VkPhysicalDeviceMemoryProperties properties;
    vkGetPhysicalDeviceMemoryProperties(HANDLE(VkPhysicalDevice, device->held[0]), &properties);
    memory->size = size;
    memory->is_mappable = type_index < properties.memoryTypeCount &&
                          (properties.memoryTypes[type_index].propertyFlags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT);
}

/* A failure that a program did not look at ends it. */
void volute_vk__fail(const VoluteSpan *command, const int32_t *result) {
    fprintf(stderr, "vulkan: %.*s: %s\n", (int)command->len, (const char *)command->data, result_name(*result));
    abort();
}

/* `vkMapMemory` gives an address, which Volute has no use for: these map,
   copy and unmap. Memory that the host cannot map, or a range past its end,
   is VK_ERROR_MEMORY_MAP_FAILED. */
static VkResult map(void **address, void *device, Object *memory, uint64_t offset, uint64_t size) {
    if (!memory->is_mappable || offset > memory->size || size > memory->size - offset) {
        return VK_ERROR_MEMORY_MAP_FAILED;
    }
    return vkMapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory), offset, size, 0, address);
}

static void write_memory(MadeUnit *out, void *device, void *memory, uint64_t offset, const VoluteSpan *values, size_t size) {
    void *address;
    *out = unit_result(values->len ? map(&address, device, memory, offset, values->len * size) : VK_SUCCESS);
    if (out->tag == VOLUTE_ERR || !values->len) return;
    memcpy(address, values->data, values->len * size);
    vkUnmapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory));
}

static void read_memory(MadeSpan *out, void *device, void *memory, uint64_t offset, size_t count, size_t size) {
    void *address;
    if (count > SIZE_MAX / size) {
        span_result(out, VK_ERROR_MEMORY_MAP_FAILED);
        return;
    }
    VkResult result = count ? map(&address, device, memory, offset, count * size) : VK_SUCCESS;
    if (!span_result(out, result)) return;
    void *data = volute_alloc_span(&out->ok.value, count, size, size == 1 ? "Span(u8)" : "Span(f32)");
    if (!count) return;
    memcpy(data, address, count * size);
    vkUnmapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory));
}

void volute_vk__write_memory_f32(MadeUnit *out, void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    write_memory(out, device, memory, offset, values, sizeof(float));
}

void volute_vk__read_memory_f32(MadeSpan *out, void *device, void *memory, uint64_t offset, size_t count) {
    read_memory(out, device, memory, offset, count, sizeof(float));
}

void volute_vk__write_memory_bytes(MadeUnit *out, void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    write_memory(out, device, memory, offset, values, 1);
}

void volute_vk__read_memory_bytes(MadeSpan *out, void *device, void *memory, uint64_t offset, size_t count) {
    read_memory(out, device, memory, offset, count, 1);
}

MadeUnit unit_result(VkResult result) {
    return (MadeUnit){ result < 0 ? VOLUTE_ERR : VOLUTE_OK, result };
}

bool span_result(MadeSpan *out, VkResult result) {
    if (result == VK_SUCCESS) {
        out->ok.tag = VOLUTE_OK;
        return true;
    }
    out->err.tag = VOLUTE_ERR;
    out->err.error = result;
    return false;
}
