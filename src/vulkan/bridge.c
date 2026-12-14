/* The generated bindings call these adapters for Vulkan ownership and marshalling. */

#include "volute_runtime.h"

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "volk.h"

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

#define HANDLE(Type, object) ((Type)(uintptr_t)((Object *)(object))->handle)

static void die(const char *command, const char *problem) {
    fprintf(stderr, "vulkan: %s: %s\n", command, problem);
    abort();
}

static void *allocate(size_t count, size_t size) {
    void *memory = calloc(count ? count : 1, size);
    if (!memory) die("the bridge", "out of host memory");
    return memory;
}

static Object *object_new(uint64_t handle, Object *device, void (*destroy)(Object *)) {
    Object *object = allocate(1, sizeof *object);
    object->handle = handle;
    object->device = device;
    object->destroy = destroy;
    object->refs = 1;
    return object;
}

static void object_hold(Object *object, Object *held) {
    if (object->held_count == object->held_capacity) {
        object->held_capacity = object->held_capacity ? object->held_capacity * 2 : 4;
        object->held = realloc(object->held, object->held_capacity * sizeof *object->held);
        if (!object->held) die("the bridge", "out of host memory");
    }
    held->refs += 1;
    object->held[object->held_count++] = held;
}

static void object_release(void *pointer);

/* Let go of what `object` holds, from the one at `first` on. */
static void object_release_held(Object *object, size_t first) {
    for (size_t i = first; i < object->held_count; ++i) object_release(object->held[i]);
    object->held_count = first;
}

static void object_release(void *pointer) {
    Object *object = pointer;
    if (--object->refs) return;
    object->destroy(object);
    object_release_held(object, 0);
    free(object->held);
    free(object);
}

static VoluteHostRef handle_of(Object *object) {
    VoluteHostRef ref = { object, object_release };
    return ref;
}

static Object *object_at(const VoluteSpan *handles, size_t index) {
    return ((const VoluteHostRef *const *)handles->data)[index]->value;
}

#include "bindings.h"

/*
 * Arguments that last until the command returns
 */

typedef struct Scratch Scratch;

struct Scratch {
    Scratch *next;
};

static void *scratch_allocate(Scratch **scratch, size_t count, size_t size) {
    Scratch *block = allocate(1, sizeof *block + (count ? count : 1) * size);
    block->next = *scratch;
    *scratch = block;
    return block + 1;
}

static void scratch_free(Scratch *scratch) {
    while (scratch) {
        Scratch *next = scratch->next;
        free(scratch);
        scratch = next;
    }
}

static const char *c_string(Scratch **scratch, const VoluteSpan *text) {
    char *string = scratch_allocate(scratch, text->len + 1, 1);
    if (text->len) memcpy(string, text->data, text->len);
    return string;
}

static const char *const *c_strings(Scratch **scratch, const VoluteSpan *texts) {
    const char **strings = scratch_allocate(scratch, texts->len, sizeof *strings);
    for (size_t i = 0; i < texts->len; ++i) {
        strings[i] = c_string(scratch, (const VoluteSpan *)texts->data + i);
    }
    return strings;
}

static void text_of(VoluteSpan *out, const char *string) {
    size_t length = strlen(string);
    void *bytes = volute_alloc_span(out, length, 1, "Span(u8)");
    if (bytes) memcpy(bytes, string, length);
}

/*
 * Instances and physical devices
 */

static void destroy_instance(Object *instance) {
    vkDestroyInstance(HANDLE(VkInstance, instance), NULL);
}

