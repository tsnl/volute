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
    bool ray_tracing;
    uint32_t api_version;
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
    if (size && count > (SIZE_MAX - sizeof(Scratch)) / size) die("the bridge", "array too large");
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
    (*out)->api_version = application.apiVersion;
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

static bool supports_rendering_api(Object *physical) {
    if (physical->held[0]->api_version < VK_API_VERSION_1_3) return false;
    VkPhysicalDeviceProperties properties;
    vkGetPhysicalDeviceProperties(HANDLE(VkPhysicalDevice, physical), &properties);
    return properties.apiVersion >= VK_API_VERSION_1_3;
}

typedef struct {
    VkPhysicalDeviceVulkan13Features core;
    VkPhysicalDeviceBufferDeviceAddressFeatures address;
    VkPhysicalDeviceAccelerationStructureFeaturesKHR acceleration;
    VkPhysicalDeviceRayTracingPipelineFeaturesKHR rays;
} FeatureChain;

static void feature_chain(FeatureChain *chain, bool rays) {
    chain->core.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES;
    if (!rays) return;
    chain->core.pNext = &chain->address;
    chain->address.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BUFFER_DEVICE_ADDRESS_FEATURES;
    chain->address.pNext = &chain->acceleration;
    chain->acceleration.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_FEATURES_KHR;
    chain->acceleration.pNext = &chain->rays;
    chain->rays.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_TRACING_PIPELINE_FEATURES_KHR;
}

void volute_vk__get_physical_device_features2(PhysicalDeviceFeatures2 *out, void *physical) {
    *out = (PhysicalDeviceFeatures2){0};
    if (!supports_rendering_api(physical)) return;
    FeatureChain chain = {0};
    feature_chain(&chain, true);
    VkPhysicalDeviceFeatures2 features = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2,
        .pNext = &chain.core,
    };
    vkGetPhysicalDeviceFeatures2(HANDLE(VkPhysicalDevice, physical), &features);
    out->dynamic_rendering = chain.core.dynamicRendering;
    out->synchronization2 = chain.core.synchronization2;
    out->ray_tracing_pipeline = chain.address.bufferDeviceAddress && chain.acceleration.accelerationStructure &&
                                chain.rays.rayTracingPipeline;
}

void volute_vk__get_physical_device_ray_tracing_pipeline_properties_khr(
    PhysicalDeviceRayTracingPipelinePropertiesKHR *out, void *physical) {
    *out = (PhysicalDeviceRayTracingPipelinePropertiesKHR){0};
    if (!supports_rendering_api(physical)) return;
    VkPhysicalDeviceRayTracingPipelinePropertiesKHR rays = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_TRACING_PIPELINE_PROPERTIES_KHR,
    };
    VkPhysicalDeviceProperties2 properties = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2,
        .pNext = &rays,
    };
    vkGetPhysicalDeviceProperties2(HANDLE(VkPhysicalDevice, physical), &properties);
    out->shader_group_handle_size = rays.shaderGroupHandleSize;
    out->max_ray_recursion_depth = rays.maxRayRecursionDepth;
    out->max_shader_group_stride = rays.maxShaderGroupStride;
    out->shader_group_base_alignment = rays.shaderGroupBaseAlignment;
    out->shader_group_handle_alignment = rays.shaderGroupHandleAlignment;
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
    const PhysicalDeviceFeatures2 *want = &info->features;
    bool modern = want->dynamic_rendering || want->synchronization2 || want->ray_tracing_pipeline;
    FeatureChain chain = {0};
    if (modern) {
        PhysicalDeviceFeatures2 supported;
        volute_vk__get_physical_device_features2(&supported, physical_device);
        if ((want->dynamic_rendering && !supported.dynamic_rendering) ||
            (want->synchronization2 && !supported.synchronization2) ||
            (want->ray_tracing_pipeline && !supported.ray_tracing_pipeline)) return VK_ERROR_FEATURE_NOT_PRESENT;
        feature_chain(&chain, want->ray_tracing_pipeline);
        chain.core.dynamicRendering = want->dynamic_rendering;
        chain.core.synchronization2 = want->synchronization2;
        chain.address.bufferDeviceAddress = want->ray_tracing_pipeline;
        chain.acceleration.accelerationStructure = want->ray_tracing_pipeline;
        chain.rays.rayTracingPipeline = want->ray_tracing_pipeline;
    }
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
        .pNext = modern ? &chain.core : NULL,
        .queueCreateInfoCount = (uint32_t)count,
        .pQueueCreateInfos = queue_infos,
        .enabledExtensionCount = (uint32_t)info->enabled_extension_names.len,
        .ppEnabledExtensionNames = c_strings(&scratch, &info->enabled_extension_names),
    };
    VkDevice device;
    VkResult status = vkCreateDevice(HANDLE(VkPhysicalDevice, physical_device), &create, NULL, &device);
    scratch_free(scratch);
    if (status != VK_SUCCESS) return status;
    if (want->ray_tracing_pipeline &&
        (!vkGetDeviceProcAddr(device, "vkCreateRayTracingPipelinesKHR") ||
         !vkGetDeviceProcAddr(device, "vkGetRayTracingShaderGroupHandlesKHR") ||
         !vkGetDeviceProcAddr(device, "vkCmdTraceRaysKHR") ||
         !vkGetDeviceProcAddr(device, "vkCmdBuildAccelerationStructuresKHR"))) {
        vkDestroyDevice(device, NULL);
        return VK_ERROR_EXTENSION_NOT_PRESENT;
    }
    Object *object = object_new((uint64_t)(uintptr_t)device, NULL, destroy_device);
    object->ray_tracing = want->ray_tracing_pipeline;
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

