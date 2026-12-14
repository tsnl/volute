#include "bridge.h"

/*
 * Features and limits
 */

void rendering_features(Object *device, const VkDeviceCreateInfo *info) {
    bool acceleration = false;
    bool rays = false;
    for (const VkBaseInStructure *link = info->pNext; link; link = link->pNext) {
        if (link->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BUFFER_DEVICE_ADDRESS_FEATURES)
            device->buffer_device_address = ((const VkPhysicalDeviceBufferDeviceAddressFeatures *)link)->bufferDeviceAddress;
        if (link->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_FEATURES_KHR)
            acceleration = ((const VkPhysicalDeviceAccelerationStructureFeaturesKHR *)link)->accelerationStructure;
        if (link->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_TRACING_PIPELINE_FEATURES_KHR)
            rays = ((const VkPhysicalDeviceRayTracingPipelineFeaturesKHR *)link)->rayTracingPipeline;
    }
    VkDevice gpu = HANDLE(VkDevice, device);
    device->ray_tracing = device->buffer_device_address && acceleration && rays &&
        vkGetDeviceProcAddr(gpu, "vkCreateRayTracingPipelinesKHR") &&
        vkGetDeviceProcAddr(gpu, "vkCmdBuildAccelerationStructuresKHR") &&
        vkGetDeviceProcAddr(gpu, "vkCmdTraceRaysKHR");
}

typedef struct {
    bool dynamic_rendering;
    bool synchronization2;
    bool ray_tracing_pipeline;
} PhysicalDeviceFeatures2;

typedef struct {
    uint32_t shader_group_handle_size;
    uint32_t max_ray_recursion_depth;
    uint32_t max_shader_group_stride;
    uint32_t shader_group_base_alignment;
    uint32_t shader_group_handle_alignment;
} PhysicalDeviceRayTracingPipelinePropertiesKHR;

static bool supports_rendering_api(Object *physical) {
    if (physical->held[0]->api_version < VK_API_VERSION_1_3) return false;
    VkPhysicalDeviceProperties properties;
    vkGetPhysicalDeviceProperties(HANDLE(VkPhysicalDevice, physical), &properties);
    return properties.apiVersion >= VK_API_VERSION_1_3;
}

void volute_vk__get_physical_device_features2(PhysicalDeviceFeatures2 *out, void *physical) {
    *out = (PhysicalDeviceFeatures2){0};
    if (!supports_rendering_api(physical)) return;
    VkPhysicalDeviceRayTracingPipelineFeaturesKHR rays = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_TRACING_PIPELINE_FEATURES_KHR,
    };
    VkPhysicalDeviceAccelerationStructureFeaturesKHR acceleration = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_FEATURES_KHR,
        .pNext = &rays,
    };
    VkPhysicalDeviceBufferDeviceAddressFeatures address = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BUFFER_DEVICE_ADDRESS_FEATURES,
        .pNext = &acceleration,
    };
    VkPhysicalDeviceVulkan13Features core = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES,
        .pNext = &address,
    };
    VkPhysicalDeviceFeatures2 features = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2,
        .pNext = &core,
    };
    vkGetPhysicalDeviceFeatures2(HANDLE(VkPhysicalDevice, physical), &features);
    out->dynamic_rendering = core.dynamicRendering;
    out->synchronization2 = core.synchronization2;
    out->ray_tracing_pipeline = address.bufferDeviceAddress && acceleration.accelerationStructure &&
                                rays.rayTracingPipeline;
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

/*
 * Shader binding tables
 */

void volute_vk__get_ray_tracing_shader_group_handles_khr(MadeSpan *out, void *device, void *pipeline,
                                                         uint32_t first, uint32_t count) {
    Object *gpu = device;
    if (!gpu->ray_tracing || !vkGetRayTracingShaderGroupHandlesKHR) {
        span_result(out, VK_ERROR_FEATURE_NOT_PRESENT);
        return;
    }
    PhysicalDeviceRayTracingPipelinePropertiesKHR properties;
    volute_vk__get_physical_device_ray_tracing_pipeline_properties_khr(&properties, gpu->held[0]);
    size_t size = (size_t)count * properties.shader_group_handle_size;
    Call call = {0};
    void *bytes = call_allocate(&call, size, 1);
    VkResult result = vkGetRayTracingShaderGroupHandlesKHR(HANDLE(VkDevice, device), HANDLE(VkPipeline, pipeline),
                                                          first, count, size, bytes);
    if (span_result(out, result)) {
        void *data = volute_alloc_span(&out->ok.value, size, 1, "Span(u8)");
        if (size) memcpy(data, bytes, size);
    }
    call_end(&call);
}

uint64_t volute_vk__get_buffer_device_address(void *device, void *buffer) {
    if (!((Object *)device)->buffer_device_address || !vkGetBufferDeviceAddress) return 0;
    VkBufferDeviceAddressInfo info = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO,
        .buffer = HANDLE(VkBuffer, buffer),
    };
    return vkGetBufferDeviceAddress(HANDLE(VkDevice, device), &info);
}

VkDeviceAddress shader_address(Call *call, DeviceAddress address, uint64_t size) {
    Object *buffer = note(call, address.buffer->value);
    if (address.offset > buffer->size || size > buffer->size - address.offset)
        die("vkCmdTraceRaysKHR", "shader table exceeds its buffer");
    return volute_vk__get_buffer_device_address(buffer->device, buffer) + address.offset;
}