static VkResult create_instance(Object **out, const InstanceCreateInfo *info) {
    static bool is_loaded;
    if (!is_loaded) {
        VkResult loaded = volkInitialize();
        if (loaded != VK_SUCCESS) return loaded;
        is_loaded = true;
    }
    Scratch *scratch = NULL;
    VkApplicationInfo application = {
        .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName = c_string(&scratch, &info->application_info.application_name),
        .applicationVersion = info->application_info.application_version,
        .pEngineName = c_string(&scratch, &info->application_info.engine_name),
        .engineVersion = info->application_info.engine_version,
        .apiVersion = info->application_info.api_version,
    };
    VkInstanceCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
        .pApplicationInfo = &application,
        .enabledLayerCount = (uint32_t)info->enabled_layer_names.len,
        .ppEnabledLayerNames = c_strings(&scratch, &info->enabled_layer_names),
        .enabledExtensionCount = (uint32_t)info->enabled_extension_names.len,
        .ppEnabledExtensionNames = c_strings(&scratch, &info->enabled_extension_names),
    };
    VkInstance instance;
    VkResult status = vkCreateInstance(&create, NULL, &instance);
    scratch_free(scratch);
    if (status != VK_SUCCESS) return status;
    volkLoadInstance(instance);
    *out = object_new((uint64_t)(uintptr_t)instance, NULL, destroy_instance);
    return VK_SUCCESS;
}

static void destroy_nothing(Object *object) {
    (void)object;
}

static VkResult enumerate_physical_devices(VoluteSpan *out, void *instance) {
    VkInstance handle = HANDLE(VkInstance, instance);
    uint32_t count = 0;
    VkResult status = vkEnumeratePhysicalDevices(handle, &count, NULL);
    if (status != VK_SUCCESS) return status;
    VkPhysicalDevice *devices = allocate(count, sizeof *devices);
    status = vkEnumeratePhysicalDevices(handle, &count, devices);
    if (status == VK_SUCCESS) {
        VoluteHostRef **refs = volute_alloc_span(out, count, sizeof *refs, "Span(PhysicalDevice)");
        for (uint32_t i = 0; i < count; ++i) {
            Object *device = object_new((uint64_t)(uintptr_t)devices[i], NULL, destroy_nothing);
            object_hold(device, instance);
            refs[i] = volute_alloc_host_ref(device, object_release);
        }
    }
    free(devices);
    return status;
}

void volute_vk__get_physical_device_properties(PhysicalDeviceProperties *out, void *physical_device) {
    VkPhysicalDeviceProperties properties;
    vkGetPhysicalDeviceProperties(HANDLE(VkPhysicalDevice, physical_device), &properties);
    out->api_version = properties.apiVersion;
    out->driver_version = properties.driverVersion;
    out->vendor_id = properties.vendorID;
    out->device_id = properties.deviceID;
    out->device_type = (uint32_t)properties.deviceType;
    text_of(&out->device_name, properties.deviceName);
}

void volute_vk__get_physical_device_queue_family_properties(VoluteSpan *out, void *physical_device) {
    VkPhysicalDevice device = HANDLE(VkPhysicalDevice, physical_device);
    uint32_t count = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(device, &count, NULL);
    VkQueueFamilyProperties *families = allocate(count, sizeof *families);
    vkGetPhysicalDeviceQueueFamilyProperties(device, &count, families);
    QueueFamilyProperties *given = volute_alloc_span(out, count, sizeof *given, "Span(QueueFamilyProperties)");
    for (uint32_t i = 0; i < count; ++i) {
        given[i].queue_flags = families[i].queueFlags;
        given[i].queue_count = families[i].queueCount;
    }
    free(families);
}

_Static_assert(sizeof(VkMemoryType) == sizeof(MemoryType) && sizeof(VkMemoryHeap) == sizeof(MemoryHeap),
               "MemoryType and MemoryHeap are Vulkan's own structs");

void volute_vk__get_physical_device_memory_properties(PhysicalDeviceMemoryProperties *out, void *physical_device) {
    VkPhysicalDeviceMemoryProperties properties;
    vkGetPhysicalDeviceMemoryProperties(HANDLE(VkPhysicalDevice, physical_device), &properties);
    size_t types = properties.memoryTypeCount;
    size_t heaps = properties.memoryHeapCount;
    void *given_types = volute_alloc_span(&out->memory_types, types, sizeof(VkMemoryType), "Span(MemoryType)");
    if (types) memcpy(given_types, properties.memoryTypes, types * sizeof(VkMemoryType));
    void *given_heaps = volute_alloc_span(&out->memory_heaps, heaps, sizeof(VkMemoryHeap), "Span(MemoryHeap)");
    if (heaps) memcpy(given_heaps, properties.memoryHeaps, heaps * sizeof(VkMemoryHeap));
}