static VkPipelineShaderStageCreateInfo shader_stage(Scratch **scratch, const PipelineShaderStageCreateInfo *stage) {
    return (VkPipelineShaderStageCreateInfo){
        .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
        .stage = (VkShaderStageFlagBits)stage->stage,
        .module = HANDLE(VkShaderModule, stage->module->value),
        .pName = c_string(scratch, &stage->name),
    };
}

static VkPipelineShaderStageCreateInfo *shader_stages(Scratch **scratch, const VoluteSpan *stages) {
    const PipelineShaderStageCreateInfo *given = (const PipelineShaderStageCreateInfo *)stages->data;
    VkPipelineShaderStageCreateInfo *result = scratch_allocate(scratch, stages->len, sizeof *result);
    for (size_t i = 0; i < stages->len; ++i) result[i] = shader_stage(scratch, &given[i]);
    return result;
}

static Object *pipeline_new(VkPipeline pipeline, Object *device, const VoluteHostRef *layout) {
    Object *object = child_new((uint64_t)(uintptr_t)pipeline, device, destroy_pipeline);
    object_hold(object, layout->value);
    return object;
}

static VkResult create_compute_pipeline(Object **out, void *device, const ComputePipelineCreateInfo *info) {
    Scratch *scratch = NULL;
    VkComputePipelineCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = shader_stage(&scratch, &info->stage),
        .layout = HANDLE(VkPipelineLayout, info->layout->value),
    };
    VkPipeline pipeline;
    VkResult status = vkCreateComputePipelines(HANDLE(VkDevice, device), VK_NULL_HANDLE, 1, &create, NULL, &pipeline);
    scratch_free(scratch);
    if (status == VK_SUCCESS) *out = pipeline_new(pipeline, device, info->layout);
    return status;
}

/*
 * Dynamic rendering
 */

_Static_assert(sizeof(VertexInputBindingDescription) == sizeof(VkVertexInputBindingDescription) &&
               sizeof(VertexInputAttributeDescription) == sizeof(VkVertexInputAttributeDescription) &&
               sizeof(VkFormat) == sizeof(uint32_t), "vertex inputs and formats have the Vulkan layout");

static VkResult create_graphics_pipeline(Object **out, void *device, const GraphicsPipelineCreateInfo *info) {
    Scratch *scratch = NULL;
    uint32_t count = (uint32_t)info->color_attachment_formats.len;
    VkPipelineRenderingCreateInfo rendering = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO,
        .colorAttachmentCount = count,
        .pColorAttachmentFormats = (const VkFormat *)info->color_attachment_formats.data,
        .depthAttachmentFormat = info->depth_attachment_format,
    };
    VkPipelineVertexInputStateCreateInfo input = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO,
        .vertexBindingDescriptionCount = (uint32_t)info->vertex_binding_descriptions.len,
        .pVertexBindingDescriptions = (const VkVertexInputBindingDescription *)info->vertex_binding_descriptions.data,
        .vertexAttributeDescriptionCount = (uint32_t)info->vertex_attribute_descriptions.len,
        .pVertexAttributeDescriptions = (const VkVertexInputAttributeDescription *)info->vertex_attribute_descriptions.data,
    };
    VkPipelineInputAssemblyStateCreateInfo assembly = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
        .topology = info->topology,
    };
    VkPipelineViewportStateCreateInfo viewport = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO,
        .viewportCount = 1,
        .scissorCount = 1,
    };
    VkPipelineRasterizationStateCreateInfo raster = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO,
        .polygonMode = VK_POLYGON_MODE_FILL,
        .cullMode = info->cull_mode,
        .frontFace = info->front_face,
        .lineWidth = 1.0f,
    };
    VkPipelineMultisampleStateCreateInfo samples = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO,
        .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT,
    };
    VkPipelineDepthStencilStateCreateInfo depth = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO,
        .depthTestEnable = info->depth_test_enable,
        .depthWriteEnable = info->depth_write_enable,
        .depthCompareOp = info->depth_compare_op,
    };
    VkPipelineColorBlendAttachmentState *colors = scratch_allocate(&scratch, count, sizeof *colors);
    for (uint32_t i = 0; i < count; ++i) {
        colors[i].colorWriteMask = VK_COLOR_COMPONENT_R_BIT | VK_COLOR_COMPONENT_G_BIT |
                                   VK_COLOR_COMPONENT_B_BIT | VK_COLOR_COMPONENT_A_BIT;
    }
    VkPipelineColorBlendStateCreateInfo blend = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO,
        .attachmentCount = count,
        .pAttachments = colors,
    };
    VkDynamicState states[] = { VK_DYNAMIC_STATE_VIEWPORT, VK_DYNAMIC_STATE_SCISSOR };
    VkPipelineDynamicStateCreateInfo dynamic = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO,
        .dynamicStateCount = 2,
        .pDynamicStates = states,
    };
    VkGraphicsPipelineCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO,
        .pNext = &rendering,
        .stageCount = (uint32_t)info->stages.len,
        .pStages = shader_stages(&scratch, &info->stages),
        .pVertexInputState = &input,
        .pInputAssemblyState = &assembly,
        .pViewportState = &viewport,
        .pRasterizationState = &raster,
        .pMultisampleState = &samples,
        .pDepthStencilState = &depth,
        .pColorBlendState = &blend,
        .pDynamicState = &dynamic,
        .layout = HANDLE(VkPipelineLayout, info->layout->value),
    };
    VkPipeline pipeline;
    VkResult status = vkCreateGraphicsPipelines(HANDLE(VkDevice, device), VK_NULL_HANDLE, 1, &create, NULL, &pipeline);
    scratch_free(scratch);
    if (status == VK_SUCCESS) *out = pipeline_new(pipeline, device, info->layout);
    return status;
}