/*
 * Acceleration structures
 */

typedef struct {
    float transform[12];
    uint32_t instance_custom_index;
    uint32_t mask;
    uint32_t instance_shader_binding_table_record_offset;
    const VoluteHostRef *geometry;
} AccelerationStructureInstanceKHR;

static void handle_result(MadeHandle *out, VkResult result, Object *object) {
    if (result == VK_SUCCESS) {
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    } else {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
}

static void destroy_storage(Object *buffer) {
    vkDestroyBuffer(DEVICE(buffer), HANDLE(VkBuffer, buffer), NULL);
}

static void free_storage(Object *memory) {
    vkFreeMemory(DEVICE(memory), HANDLE(VkDeviceMemory, memory), NULL);
}

static Object *child(void *handle, Object *device, void (*destroy)(Object *)) {
    Object *object = object_new(handle, device, destroy);
    object_hold(object, device);
    return object;
}

static VkResult build_buffer(Object **out, Object *device, uint64_t size, VkBufferUsageFlags usage,
                             VkDeviceMemory *host_memory) {
    VkBufferCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = size,
        .usage = usage | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT,
    };
    VkDevice gpu = HANDLE(VkDevice, device);
    VkBuffer handle;
    VkResult status = vkCreateBuffer(gpu, &create, NULL, &handle);
    if (status != VK_SUCCESS) return status;
    Object *buffer = child(handle, device, destroy_storage);
    buffer->size = size;
    VkMemoryRequirements requirements;
    vkGetBufferMemoryRequirements(gpu, handle, &requirements);
    VkPhysicalDeviceMemoryProperties properties;
    vkGetPhysicalDeviceMemoryProperties(HANDLE(VkPhysicalDevice, device->held[0]), &properties);
    VkMemoryPropertyFlags flags = host_memory ? VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT
                                       : VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
    for (uint32_t i = 0; i < properties.memoryTypeCount; ++i) {
        if (!(requirements.memoryTypeBits & (1u << i))) continue;
        if ((properties.memoryTypes[i].propertyFlags & flags) != flags) continue;
        VkMemoryAllocateFlagsInfo address = {
            .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_FLAGS_INFO,
            .flags = VK_MEMORY_ALLOCATE_DEVICE_ADDRESS_BIT,
        };
        VkMemoryAllocateInfo info = {
            .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
            .pNext = &address,
            .allocationSize = requirements.size,
            .memoryTypeIndex = i,
        };
        VkDeviceMemory allocation;
        status = vkAllocateMemory(gpu, &info, NULL, &allocation);
        if (status == VK_SUCCESS) {
            Object *memory = child(allocation, device, free_storage);
            status = vkBindBufferMemory(gpu, handle, allocation, 0);
            if (host_memory) *host_memory = allocation;
            object_hold(buffer, memory);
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
                                   VK_BUFFER_USAGE_ACCELERATION_STRUCTURE_STORAGE_BIT_KHR, NULL);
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
    Object *structure = child(handle, device, destroy_structure);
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
        status = build_buffer(&scratch, device, sizes.buildScratchSize + mask, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, NULL);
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
    if (!commands->device->ray_tracing || !vkCmdBuildAccelerationStructuresKHR) return VK_ERROR_FEATURE_NOT_PRESENT;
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
    if (!device->ray_tracing || !vkCmdBuildAccelerationStructuresKHR) return VK_ERROR_FEATURE_NOT_PRESENT;
    if (!instances->len || instances->len > UINT32_MAX) return VK_ERROR_UNKNOWN;
    const AccelerationStructureInstanceKHR *source = (const AccelerationStructureInstanceKHR *)instances->data;
    for (size_t i = 0; i < instances->len; ++i) {
        if (source[i].instance_custom_index >= (1u << 24) || source[i].mask > 255 ||
            source[i].instance_shader_binding_table_record_offset >= (1u << 24)) return VK_ERROR_UNKNOWN;
    }
    size_t size = instances->len * sizeof(VkAccelerationStructureInstanceKHR);
    Object *input;
    VkDeviceMemory memory;
    VkResult status = build_buffer(&input, device, size,
                                   VK_BUFFER_USAGE_ACCELERATION_STRUCTURE_BUILD_INPUT_READ_ONLY_BIT_KHR, &memory);
    if (status != VK_SUCCESS) return status;
    void *address;
    status = vkMapMemory(DEVICE(commands), memory, 0, size, 0, &address);
    if (status != VK_SUCCESS) {
        object_release(input);
        return status;
    }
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
        memcpy(&written[i].transform, source[i].transform, sizeof(VkTransformMatrixKHR));
    }
    vkUnmapMemory(DEVICE(commands), memory);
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

void volute_vk__cmd_build_triangles_khr(MadeHandle *out, void *commands, void *vertices, uint32_t count) {
    Object *triangles = NULL;
    VkResult result = cmd_build_triangles_khr(&triangles, commands, vertices, count);
    handle_result(out, result, triangles);
}

void volute_vk__cmd_build_instances_khr(MadeHandle *out, void *commands, const VoluteSpan *instances) {
    Object *scene = NULL;
    VkResult result = cmd_build_instances_khr(&scene, commands, instances);
    handle_result(out, result, scene);
}