/*
 * Devices and queues
 */

static void destroy_device(Object *device) {
    vkDeviceWaitIdle(HANDLE(VkDevice, device));
    vkDestroyDevice(HANDLE(VkDevice, device), NULL);
}

static VkResult create_device(Object **out, void *physical_device, const DeviceCreateInfo *info) {
    Scratch *scratch = NULL;
    size_t count = info->queue_create_infos.len;
    const DeviceQueueCreateInfo *queues = (const DeviceQueueCreateInfo *)info->queue_create_infos.data;
    VkDeviceQueueCreateInfo *queue_infos = scratch_allocate(&scratch, count, sizeof *queue_infos);
    for (size_t i = 0; i < count; ++i) {
        queue_infos[i] = (VkDeviceQueueCreateInfo){
            .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
            .queueFamilyIndex = queues[i].queue_family_index,
            .queueCount = (uint32_t)queues[i].queue_priorities.len,
            .pQueuePriorities = (const float *)queues[i].queue_priorities.data,
        };
    }
    VkDeviceCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = (uint32_t)count,
        .pQueueCreateInfos = queue_infos,
        .enabledExtensionCount = (uint32_t)info->enabled_extension_names.len,
        .ppEnabledExtensionNames = c_strings(&scratch, &info->enabled_extension_names),
    };
    VkDevice device;
    VkResult status = vkCreateDevice(HANDLE(VkPhysicalDevice, physical_device), &create, NULL, &device);
    scratch_free(scratch);
    if (status != VK_SUCCESS) return status;
    Object *object = object_new((uint64_t)(uintptr_t)device, NULL, destroy_device);
    object_hold(object, physical_device);
    *out = object;
    return VK_SUCCESS;
}

/* Made on `device`, which it holds. */
static Object *child_new(uint64_t handle, void *device, void (*destroy)(Object *)) {
    Object *object = object_new(handle, device, destroy);
    object_hold(object, device);
    return object;
}

#define DEVICE(object) HANDLE(VkDevice, ((Object *)(object))->device)

/* A queue holds the command buffers it was handed until it has run them.
   Its device, which it holds first, it keeps. */
static void destroy_queue(Object *queue) {
    vkQueueWaitIdle(HANDLE(VkQueue, queue));
}

VoluteHostRef volute_vk__get_device_queue(void *device, uint32_t queue_family_index, uint32_t queue_index) {
    VkQueue queue;
    vkGetDeviceQueue(HANDLE(VkDevice, device), queue_family_index, queue_index, &queue);
    return handle_of(child_new((uint64_t)(uintptr_t)queue, device, destroy_queue));
}

/*
 * Shaders, layouts and pipelines
 */

static void destroy_shader_module(Object *module) {
    vkDestroyShaderModule(DEVICE(module), HANDLE(VkShaderModule, module), NULL);
}

static VkResult create_shader_module(Object **out, void *device, const ShaderModuleCreateInfo *info) {
    if (info->code.len % sizeof(uint32_t)) die("vkCreateShaderModule", "SPIR-V is a whole number of 32-bit words");
    Scratch *scratch = NULL;
    uint32_t *words = scratch_allocate(&scratch, info->code.len / sizeof(uint32_t), sizeof *words);
    if (info->code.len) memcpy(words, info->code.data, info->code.len);
    VkShaderModuleCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = info->code.len,
        .pCode = words,
    };
    VkShaderModule module;
    VkResult status = vkCreateShaderModule(HANDLE(VkDevice, device), &create, NULL, &module);
    scratch_free(scratch);
    if (status != VK_SUCCESS) return status;
    *out = child_new((uint64_t)(uintptr_t)module, device, destroy_shader_module);
    return VK_SUCCESS;
}

static void destroy_descriptor_set_layout(Object *layout) {
    vkDestroyDescriptorSetLayout(DEVICE(layout), HANDLE(VkDescriptorSetLayout, layout), NULL);
}