static VkRenderingAttachmentInfo attachment(Object *commands, const RenderingAttachmentInfo *given) {
    object_hold(commands, given->image_view->value);
    VkRenderingAttachmentInfo result = {
        .sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO,
        .imageView = HANDLE(VkImageView, given->image_view->value),
        .imageLayout = VK_IMAGE_LAYOUT_GENERAL,
        .loadOp = given->load_op,
        .storeOp = given->store_op,
    };
    memcpy(result.clearValue.color.float32, given->clear_value, sizeof(ClearValue));
    return result;
}

static VkRect2D rectangle(Rect2D rect) {
    return (VkRect2D){ { rect.offset.x, rect.offset.y }, { rect.extent.width, rect.extent.height } };
}

void volute_vk__cmd_begin_rendering(void *commands, const RenderingInfo *info) {
    const RenderingAttachmentInfo *given = (const RenderingAttachmentInfo *)info->color_attachments.data;
    uint32_t count = (uint32_t)info->color_attachments.len;
    VkRenderingAttachmentInfo *colors = allocate(count, sizeof *colors);
    for (uint32_t i = 0; i < count; ++i) colors[i] = attachment(commands, &given[i]);
    VkRenderingInfo rendering = {
        .sType = VK_STRUCTURE_TYPE_RENDERING_INFO,
        .renderArea = rectangle(info->render_area),
        .layerCount = info->layer_count,
        .colorAttachmentCount = count,
        .pColorAttachments = colors,
    };
    VkRenderingAttachmentInfo depth;
    if (info->depth_attachment.tag == VOLUTE_SOME) {
        depth = attachment(commands, &info->depth_attachment.value);
        rendering.pDepthAttachment = &depth;
    }
    vkCmdBeginRendering(HANDLE(VkCommandBuffer, commands), &rendering);
    free(colors);
}

void volute_vk__cmd_set_viewport(void *commands, const Viewport *v) {
    VkViewport viewport = { v->x, v->y, v->width, v->height, v->min_depth, v->max_depth };
    vkCmdSetViewport(HANDLE(VkCommandBuffer, commands), 0, 1, &viewport);
}

void volute_vk__cmd_set_scissor(void *commands, const Rect2D *area) {
    VkRect2D scissor = rectangle(*area);
    vkCmdSetScissor(HANDLE(VkCommandBuffer, commands), 0, 1, &scissor);
}

void volute_vk__cmd_bind_vertex_buffer(void *commands, uint32_t binding, void *buffer, uint64_t offset) {
    VkBuffer handle = HANDLE(VkBuffer, buffer);
    vkCmdBindVertexBuffers(HANDLE(VkCommandBuffer, commands), binding, 1, &handle, &offset);
    object_hold(commands, buffer);
}

void volute_vk__cmd_bind_index_buffer(void *commands, void *buffer, uint64_t offset, const uint32_t *type) {
    vkCmdBindIndexBuffer(HANDLE(VkCommandBuffer, commands), HANDLE(VkBuffer, buffer), offset, *type);
    object_hold(commands, buffer);
}

/*
 * Ray tracing
 */

static VkResult create_ray_tracing_pipeline_khr(Object **out, void *device, const RayTracingPipelineCreateInfoKHR *info) {
    if (!((Object *)device)->ray_tracing) return VK_ERROR_FEATURE_NOT_PRESENT;
    Scratch *scratch = NULL;
    const RayTracingShaderGroupCreateInfoKHR *given = (const RayTracingShaderGroupCreateInfoKHR *)info->groups.data;
    VkRayTracingShaderGroupCreateInfoKHR *groups = scratch_allocate(&scratch, info->groups.len, sizeof *groups);
    for (size_t i = 0; i < info->groups.len; ++i) {
        groups[i] = (VkRayTracingShaderGroupCreateInfoKHR){
            .sType = VK_STRUCTURE_TYPE_RAY_TRACING_SHADER_GROUP_CREATE_INFO_KHR,
            .type = given[i].group_type,
            .generalShader = given[i].general_shader,
            .closestHitShader = given[i].closest_hit_shader,
            .anyHitShader = given[i].any_hit_shader,
            .intersectionShader = given[i].intersection_shader,
        };
    }
    VkRayTracingPipelineCreateInfoKHR create = {
        .sType = VK_STRUCTURE_TYPE_RAY_TRACING_PIPELINE_CREATE_INFO_KHR,
        .stageCount = (uint32_t)info->stages.len,
        .pStages = shader_stages(&scratch, &info->stages),
        .groupCount = (uint32_t)info->groups.len,
        .pGroups = groups,
        .maxPipelineRayRecursionDepth = info->max_pipeline_ray_recursion_depth,
        .layout = HANDLE(VkPipelineLayout, info->layout->value),
    };
    VkPipeline pipeline;
    VkResult status = vkCreateRayTracingPipelinesKHR(HANDLE(VkDevice, device), VK_NULL_HANDLE, VK_NULL_HANDLE,
                                                     1, &create, NULL, &pipeline);
    scratch_free(scratch);
    if (status == VK_SUCCESS) *out = pipeline_new(pipeline, device, info->layout);
    return status;
}

static VkResult get_ray_tracing_shader_group_handles_khr(VoluteSpan *out, void *device, void *pipeline,
                                                         uint32_t first, uint32_t count) {
    Object *gpu = device;
    if (!gpu->ray_tracing) return VK_ERROR_FEATURE_NOT_PRESENT;
    PhysicalDeviceRayTracingPipelinePropertiesKHR properties;
    volute_vk__get_physical_device_ray_tracing_pipeline_properties_khr(&properties, gpu->held[0]);
    size_t size = (size_t)count * properties.shader_group_handle_size;
    void *bytes = allocate(size, 1);
    VkResult status = vkGetRayTracingShaderGroupHandlesKHR(HANDLE(VkDevice, device), HANDLE(VkPipeline, pipeline),
                                                          first, count, size, bytes);
    if (status == VK_SUCCESS) {
        void *data = volute_alloc_span(out, size, 1, "Span(u8)");
        if (size) memcpy(data, bytes, size);
    }
    free(bytes);
    return status;
}

uint64_t volute_vk__get_buffer_device_address(void *device, void *buffer) {
    if (!((Object *)device)->ray_tracing) return 0;
    VkBufferDeviceAddressInfo info = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO,
        .buffer = HANDLE(VkBuffer, buffer),
    };
    return vkGetBufferDeviceAddress(HANDLE(VkDevice, device), &info);
}

static VkStridedDeviceAddressRegionKHR shader_table(Object *commands, const StridedDeviceAddressRegionKHR *table) {
    if (!table->size) return (VkStridedDeviceAddressRegionKHR){0};
    Object *buffer = table->buffer->value;
    if (table->offset > buffer->size || table->size > buffer->size - table->offset)
        die("vkCmdTraceRaysKHR", "shader table exceeds its buffer");
    object_hold(commands, buffer);
    VkDeviceAddress address = volute_vk__get_buffer_device_address(buffer->device, buffer);
    return (VkStridedDeviceAddressRegionKHR){ address + table->offset, table->stride, table->size };
}

void volute_vk__cmd_trace_rays_khr(void *commands, const StridedDeviceAddressRegionKHR *raygen,
                                  const StridedDeviceAddressRegionKHR *miss, const StridedDeviceAddressRegionKHR *hit,
                                  const StridedDeviceAddressRegionKHR *callable, uint32_t width, uint32_t height, uint32_t depth) {
    VkStridedDeviceAddressRegionKHR r = shader_table(commands, raygen);
    VkStridedDeviceAddressRegionKHR m = shader_table(commands, miss);
    VkStridedDeviceAddressRegionKHR h = shader_table(commands, hit);
    VkStridedDeviceAddressRegionKHR c = shader_table(commands, callable);
    vkCmdTraceRaysKHR(HANDLE(VkCommandBuffer, commands), &r, &m, &h, &c, width, height, depth);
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

static VkDescriptorBufferInfo *buffer_descriptors(Scratch **scratch, Object *set, VoluteSpan values) {
    const DescriptorBufferInfo *buffers = (const DescriptorBufferInfo *)values.data;
    VkDescriptorBufferInfo *result = scratch_allocate(scratch, values.len, sizeof *result);
    for (size_t i = 0; i < values.len; ++i) {
        result[i] = (VkDescriptorBufferInfo){
            .buffer = HANDLE(VkBuffer, buffers[i].buffer->value),
            .offset = buffers[i].offset,
            .range = buffers[i].range,
        };
        object_hold(set, buffers[i].buffer->value);
    }
    return result;
}

static VkDescriptorImageInfo *image_descriptors(Scratch **scratch, Object *set, VoluteSpan values) {
    const DescriptorImageInfo *images = (const DescriptorImageInfo *)values.data;
    VkDescriptorImageInfo *result = scratch_allocate(scratch, values.len, sizeof *result);
    for (size_t i = 0; i < values.len; ++i) {
        const VoluteHostRef *sampler = images[i].sampler;
        result[i] = (VkDescriptorImageInfo){
            .imageView = HANDLE(VkImageView, images[i].image_view->value),
            .imageLayout = VK_IMAGE_LAYOUT_GENERAL,
            .sampler = sampler ? HANDLE(VkSampler, sampler->value) : VK_NULL_HANDLE,
        };
        object_hold(set, images[i].image_view->value);
        if (sampler) object_hold(set, sampler->value);
    }
    return result;
}

static VkWriteDescriptorSetAccelerationStructureKHR *scene_descriptors(Scratch **scratch, Object *set,
                                                                      VoluteSpan values) {
    VkAccelerationStructureKHR *handles = scratch_allocate(scratch, values.len, sizeof *handles);
    for (size_t i = 0; i < values.len; ++i) {
        Object *scene = object_at(&values, i);
        handles[i] = HANDLE(VkAccelerationStructureKHR, scene);
        object_hold(set, scene);
    }
    VkWriteDescriptorSetAccelerationStructureKHR *result = scratch_allocate(scratch, 1, sizeof *result);
    result->sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET_ACCELERATION_STRUCTURE_KHR;
    result->accelerationStructureCount = (uint32_t)values.len;
    result->pAccelerationStructures = handles;
    return result;
}

void volute_vk__update_descriptor_sets(void *device, const VoluteSpan *writes) {
    Scratch *scratch = NULL;
    const WriteDescriptorSet *given = (const WriteDescriptorSet *)writes->data;
    VkWriteDescriptorSet *vk_writes = scratch_allocate(&scratch, writes->len, sizeof *vk_writes);
    for (size_t i = 0; i < writes->len; ++i) {
        Object *set = given[i].dst_set->value;
        VoluteSpan values = given[i].data.values;
        vk_writes[i] = (VkWriteDescriptorSet){
            .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
            .dstSet = HANDLE(VkDescriptorSet, set),
            .dstBinding = given[i].dst_binding,
            .dstArrayElement = given[i].dst_array_element,
            .descriptorCount = (uint32_t)values.len,
            .descriptorType = (VkDescriptorType)given[i].descriptor_type,
        };
        switch (given[i].data.tag) {
        case DESCRIPTOR_BUFFERS: vk_writes[i].pBufferInfo = buffer_descriptors(&scratch, set, values); break;
        case DESCRIPTOR_IMAGES: vk_writes[i].pImageInfo = image_descriptors(&scratch, set, values); break;
        case DESCRIPTOR_SCENES: vk_writes[i].pNext = scene_descriptors(&scratch, set, values); break;
        }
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
    (*out)->size = info->size;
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
    VkMemoryAllocateFlagsInfo flags = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_FLAGS_INFO,
        .flags = VK_MEMORY_ALLOCATE_DEVICE_ADDRESS_BIT,
    };
    VkMemoryAllocateInfo allocate_info = {
        .pNext = ((Object *)device)->ray_tracing ? &flags : NULL,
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
static VkResult map(void **address, void *device, Object *memory, uint64_t offset, size_t count, size_t size) {
    if (!memory->is_mappable || offset > memory->size || count > (memory->size - offset) / size)
        return VK_ERROR_MEMORY_MAP_FAILED;
    return vkMapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory), offset, count * size, 0, address);
}

static VkResult write_memory(void *device, void *memory, uint64_t offset, const VoluteSpan *values, size_t size) {
    if (!values->len) return VK_SUCCESS;
    void *address;
    VkResult status = map(&address, device, memory, offset, values->len, size);
    if (status != VK_SUCCESS) return status;
    memcpy(address, values->data, values->len * size);
    vkUnmapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory));
    return VK_SUCCESS;
}