static VkResult create_descriptor_set_layout(Object **out, void *device, const DescriptorSetLayoutCreateInfo *info) {
    Scratch *scratch = NULL;
    size_t count = info->bindings.len;
    const DescriptorSetLayoutBinding *given = (const DescriptorSetLayoutBinding *)info->bindings.data;
    VkDescriptorSetLayoutBinding *bindings = scratch_allocate(&scratch, count, sizeof *bindings);
    for (size_t i = 0; i < count; ++i) {
        bindings[i] = (VkDescriptorSetLayoutBinding){
            .binding = given[i].binding,
            .descriptorType = (VkDescriptorType)given[i].descriptor_type,
            .descriptorCount = given[i].descriptor_count,
            .stageFlags = given[i].stage_flags,
        };
    }
    VkDescriptorSetLayoutCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = (uint32_t)count,
        .pBindings = bindings,
    };
    VkDescriptorSetLayout layout;
    VkResult status = vkCreateDescriptorSetLayout(HANDLE(VkDevice, device), &create, NULL, &layout);
    scratch_free(scratch);
    if (status != VK_SUCCESS) return status;
    *out = child_new((uint64_t)(uintptr_t)layout, device, destroy_descriptor_set_layout);
    return VK_SUCCESS;
}

static void destroy_pipeline_layout(Object *layout) {
    vkDestroyPipelineLayout(DEVICE(layout), HANDLE(VkPipelineLayout, layout), NULL);
}

static VkResult create_pipeline_layout(Object **out, void *device, const PipelineLayoutCreateInfo *info) {
    Scratch *scratch = NULL;
    size_t count = info->set_layouts.len;
    VkDescriptorSetLayout *set_layouts = scratch_allocate(&scratch, count, sizeof *set_layouts);
    for (size_t i = 0; i < count; ++i) {
        set_layouts[i] = HANDLE(VkDescriptorSetLayout, object_at(&info->set_layouts, i));
    }
    VkPipelineLayoutCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = (uint32_t)count,
        .pSetLayouts = set_layouts,
    };
    VkPipelineLayout layout;
    VkResult status = vkCreatePipelineLayout(HANDLE(VkDevice, device), &create, NULL, &layout);
    scratch_free(scratch);
    if (status != VK_SUCCESS) return status;
    Object *object = child_new((uint64_t)(uintptr_t)layout, device, destroy_pipeline_layout);
    for (size_t i = 0; i < count; ++i) object_hold(object, object_at(&info->set_layouts, i));
    *out = object;
    return VK_SUCCESS;
}

static void destroy_pipeline(Object *pipeline) {
    vkDestroyPipeline(DEVICE(pipeline), HANDLE(VkPipeline, pipeline), NULL);
}

static VkResult create_compute_pipeline(Object **out, void *device, const ComputePipelineCreateInfo *info) {
    Scratch *scratch = NULL;
    VkComputePipelineCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = {
            .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
            .stage = (VkShaderStageFlagBits)info->stage.stage,
            .module = HANDLE(VkShaderModule, info->stage.module->value),
            .pName = c_string(&scratch, &info->stage.name),
        },
        .layout = HANDLE(VkPipelineLayout, info->layout->value),
    };
    VkPipeline pipeline;
    VkResult status = vkCreateComputePipelines(HANDLE(VkDevice, device), VK_NULL_HANDLE, 1, &create, NULL, &pipeline);
    scratch_free(scratch);
    if (status != VK_SUCCESS) return status;
    Object *object = child_new((uint64_t)(uintptr_t)pipeline, device, destroy_pipeline);
    object_hold(object, info->layout->value);
    *out = object;
    return VK_SUCCESS;
}

/*
 * Descriptor pools and sets
 */

_Static_assert(sizeof(DescriptorPoolSize) == sizeof(VkDescriptorPoolSize),
               "DescriptorPoolSize is Vulkan's own struct");

static void destroy_descriptor_pool(Object *pool) {
    vkDestroyDescriptorPool(DEVICE(pool), HANDLE(VkDescriptorPool, pool), NULL);
}