static VkResult read_memory(VoluteSpan *out, void *device, void *memory, uint64_t offset, size_t count, size_t size) {
    if (!count) {
        *out = (VoluteSpan){0};
        return VK_SUCCESS;
    }
    void *address;
    VkResult status = map(&address, device, memory, offset, count, size);
    if (status != VK_SUCCESS) return status;
    void *values = volute_alloc_span(out, count, size, size == 1 ? "Span(u8)" : "Span(f32)");
    memcpy(values, address, count * size);
    vkUnmapMemory(HANDLE(VkDevice, device), HANDLE(VkDeviceMemory, memory));
    return VK_SUCCESS;
}

static VkResult write_memory_f32(void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    return write_memory(device, memory, offset, values, sizeof(float));
}

static VkResult read_memory_f32(VoluteSpan *out, void *device, void *memory, uint64_t offset, size_t count) {
    return read_memory(out, device, memory, offset, count, sizeof(float));
}

static VkResult write_memory_bytes(void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    return write_memory(device, memory, offset, values, 1);
}

static VkResult read_memory_bytes(VoluteSpan *out, void *device, void *memory, uint64_t offset, size_t count) {
    return read_memory(out, device, memory, offset, count, 1);
}

/*
 * Acceleration structures
 */

static VkResult build_buffer(Object **out, Object *device, uint64_t size, VkBufferUsageFlags usage, bool host) {
    BufferCreateInfo create = { size, usage | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT };
    Object *buffer;
    VkResult status = create_buffer(&buffer, device, &create);
    if (status != VK_SUCCESS) return status;
    MemoryRequirements requirements;
    volute_vk__get_buffer_memory_requirements(&requirements, device, buffer);
    VkPhysicalDeviceMemoryProperties properties;
    vkGetPhysicalDeviceMemoryProperties(HANDLE(VkPhysicalDevice, device->held[0]), &properties);
    VkMemoryPropertyFlags flags = host ? VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT
                                       : VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
    for (uint32_t i = 0; i < properties.memoryTypeCount; ++i) {
        if (!(requirements.memory_type_bits & (1u << i))) continue;
        if ((properties.memoryTypes[i].propertyFlags & flags) != flags) continue;
        MemoryAllocateInfo info = { requirements.size, i };
        Object *memory;
        status = allocate_memory(&memory, device, &info);
        if (status == VK_SUCCESS) {
            status = bind_buffer_memory(device, buffer, memory, 0);
            object_release(memory);
        }
        if (status == VK_SUCCESS) *out = buffer;
        else object_release(buffer);
        return status;
    }
    object_release(buffer);
    return VK_ERROR_FEATURE_NOT_PRESENT;
}

static void destroy_structure(Object *structure) {
    vkDestroyAccelerationStructureKHR(DEVICE(structure), HANDLE(VkAccelerationStructureKHR, structure), NULL);
}

static VkResult build_structure(Object **out, Object *commands, VkAccelerationStructureTypeKHR type,
                                const VkAccelerationStructureGeometryKHR *geometry, uint32_t count) {
    Object *device = commands->device;
    VkAccelerationStructureBuildGeometryInfoKHR build = {
        .sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_BUILD_GEOMETRY_INFO_KHR,
        .type = type,
        .mode = VK_BUILD_ACCELERATION_STRUCTURE_MODE_BUILD_KHR,
        .geometryCount = 1,
        .pGeometries = geometry,
    };
    VkAccelerationStructureBuildSizesInfoKHR sizes = {
        .sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_BUILD_SIZES_INFO_KHR,
    };
    vkGetAccelerationStructureBuildSizesKHR(DEVICE(commands), VK_ACCELERATION_STRUCTURE_BUILD_TYPE_DEVICE_KHR,
                                            &build, &count, &sizes);
    Object *storage;
    VkResult status = build_buffer(&storage, device, sizes.accelerationStructureSize,
                                   VK_BUFFER_USAGE_ACCELERATION_STRUCTURE_STORAGE_BIT_KHR, false);
    if (status != VK_SUCCESS) return status;
    VkAccelerationStructureCreateInfoKHR create = {
        .sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_CREATE_INFO_KHR,
        .buffer = HANDLE(VkBuffer, storage),
        .size = sizes.accelerationStructureSize,
        .type = type,
    };
    VkAccelerationStructureKHR handle;
    status = vkCreateAccelerationStructureKHR(DEVICE(commands), &create, NULL, &handle);
    if (status != VK_SUCCESS) {
        object_release(storage);
        return status;
    }
    Object *structure = child_new((uint64_t)(uintptr_t)handle, device, destroy_structure);
    object_hold(structure, storage);
    object_release(storage);
    if (sizes.buildScratchSize) {
        VkPhysicalDeviceAccelerationStructurePropertiesKHR limits = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_PROPERTIES_KHR,
        };
        VkPhysicalDeviceProperties2 properties = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2,
            .pNext = &limits,
        };
        vkGetPhysicalDeviceProperties2(HANDLE(VkPhysicalDevice, device->held[0]), &properties);
        uint64_t mask = limits.minAccelerationStructureScratchOffsetAlignment - 1;
        Object *scratch;
        status = build_buffer(&scratch, device, sizes.buildScratchSize + mask, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, false);
        if (status != VK_SUCCESS) {
            object_release(structure);
            return status;
        }
        build.scratchData.deviceAddress = (volute_vk__get_buffer_device_address(device, scratch) + mask) & ~mask;
        object_hold(commands, scratch);
        object_release(scratch);
    }
    build.dstAccelerationStructure = handle;
    VkAccelerationStructureBuildRangeInfoKHR range = { .primitiveCount = count };
    const VkAccelerationStructureBuildRangeInfoKHR *ranges = &range;
    vkCmdBuildAccelerationStructuresKHR(HANDLE(VkCommandBuffer, commands), 1, &build, &ranges);
    object_hold(commands, structure);
    *out = structure;
    return VK_SUCCESS;
}

static VkResult cmd_build_triangles_khr(Object **out, void *command_buffer, void *vertices, uint32_t vertex_count) {
    Object *commands = command_buffer;
    if (!commands->device->ray_tracing) return VK_ERROR_FEATURE_NOT_PRESENT;
    if (!vertex_count || vertex_count % 3 || vertex_count > ((Object *)vertices)->size / (3 * sizeof(float)))
        return VK_ERROR_UNKNOWN;
    VkAccelerationStructureGeometryKHR geometry = {
        .sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_KHR,
        .geometryType = VK_GEOMETRY_TYPE_TRIANGLES_KHR,
        .geometry.triangles = {
            .sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_TRIANGLES_DATA_KHR,
            .vertexFormat = VK_FORMAT_R32G32B32_SFLOAT,
            .vertexData.deviceAddress = volute_vk__get_buffer_device_address(commands->device, vertices),
            .vertexStride = 3 * sizeof(float),
            .maxVertex = vertex_count - 1,
            .indexType = VK_INDEX_TYPE_NONE_KHR,
        },
    };
    VkResult status = build_structure(out, commands, VK_ACCELERATION_STRUCTURE_TYPE_BOTTOM_LEVEL_KHR,
                                      &geometry, vertex_count / 3);
    if (status == VK_SUCCESS) object_hold(commands, vertices);
    return status;
}