static VkResult create_descriptor_pool(Object **out, void *device, const DescriptorPoolCreateInfo *info) {
    VkDescriptorPoolCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        /* A set is freed when its handle dies, on its own. */
        .flags = VK_DESCRIPTOR_POOL_CREATE_FREE_DESCRIPTOR_SET_BIT,
        .maxSets = info->max_sets,
        .poolSizeCount = (uint32_t)info->pool_sizes.len,
        .pPoolSizes = (const VkDescriptorPoolSize *)info->pool_sizes.data,
    };
    VkDescriptorPool pool;
    VkResult status = vkCreateDescriptorPool(HANDLE(VkDevice, device), &create, NULL, &pool);
    if (status != VK_SUCCESS) return status;
    *out = child_new((uint64_t)(uintptr_t)pool, device, destroy_descriptor_pool);
    return VK_SUCCESS;
}

/* A set or a command buffer holds its pool first. */
static Object *pooled_new(uint64_t handle, Object *pool, void (*destroy)(Object *)) {
    Object *object = object_new(handle, pool->device, destroy);
    object_hold(object, pool);
    return object;
}

static void destroy_descriptor_set(Object *set) {
    VkDescriptorSet handle = HANDLE(VkDescriptorSet, set);
    vkFreeDescriptorSets(DEVICE(set), HANDLE(VkDescriptorPool, set->held[0]), 1, &handle);
}

static VkResult allocate_descriptor_set(Object **out, void *device, void *descriptor_pool, void *set_layout) {
    VkDescriptorSetLayout layout = HANDLE(VkDescriptorSetLayout, set_layout);
    VkDescriptorSetAllocateInfo allocate_info = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = HANDLE(VkDescriptorPool, descriptor_pool),
        .descriptorSetCount = 1,
        .pSetLayouts = &layout,
    };
    VkDescriptorSet set;
    VkResult status = vkAllocateDescriptorSets(HANDLE(VkDevice, device), &allocate_info, &set);
    if (status != VK_SUCCESS) return status;
    Object *object = pooled_new((uint64_t)(uintptr_t)set, descriptor_pool, destroy_descriptor_set);
    object_hold(object, set_layout);
    *out = object;
    return VK_SUCCESS;
}

void volute_vk__update_descriptor_sets(void *device, const VoluteSpan *writes) {
    Scratch *scratch = NULL;
    const WriteDescriptorSet *given = (const WriteDescriptorSet *)writes->data;
    VkWriteDescriptorSet *vk_writes = scratch_allocate(&scratch, writes->len, sizeof *vk_writes);
    for (size_t i = 0; i < writes->len; ++i) {
        size_t count = given[i].buffer_info.len;
        const DescriptorBufferInfo *buffers = (const DescriptorBufferInfo *)given[i].buffer_info.data;
        VkDescriptorBufferInfo *buffer_infos = scratch_allocate(&scratch, count, sizeof *buffer_infos);
        for (size_t j = 0; j < count; ++j) {
            buffer_infos[j] = (VkDescriptorBufferInfo){
                .buffer = HANDLE(VkBuffer, buffers[j].buffer->value),
                .offset = buffers[j].offset,
                .range = buffers[j].range,
            };
            object_hold(given[i].dst_set->value, buffers[j].buffer->value);
        }
        vk_writes[i] = (VkWriteDescriptorSet){
            .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
            .dstSet = HANDLE(VkDescriptorSet, given[i].dst_set->value),
            .dstBinding = given[i].dst_binding,
            .dstArrayElement = given[i].dst_array_element,
            .descriptorCount = (uint32_t)count,
            .descriptorType = (VkDescriptorType)given[i].descriptor_type,
            .pBufferInfo = buffer_infos,
        };
    }
    vkUpdateDescriptorSets(HANDLE(VkDevice, device), (uint32_t)writes->len, vk_writes, 0, NULL);
    scratch_free(scratch);
}

/*
 * Buffers and memory
 */

static void destroy_buffer(Object *buffer) {
    vkDestroyBuffer(DEVICE(buffer), HANDLE(VkBuffer, buffer), NULL);
}