static VkResult cmd_build_instances_khr(Object **out, void *command_buffer, const VoluteSpan *instances) {
    Object *commands = command_buffer;
    Object *device = commands->device;
    if (!device->ray_tracing) return VK_ERROR_FEATURE_NOT_PRESENT;
    if (!instances->len || instances->len > UINT32_MAX) return VK_ERROR_UNKNOWN;
    size_t size = instances->len * sizeof(VkAccelerationStructureInstanceKHR);
    Object *input;
    VkResult status = build_buffer(&input, device, size,
                                   VK_BUFFER_USAGE_ACCELERATION_STRUCTURE_BUILD_INPUT_READ_ONLY_BIT_KHR, true);
    if (status != VK_SUCCESS) return status;
    Object *memory = input->held[1];
    void *address;
    status = map(&address, device, memory, 0, size, 1);
    if (status != VK_SUCCESS) {
        object_release(input);
        return status;
    }
    const AccelerationStructureInstanceKHR *source = (const AccelerationStructureInstanceKHR *)instances->data;
    VkAccelerationStructureInstanceKHR *written = address;
    for (size_t i = 0; i < instances->len; ++i) {
        VkAccelerationStructureDeviceAddressInfoKHR info = {
            .sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_DEVICE_ADDRESS_INFO_KHR,
            .accelerationStructure = HANDLE(VkAccelerationStructureKHR, source[i].geometry->value),
        };
        written[i] = (VkAccelerationStructureInstanceKHR){
            .instanceCustomIndex = source[i].instance_custom_index,
            .mask = source[i].mask,
            .instanceShaderBindingTableRecordOffset = source[i].instance_shader_binding_table_record_offset,
            .accelerationStructureReference = vkGetAccelerationStructureDeviceAddressKHR(DEVICE(commands), &info),
        };
        memcpy(&written[i].transform, source[i].transform, sizeof(TransformMatrixKHR));
    }
    vkUnmapMemory(DEVICE(commands), HANDLE(VkDeviceMemory, memory));
    VkAccelerationStructureGeometryKHR geometry = {
        .sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_KHR,
        .geometryType = VK_GEOMETRY_TYPE_INSTANCES_KHR,
        .geometry.instances = {
            .sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_INSTANCES_DATA_KHR,
            .data.deviceAddress = volute_vk__get_buffer_device_address(device, input),
        },
    };
    status = build_structure(out, commands, VK_ACCELERATION_STRUCTURE_TYPE_TOP_LEVEL_KHR,
                             &geometry, (uint32_t)instances->len);
    if (status == VK_SUCCESS) {
        object_hold(commands, input);
        for (size_t i = 0; i < instances->len; ++i) object_hold(*out, source[i].geometry->value);
    }
    object_release(input);
    return status;
}

/*
 * Images
 */

static void destroy_image(Object *image) {
    vkDestroyImage(DEVICE(image), HANDLE(VkImage, image), NULL);
}

static VkResult create_image(Object **out, void *device, const ImageCreateInfo *info) {
    VkImageCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .imageType = info->image_type,
        .format = info->format,
        .extent = { info->extent.width, info->extent.height, info->extent.depth },
        .mipLevels = info->mip_levels,
        .arrayLayers = info->array_layers,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = info->usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    VkImage image;
    VkResult status = vkCreateImage(HANDLE(VkDevice, device), &create, NULL, &image);
    if (status == VK_SUCCESS) *out = child_new((uint64_t)(uintptr_t)image, device, destroy_image);
    return status;
}

void volute_vk__get_image_memory_requirements(MemoryRequirements *out, void *device, void *image) {
    VkMemoryRequirements requirements;
    vkGetImageMemoryRequirements(HANDLE(VkDevice, device), HANDLE(VkImage, image), &requirements);
    *out = (MemoryRequirements){ requirements.size, requirements.alignment, requirements.memoryTypeBits };
}

static VkResult bind_image_memory(void *device, void *image, void *memory, uint64_t offset) {
    VkResult status = vkBindImageMemory(HANDLE(VkDevice, device), HANDLE(VkImage, image),
                                        HANDLE(VkDeviceMemory, memory), offset);
    if (status == VK_SUCCESS) object_hold(image, memory);
    return status;
}

static void destroy_image_view(Object *view) {
    vkDestroyImageView(DEVICE(view), HANDLE(VkImageView, view), NULL);
}

static VkImageSubresourceRange subresources(ImageSubresourceRange range) {
    return (VkImageSubresourceRange){
        range.aspect_mask, range.base_mip_level, range.level_count, range.base_array_layer, range.layer_count,
    };
}

static VkResult create_image_view(Object **out, void *device, const ImageViewCreateInfo *info) {
    VkImageViewCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
        .image = HANDLE(VkImage, info->image->value),
        .viewType = info->view_type,
        .format = info->format,
        .subresourceRange = subresources(info->subresource_range),
    };
    VkImageView view;
    VkResult status = vkCreateImageView(HANDLE(VkDevice, device), &create, NULL, &view);
    if (status != VK_SUCCESS) return status;
    *out = child_new((uint64_t)(uintptr_t)view, device, destroy_image_view);
    object_hold(*out, info->image->value);
    return VK_SUCCESS;
}

static void destroy_sampler(Object *sampler) {
    vkDestroySampler(DEVICE(sampler), HANDLE(VkSampler, sampler), NULL);
}

static VkResult create_sampler(Object **out, void *device, const SamplerCreateInfo *info) {
    VkSamplerCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO,
        .magFilter = info->mag_filter,
        .minFilter = info->min_filter,
        .addressModeU = info->address_mode_u,
        .addressModeV = info->address_mode_v,
        .addressModeW = info->address_mode_w,
        .maxLod = VK_LOD_CLAMP_NONE,
    };
    VkSampler sampler;
    VkResult status = vkCreateSampler(HANDLE(VkDevice, device), &create, NULL, &sampler);
    if (status == VK_SUCCESS) *out = child_new((uint64_t)(uintptr_t)sampler, device, destroy_sampler);
    return status;
}