static VkResult create_buffer(Object **out, void *device, const BufferCreateInfo *info) {
    VkBufferCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = info->size,
        .usage = info->usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
    };
    VkBuffer buffer;
    VkResult status = vkCreateBuffer(HANDLE(VkDevice, device), &create, NULL, &buffer);
    if (status != VK_SUCCESS) return status;
    *out = child_new((uint64_t)(uintptr_t)buffer, device, destroy_buffer);
    return VK_SUCCESS;
}

void volute_vk__get_buffer_memory_requirements(MemoryRequirements *out, void *device, void *buffer) {
    VkMemoryRequirements requirements;
    vkGetBufferMemoryRequirements(HANDLE(VkDevice, device), HANDLE(VkBuffer, buffer), &requirements);
    out->size = requirements.size;
    out->alignment = requirements.alignment;
    out->memory_type_bits = requirements.memoryTypeBits;
}

static void destroy_memory(Object *memory) {
    vkFreeMemory(DEVICE(memory), HANDLE(VkDeviceMemory, memory), NULL);
}

static VkResult allocate_memory(Object **out, void *device, const MemoryAllocateInfo *info) {
    VkMemoryAllocateInfo allocate_info = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = info->allocation_size,
        .memoryTypeIndex = info->memory_type_index,
    };
    VkPhysicalDeviceMemoryProperties properties;
    Object *physical_device = ((Object *)device)->held[0];
    vkGetPhysicalDeviceMemoryProperties(HANDLE(VkPhysicalDevice, physical_device), &properties);
    if (info->memory_type_index >= properties.memoryTypeCount) die("vkAllocateMemory", "no memory type has this index");
    VkDeviceMemory memory;
    VkResult status = vkAllocateMemory(HANDLE(VkDevice, device), &allocate_info, NULL, &memory);
    if (status != VK_SUCCESS) return status;
    Object *object = child_new((uint64_t)(uintptr_t)memory, device, destroy_memory);
    object->size = info->allocation_size;
    object->is_mappable =
        properties.memoryTypes[info->memory_type_index].propertyFlags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT;
    *out = object;
    return VK_SUCCESS;
}

static VkResult bind_buffer_memory(void *device, void *buffer, void *memory, uint64_t memory_offset) {
    VkResult status = vkBindBufferMemory(HANDLE(VkDevice, device), HANDLE(VkBuffer, buffer), HANDLE(VkDeviceMemory, memory), memory_offset);
    if (status != VK_SUCCESS) return status;
    object_hold(buffer, memory);
    return VK_SUCCESS;
}

/* `vkMapMemory` gives an address, which Volute has no use for: the bridge
   maps, copies and unmaps. */
static VkResult map(void **address, void *device, Object *memory, uint64_t offset, size_t count) {
    if (!memory->is_mappable || offset > memory->size || count > (memory->size - offset) / sizeof(float))
        return VK_ERROR_MEMORY_MAP_FAILED;
    return vkMapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory), offset,
                       count * sizeof(float), 0, address);
}

static VkResult write_memory_f32(void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    if (!values->len) return VK_SUCCESS;
    void *address;
    VkResult status = map(&address, device, memory, offset, values->len);
    if (status != VK_SUCCESS) return status;
    memcpy(address, values->data, values->len * sizeof(float));
    vkUnmapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory));
    return VK_SUCCESS;
}

static VkResult read_memory_f32(VoluteSpan *out, void *device, void *memory, uint64_t offset, size_t count) {
    if (!count) {
        *out = (VoluteSpan){0};
        return VK_SUCCESS;
    }
    void *address;
    VkResult status = map(&address, device, memory, offset, count);
    if (status != VK_SUCCESS) return status;
    void *values = volute_alloc_span(out, count, sizeof(float), "Span(f32)");
    memcpy(values, address, count * sizeof(float));
    vkUnmapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory));
    return VK_SUCCESS;
}

/*
 * Command pools and command buffers
 */

static void destroy_command_pool(Object *pool) {
    vkDestroyCommandPool(DEVICE(pool), HANDLE(VkCommandPool, pool), NULL);
}

static VkResult create_command_pool(Object **out, void *device, const CommandPoolCreateInfo *info) {
    VkCommandPoolCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .queueFamilyIndex = info->queue_family_index,
    };
    VkCommandPool pool;
    VkResult status = vkCreateCommandPool(HANDLE(VkDevice, device), &create, NULL, &pool);
    if (status != VK_SUCCESS) return status;
    *out = child_new((uint64_t)(uintptr_t)pool, device, destroy_command_pool);
    return VK_SUCCESS;
}

static void destroy_command_buffer(Object *command_buffer) {
    VkCommandBuffer handle = HANDLE(VkCommandBuffer, command_buffer);
    vkFreeCommandBuffers(DEVICE(command_buffer), HANDLE(VkCommandPool, command_buffer->held[0]), 1, &handle);
}

static VkResult allocate_command_buffer(Object **out, void *device, void *command_pool) {
    VkCommandBufferAllocateInfo allocate_info = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = HANDLE(VkCommandPool, command_pool),
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
        .commandBufferCount = 1,
    };
    VkCommandBuffer command_buffer;
    VkResult status = vkAllocateCommandBuffers(HANDLE(VkDevice, device), &allocate_info, &command_buffer);
    if (status != VK_SUCCESS) return status;
    *out = pooled_new((uint64_t)(uintptr_t)command_buffer, command_pool, destroy_command_buffer);
    return VK_SUCCESS;
}

static VkResult begin_command_buffer(void *command_buffer) {
    VkCommandBufferBeginInfo begin = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
    return vkBeginCommandBuffer(HANDLE(VkCommandBuffer, command_buffer), &begin);
}

void volute_vk__cmd_bind_pipeline(void *command_buffer, const uint32_t *bind_point, void *pipeline) {
    vkCmdBindPipeline(HANDLE(VkCommandBuffer, command_buffer), (VkPipelineBindPoint)*bind_point,
                      HANDLE(VkPipeline, pipeline));
    object_hold(command_buffer, pipeline);
}

void volute_vk__cmd_bind_descriptor_sets(void *command_buffer, const uint32_t *bind_point, void *layout,
                                         uint32_t first_set, const VoluteSpan *descriptor_sets) {
    Scratch *scratch = NULL;
    size_t count = descriptor_sets->len;
    VkDescriptorSet *sets = scratch_allocate(&scratch, count, sizeof *sets);
    for (size_t i = 0; i < count; ++i) {
        sets[i] = HANDLE(VkDescriptorSet, object_at(descriptor_sets, i));
        object_hold(command_buffer, object_at(descriptor_sets, i));
    }
    vkCmdBindDescriptorSets(HANDLE(VkCommandBuffer, command_buffer), (VkPipelineBindPoint)*bind_point,
                            HANDLE(VkPipelineLayout, layout), first_set, (uint32_t)count, sets, 0, NULL);
    object_hold(command_buffer, layout);
    scratch_free(scratch);
}

/*
 * Queues
 */

static VkResult queue_submit(void *queue, const VoluteSpan *command_buffers) {
    Scratch *scratch = NULL;
    size_t count = command_buffers->len;
    VkCommandBuffer *buffers = scratch_allocate(&scratch, count, sizeof *buffers);
    for (size_t i = 0; i < count; ++i) {
        buffers[i] = HANDLE(VkCommandBuffer, object_at(command_buffers, i));
    }
    VkSubmitInfo submit = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = (uint32_t)count,
        .pCommandBuffers = buffers,
    };
    VkResult status = vkQueueSubmit(HANDLE(VkQueue, queue), 1, &submit, VK_NULL_HANDLE);
    scratch_free(scratch);
    if (status != VK_SUCCESS) return status;
    for (size_t i = 0; i < count; ++i) object_hold(queue, object_at(command_buffers, i));
    return VK_SUCCESS;
}

static VkResult queue_wait_idle(void *queue) {
    VkResult status = vkQueueWaitIdle(HANDLE(VkQueue, queue));
    if (status != VK_SUCCESS) return status;
    object_release_held(queue, 1);
    return VK_SUCCESS;
}