/*
 * Synchronization and copies
 */

void volute_vk__cmd_pipeline_barrier2(void *commands, const DependencyInfo *info) {
    Scratch *scratch = NULL;
    const MemoryBarrier2 *memory = (const MemoryBarrier2 *)info->memory_barriers.data;
    const BufferMemoryBarrier2 *buffers = (const BufferMemoryBarrier2 *)info->buffer_memory_barriers.data;
    const ImageMemoryBarrier2 *images = (const ImageMemoryBarrier2 *)info->image_memory_barriers.data;
    VkMemoryBarrier2 *global = scratch_allocate(&scratch, info->memory_barriers.len, sizeof *global);
    VkBufferMemoryBarrier2 *buffer = scratch_allocate(&scratch, info->buffer_memory_barriers.len, sizeof *buffer);
    VkImageMemoryBarrier2 *image = scratch_allocate(&scratch, info->image_memory_barriers.len, sizeof *image);
    for (size_t i = 0; i < info->memory_barriers.len; ++i) {
        global[i] = (VkMemoryBarrier2){
            .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2,
            .srcStageMask = memory[i].src_stage_mask,
            .srcAccessMask = memory[i].src_access_mask,
            .dstStageMask = memory[i].dst_stage_mask,
            .dstAccessMask = memory[i].dst_access_mask,
        };
    }
    for (size_t i = 0; i < info->buffer_memory_barriers.len; ++i) {
        buffer[i] = (VkBufferMemoryBarrier2){
            .sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER_2,
            .srcStageMask = buffers[i].src_stage_mask,
            .srcAccessMask = buffers[i].src_access_mask,
            .dstStageMask = buffers[i].dst_stage_mask,
            .dstAccessMask = buffers[i].dst_access_mask,
            .srcQueueFamilyIndex = buffers[i].src_queue_family_index,
            .dstQueueFamilyIndex = buffers[i].dst_queue_family_index,
            .buffer = HANDLE(VkBuffer, buffers[i].buffer->value),
            .offset = buffers[i].offset,
            .size = buffers[i].size,
        };
        object_hold(commands, buffers[i].buffer->value);
    }
    for (size_t i = 0; i < info->image_memory_barriers.len; ++i) {
        image[i] = (VkImageMemoryBarrier2){
            .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2,
            .srcStageMask = images[i].src_stage_mask,
            .srcAccessMask = images[i].src_access_mask,
            .dstStageMask = images[i].dst_stage_mask,
            .dstAccessMask = images[i].dst_access_mask,
            .oldLayout = images[i].old_layout,
            .newLayout = VK_IMAGE_LAYOUT_GENERAL,
            .srcQueueFamilyIndex = images[i].src_queue_family_index,
            .dstQueueFamilyIndex = images[i].dst_queue_family_index,
            .image = HANDLE(VkImage, images[i].image->value),
            .subresourceRange = subresources(images[i].subresource_range),
        };
        object_hold(commands, images[i].image->value);
    }
    VkDependencyInfo dependency = {
        .sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO,
        .memoryBarrierCount = (uint32_t)info->memory_barriers.len,
        .pMemoryBarriers = global,
        .bufferMemoryBarrierCount = (uint32_t)info->buffer_memory_barriers.len,
        .pBufferMemoryBarriers = buffer,
        .imageMemoryBarrierCount = (uint32_t)info->image_memory_barriers.len,
        .pImageMemoryBarriers = image,
    };
    vkCmdPipelineBarrier2(HANDLE(VkCommandBuffer, commands), &dependency);
    scratch_free(scratch);
}

_Static_assert(sizeof(BufferImageCopy) == sizeof(VkBufferImageCopy) && sizeof(ImageCopy) == sizeof(VkImageCopy),
               "copy regions have the Vulkan layout");

void volute_vk__cmd_copy_buffer_to_image(void *commands, void *src, void *dst, const VoluteSpan *regions) {
    vkCmdCopyBufferToImage(HANDLE(VkCommandBuffer, commands), HANDLE(VkBuffer, src), HANDLE(VkImage, dst),
                           VK_IMAGE_LAYOUT_GENERAL, (uint32_t)regions->len, (const VkBufferImageCopy *)regions->data);
    object_hold(commands, src);
    object_hold(commands, dst);
}

void volute_vk__cmd_copy_image_to_buffer(void *commands, void *src, void *dst, const VoluteSpan *regions) {
    vkCmdCopyImageToBuffer(HANDLE(VkCommandBuffer, commands), HANDLE(VkImage, src), VK_IMAGE_LAYOUT_GENERAL,
                           HANDLE(VkBuffer, dst), (uint32_t)regions->len, (const VkBufferImageCopy *)regions->data);
    object_hold(commands, src);
    object_hold(commands, dst);
}

void volute_vk__cmd_copy_image(void *commands, void *src, void *dst, const VoluteSpan *regions) {
    vkCmdCopyImage(HANDLE(VkCommandBuffer, commands), HANDLE(VkImage, src), VK_IMAGE_LAYOUT_GENERAL,
                   HANDLE(VkImage, dst), VK_IMAGE_LAYOUT_GENERAL, (uint32_t)regions->len,
                   (const VkImageCopy *)regions->data);
    object_hold(commands, src);
    object_hold(commands, dst);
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
