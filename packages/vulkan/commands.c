/* The commands of `vulkan`, as vk.xml has them: packages/vulkan/generate.volute
   writes this file. A struct here is the Volute record of the same name, field
   for field, and a handle in one is the address of its VoluteHostRef. */

#include "bridge.h"

const char *result_name(int32_t result) {
    switch (result) {
    case 0: return "VK_SUCCESS";
    case 1: return "VK_NOT_READY";
    case 2: return "VK_TIMEOUT";
    case 3: return "VK_EVENT_SET";
    case 4: return "VK_EVENT_RESET";
    case 5: return "VK_INCOMPLETE";
    case -1: return "VK_ERROR_OUT_OF_HOST_MEMORY";
    case -2: return "VK_ERROR_OUT_OF_DEVICE_MEMORY";
    case -3: return "VK_ERROR_INITIALIZATION_FAILED";
    case -4: return "VK_ERROR_DEVICE_LOST";
    case -5: return "VK_ERROR_MEMORY_MAP_FAILED";
    case -6: return "VK_ERROR_LAYER_NOT_PRESENT";
    case -7: return "VK_ERROR_EXTENSION_NOT_PRESENT";
    case -8: return "VK_ERROR_FEATURE_NOT_PRESENT";
    case -9: return "VK_ERROR_INCOMPATIBLE_DRIVER";
    case -10: return "VK_ERROR_TOO_MANY_OBJECTS";
    case -11: return "VK_ERROR_FORMAT_NOT_SUPPORTED";
    case -12: return "VK_ERROR_FRAGMENTED_POOL";
    case -13: return "VK_ERROR_UNKNOWN";
    case -1000011001: return "VK_ERROR_VALIDATION_FAILED";
    case -1000069000: return "VK_ERROR_OUT_OF_POOL_MEMORY";
    case -1000072003: return "VK_ERROR_INVALID_EXTERNAL_HANDLE";
    case -1000257000: return "VK_ERROR_INVALID_OPAQUE_CAPTURE_ADDRESS";
    case -1000161000: return "VK_ERROR_FRAGMENTATION";
    case 1000297000: return "VK_PIPELINE_COMPILE_REQUIRED";
    case -1000174001: return "VK_ERROR_NOT_PERMITTED";
    case -1000000000: return "VK_ERROR_SURFACE_LOST_KHR";
    case -1000000001: return "VK_ERROR_NATIVE_WINDOW_IN_USE_KHR";
    case 1000001003: return "VK_SUBOPTIMAL_KHR";
    case -1000001004: return "VK_ERROR_OUT_OF_DATE_KHR";
    case -1000003001: return "VK_ERROR_INCOMPATIBLE_DISPLAY_KHR";
    case -1000012000: return "VK_ERROR_INVALID_SHADER_NV";
    case -1000023000: return "VK_ERROR_IMAGE_USAGE_NOT_SUPPORTED_KHR";
    case -1000023001: return "VK_ERROR_VIDEO_PICTURE_LAYOUT_NOT_SUPPORTED_KHR";
    case -1000023002: return "VK_ERROR_VIDEO_PROFILE_OPERATION_NOT_SUPPORTED_KHR";
    case -1000023003: return "VK_ERROR_VIDEO_PROFILE_FORMAT_NOT_SUPPORTED_KHR";
    case -1000023004: return "VK_ERROR_VIDEO_PROFILE_CODEC_NOT_SUPPORTED_KHR";
    case -1000023005: return "VK_ERROR_VIDEO_STD_VERSION_NOT_SUPPORTED_KHR";
    case -1000158000: return "VK_ERROR_INVALID_DRM_FORMAT_MODIFIER_PLANE_LAYOUT_EXT";
    case -1000208000: return "VK_ERROR_PRESENT_TIMING_QUEUE_FULL_EXT";
    case -1000255000: return "VK_ERROR_FULL_SCREEN_EXCLUSIVE_MODE_LOST_EXT";
    case 1000268000: return "VK_THREAD_IDLE_KHR";
    case 1000268001: return "VK_THREAD_DONE_KHR";
    case 1000268002: return "VK_OPERATION_DEFERRED_KHR";
    case 1000268003: return "VK_OPERATION_NOT_DEFERRED_KHR";
    case -1000299000: return "VK_ERROR_INVALID_VIDEO_STD_PARAMETERS_KHR";
    case -1000338000: return "VK_ERROR_COMPRESSION_EXHAUSTED_EXT";
    case 1000482000: return "VK_INCOMPATIBLE_SHADER_BINARY_EXT";
    case 1000483000: return "VK_PIPELINE_BINARY_MISSING_KHR";
    case -1000483000: return "VK_ERROR_NOT_ENOUGH_SPACE_KHR";
    default: return "a VkResult that vk.xml has no name for";
    }
}

typedef struct {
    VoluteSpan application_name;
    uint32_t application_version;
    VoluteSpan engine_name;
    uint32_t engine_version;
    uint32_t api_version;
} ApplicationInfo;

static void to_ApplicationInfo(Call *call, VkApplicationInfo *out, const ApplicationInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_APPLICATION_INFO;
    if (given->application_name.len) out->pApplicationName = c_string(call, &given->application_name);
    out->applicationVersion = given->application_version;
    if (given->engine_name.len) out->pEngineName = c_string(call, &given->engine_name);
    out->engineVersion = given->engine_version;
    out->apiVersion = given->api_version;
}

typedef struct {
    uint32_t flags;
    VoluteSpan application_info;
    VoluteSpan enabled_layer_names;
    VoluteSpan enabled_extension_names;
} InstanceCreateInfo;

static void to_InstanceCreateInfo(Call *call, VkInstanceCreateInfo *out, const InstanceCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO;
    out->flags = (VkInstanceCreateFlags)given->flags;
    if (given->application_info.len) {
        VkApplicationInfo *one = call_allocate(call, 1, sizeof *one);
        to_ApplicationInfo(call, one, (const ApplicationInfo *)given->application_info.data);
        out->pApplicationInfo = one;
    }
    if (given->enabled_layer_names.len) out->ppEnabledLayerNames = c_strings(call, &given->enabled_layer_names);
    if (!out->enabledLayerCount) out->enabledLayerCount = given->enabled_layer_names.len;
    if (given->enabled_layer_names.len && given->enabled_layer_names.len != out->enabledLayerCount) die("VkInstanceCreateInfo", "ppEnabledLayerNames and enabledLayerCount differ");
    if (given->enabled_extension_names.len) out->ppEnabledExtensionNames = c_strings(call, &given->enabled_extension_names);
    if (!out->enabledExtensionCount) out->enabledExtensionCount = given->enabled_extension_names.len;
    if (given->enabled_extension_names.len && given->enabled_extension_names.len != out->enabledExtensionCount) die("VkInstanceCreateInfo", "ppEnabledExtensionNames and enabledExtensionCount differ");
}

typedef struct {
    uint32_t flags;
    uint32_t queue_family_index;
    VoluteSpan queue_priorities;
} DeviceQueueCreateInfo;

static void to_DeviceQueueCreateInfo(Call *call, VkDeviceQueueCreateInfo *out, const DeviceQueueCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO;
    out->flags = (VkDeviceQueueCreateFlags)given->flags;
    out->queueFamilyIndex = given->queue_family_index;
    out->pQueuePriorities = (const float *)given->queue_priorities.data;
    if (!out->queueCount) out->queueCount = given->queue_priorities.len;
    if (given->queue_priorities.len && given->queue_priorities.len != out->queueCount) die("VkDeviceQueueCreateInfo", "pQueuePriorities and queueCount differ");
}

typedef struct {
    uint8_t robust_buffer_access;
    uint8_t full_draw_index_uint_32;
    uint8_t image_cube_array;
    uint8_t independent_blend;
    uint8_t geometry_shader;
    uint8_t tessellation_shader;
    uint8_t sample_rate_shading;
    uint8_t dual_src_blend;
    uint8_t logic_op;
    uint8_t multi_draw_indirect;
    uint8_t draw_indirect_first_instance;
    uint8_t depth_clamp;
    uint8_t depth_bias_clamp;
    uint8_t fill_mode_non_solid;
    uint8_t depth_bounds;
    uint8_t wide_lines;
    uint8_t large_points;
    uint8_t alpha_to_one;
    uint8_t multi_viewport;
    uint8_t sampler_anisotropy;
    uint8_t texture_compression_etc2;
    uint8_t texture_compression_astc_ldr;
    uint8_t texture_compression_bc;
    uint8_t occlusion_query_precise;
    uint8_t pipeline_statistics_query;
    uint8_t vertex_pipeline_stores_and_atomics;
    uint8_t fragment_stores_and_atomics;
    uint8_t shader_tessellation_and_geometry_point_size;
    uint8_t shader_image_gather_extended;
    uint8_t shader_storage_image_extended_formats;
    uint8_t shader_storage_image_multisample;
    uint8_t shader_storage_image_read_without_format;
    uint8_t shader_storage_image_write_without_format;
    uint8_t shader_uniform_buffer_array_dynamic_indexing;
    uint8_t shader_sampled_image_array_dynamic_indexing;
    uint8_t shader_storage_buffer_array_dynamic_indexing;
    uint8_t shader_storage_image_array_dynamic_indexing;
    uint8_t shader_clip_distance;
    uint8_t shader_cull_distance;
    uint8_t shader_float_64;
    uint8_t shader_int_64;
    uint8_t shader_int_16;
    uint8_t shader_resource_residency;
    uint8_t shader_resource_min_lod;
    uint8_t sparse_binding;
    uint8_t sparse_residency_buffer;
    uint8_t sparse_residency_image_2d;
    uint8_t sparse_residency_image_3d;
    uint8_t sparse_residency_2_samples;
    uint8_t sparse_residency_4_samples;
    uint8_t sparse_residency_8_samples;
    uint8_t sparse_residency_16_samples;
    uint8_t sparse_residency_aliased;
    uint8_t variable_multisample_rate;
    uint8_t inherited_queries;
} PhysicalDeviceFeatures;

static void to_PhysicalDeviceFeatures(Call *call, VkPhysicalDeviceFeatures *out, const PhysicalDeviceFeatures *given) {
    memset(out, 0, sizeof *out);
    out->robustBufferAccess = given->robust_buffer_access ? VK_TRUE : VK_FALSE;
    out->fullDrawIndexUint32 = given->full_draw_index_uint_32 ? VK_TRUE : VK_FALSE;
    out->imageCubeArray = given->image_cube_array ? VK_TRUE : VK_FALSE;
    out->independentBlend = given->independent_blend ? VK_TRUE : VK_FALSE;
    out->geometryShader = given->geometry_shader ? VK_TRUE : VK_FALSE;
    out->tessellationShader = given->tessellation_shader ? VK_TRUE : VK_FALSE;
    out->sampleRateShading = given->sample_rate_shading ? VK_TRUE : VK_FALSE;
    out->dualSrcBlend = given->dual_src_blend ? VK_TRUE : VK_FALSE;
    out->logicOp = given->logic_op ? VK_TRUE : VK_FALSE;
    out->multiDrawIndirect = given->multi_draw_indirect ? VK_TRUE : VK_FALSE;
    out->drawIndirectFirstInstance = given->draw_indirect_first_instance ? VK_TRUE : VK_FALSE;
    out->depthClamp = given->depth_clamp ? VK_TRUE : VK_FALSE;
    out->depthBiasClamp = given->depth_bias_clamp ? VK_TRUE : VK_FALSE;
    out->fillModeNonSolid = given->fill_mode_non_solid ? VK_TRUE : VK_FALSE;
    out->depthBounds = given->depth_bounds ? VK_TRUE : VK_FALSE;
    out->wideLines = given->wide_lines ? VK_TRUE : VK_FALSE;
    out->largePoints = given->large_points ? VK_TRUE : VK_FALSE;
    out->alphaToOne = given->alpha_to_one ? VK_TRUE : VK_FALSE;
    out->multiViewport = given->multi_viewport ? VK_TRUE : VK_FALSE;
    out->samplerAnisotropy = given->sampler_anisotropy ? VK_TRUE : VK_FALSE;
    out->textureCompressionETC2 = given->texture_compression_etc2 ? VK_TRUE : VK_FALSE;
    out->textureCompressionASTC_LDR = given->texture_compression_astc_ldr ? VK_TRUE : VK_FALSE;
    out->textureCompressionBC = given->texture_compression_bc ? VK_TRUE : VK_FALSE;
    out->occlusionQueryPrecise = given->occlusion_query_precise ? VK_TRUE : VK_FALSE;
    out->pipelineStatisticsQuery = given->pipeline_statistics_query ? VK_TRUE : VK_FALSE;
    out->vertexPipelineStoresAndAtomics = given->vertex_pipeline_stores_and_atomics ? VK_TRUE : VK_FALSE;
    out->fragmentStoresAndAtomics = given->fragment_stores_and_atomics ? VK_TRUE : VK_FALSE;
    out->shaderTessellationAndGeometryPointSize = given->shader_tessellation_and_geometry_point_size ? VK_TRUE : VK_FALSE;
    out->shaderImageGatherExtended = given->shader_image_gather_extended ? VK_TRUE : VK_FALSE;
    out->shaderStorageImageExtendedFormats = given->shader_storage_image_extended_formats ? VK_TRUE : VK_FALSE;
    out->shaderStorageImageMultisample = given->shader_storage_image_multisample ? VK_TRUE : VK_FALSE;
    out->shaderStorageImageReadWithoutFormat = given->shader_storage_image_read_without_format ? VK_TRUE : VK_FALSE;
    out->shaderStorageImageWriteWithoutFormat = given->shader_storage_image_write_without_format ? VK_TRUE : VK_FALSE;
    out->shaderUniformBufferArrayDynamicIndexing = given->shader_uniform_buffer_array_dynamic_indexing ? VK_TRUE : VK_FALSE;
    out->shaderSampledImageArrayDynamicIndexing = given->shader_sampled_image_array_dynamic_indexing ? VK_TRUE : VK_FALSE;
    out->shaderStorageBufferArrayDynamicIndexing = given->shader_storage_buffer_array_dynamic_indexing ? VK_TRUE : VK_FALSE;
    out->shaderStorageImageArrayDynamicIndexing = given->shader_storage_image_array_dynamic_indexing ? VK_TRUE : VK_FALSE;
    out->shaderClipDistance = given->shader_clip_distance ? VK_TRUE : VK_FALSE;
    out->shaderCullDistance = given->shader_cull_distance ? VK_TRUE : VK_FALSE;
    out->shaderFloat64 = given->shader_float_64 ? VK_TRUE : VK_FALSE;
    out->shaderInt64 = given->shader_int_64 ? VK_TRUE : VK_FALSE;
    out->shaderInt16 = given->shader_int_16 ? VK_TRUE : VK_FALSE;
    out->shaderResourceResidency = given->shader_resource_residency ? VK_TRUE : VK_FALSE;
    out->shaderResourceMinLod = given->shader_resource_min_lod ? VK_TRUE : VK_FALSE;
    out->sparseBinding = given->sparse_binding ? VK_TRUE : VK_FALSE;
    out->sparseResidencyBuffer = given->sparse_residency_buffer ? VK_TRUE : VK_FALSE;
    out->sparseResidencyImage2D = given->sparse_residency_image_2d ? VK_TRUE : VK_FALSE;
    out->sparseResidencyImage3D = given->sparse_residency_image_3d ? VK_TRUE : VK_FALSE;
    out->sparseResidency2Samples = given->sparse_residency_2_samples ? VK_TRUE : VK_FALSE;
    out->sparseResidency4Samples = given->sparse_residency_4_samples ? VK_TRUE : VK_FALSE;
    out->sparseResidency8Samples = given->sparse_residency_8_samples ? VK_TRUE : VK_FALSE;
    out->sparseResidency16Samples = given->sparse_residency_16_samples ? VK_TRUE : VK_FALSE;
    out->sparseResidencyAliased = given->sparse_residency_aliased ? VK_TRUE : VK_FALSE;
    out->variableMultisampleRate = given->variable_multisample_rate ? VK_TRUE : VK_FALSE;
    out->inheritedQueries = given->inherited_queries ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceFeatures(PhysicalDeviceFeatures *out, const VkPhysicalDeviceFeatures *given) {
    memset(out, 0, sizeof *out);
    out->robust_buffer_access = given->robustBufferAccess != 0;
    out->full_draw_index_uint_32 = given->fullDrawIndexUint32 != 0;
    out->image_cube_array = given->imageCubeArray != 0;
    out->independent_blend = given->independentBlend != 0;
    out->geometry_shader = given->geometryShader != 0;
    out->tessellation_shader = given->tessellationShader != 0;
    out->sample_rate_shading = given->sampleRateShading != 0;
    out->dual_src_blend = given->dualSrcBlend != 0;
    out->logic_op = given->logicOp != 0;
    out->multi_draw_indirect = given->multiDrawIndirect != 0;
    out->draw_indirect_first_instance = given->drawIndirectFirstInstance != 0;
    out->depth_clamp = given->depthClamp != 0;
    out->depth_bias_clamp = given->depthBiasClamp != 0;
    out->fill_mode_non_solid = given->fillModeNonSolid != 0;
    out->depth_bounds = given->depthBounds != 0;
    out->wide_lines = given->wideLines != 0;
    out->large_points = given->largePoints != 0;
    out->alpha_to_one = given->alphaToOne != 0;
    out->multi_viewport = given->multiViewport != 0;
    out->sampler_anisotropy = given->samplerAnisotropy != 0;
    out->texture_compression_etc2 = given->textureCompressionETC2 != 0;
    out->texture_compression_astc_ldr = given->textureCompressionASTC_LDR != 0;
    out->texture_compression_bc = given->textureCompressionBC != 0;
    out->occlusion_query_precise = given->occlusionQueryPrecise != 0;
    out->pipeline_statistics_query = given->pipelineStatisticsQuery != 0;
    out->vertex_pipeline_stores_and_atomics = given->vertexPipelineStoresAndAtomics != 0;
    out->fragment_stores_and_atomics = given->fragmentStoresAndAtomics != 0;
    out->shader_tessellation_and_geometry_point_size = given->shaderTessellationAndGeometryPointSize != 0;
    out->shader_image_gather_extended = given->shaderImageGatherExtended != 0;
    out->shader_storage_image_extended_formats = given->shaderStorageImageExtendedFormats != 0;
    out->shader_storage_image_multisample = given->shaderStorageImageMultisample != 0;
    out->shader_storage_image_read_without_format = given->shaderStorageImageReadWithoutFormat != 0;
    out->shader_storage_image_write_without_format = given->shaderStorageImageWriteWithoutFormat != 0;
    out->shader_uniform_buffer_array_dynamic_indexing = given->shaderUniformBufferArrayDynamicIndexing != 0;
    out->shader_sampled_image_array_dynamic_indexing = given->shaderSampledImageArrayDynamicIndexing != 0;
    out->shader_storage_buffer_array_dynamic_indexing = given->shaderStorageBufferArrayDynamicIndexing != 0;
    out->shader_storage_image_array_dynamic_indexing = given->shaderStorageImageArrayDynamicIndexing != 0;
    out->shader_clip_distance = given->shaderClipDistance != 0;
    out->shader_cull_distance = given->shaderCullDistance != 0;
    out->shader_float_64 = given->shaderFloat64 != 0;
    out->shader_int_64 = given->shaderInt64 != 0;
    out->shader_int_16 = given->shaderInt16 != 0;
    out->shader_resource_residency = given->shaderResourceResidency != 0;
    out->shader_resource_min_lod = given->shaderResourceMinLod != 0;
    out->sparse_binding = given->sparseBinding != 0;
    out->sparse_residency_buffer = given->sparseResidencyBuffer != 0;
    out->sparse_residency_image_2d = given->sparseResidencyImage2D != 0;
    out->sparse_residency_image_3d = given->sparseResidencyImage3D != 0;
    out->sparse_residency_2_samples = given->sparseResidency2Samples != 0;
    out->sparse_residency_4_samples = given->sparseResidency4Samples != 0;
    out->sparse_residency_8_samples = given->sparseResidency8Samples != 0;
    out->sparse_residency_16_samples = given->sparseResidency16Samples != 0;
    out->sparse_residency_aliased = given->sparseResidencyAliased != 0;
    out->variable_multisample_rate = given->variableMultisampleRate != 0;
    out->inherited_queries = given->inheritedQueries != 0;
}

typedef struct {
    uint8_t storage_buffer_16_bit_access;
    uint8_t uniform_and_storage_buffer_16_bit_access;
    uint8_t storage_push_constant_16;
    uint8_t storage_input_output_16;
} PhysicalDevice16BitStorageFeatures;

static void to_PhysicalDevice16BitStorageFeatures(Call *call, VkPhysicalDevice16BitStorageFeatures *out, const PhysicalDevice16BitStorageFeatures *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_16BIT_STORAGE_FEATURES;
    out->storageBuffer16BitAccess = given->storage_buffer_16_bit_access ? VK_TRUE : VK_FALSE;
    out->uniformAndStorageBuffer16BitAccess = given->uniform_and_storage_buffer_16_bit_access ? VK_TRUE : VK_FALSE;
    out->storagePushConstant16 = given->storage_push_constant_16 ? VK_TRUE : VK_FALSE;
    out->storageInputOutput16 = given->storage_input_output_16 ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDevice16BitStorageFeatures(PhysicalDevice16BitStorageFeatures *out, const VkPhysicalDevice16BitStorageFeatures *given) {
    memset(out, 0, sizeof *out);
    out->storage_buffer_16_bit_access = given->storageBuffer16BitAccess != 0;
    out->uniform_and_storage_buffer_16_bit_access = given->uniformAndStorageBuffer16BitAccess != 0;
    out->storage_push_constant_16 = given->storagePushConstant16 != 0;
    out->storage_input_output_16 = given->storageInputOutput16 != 0;
}

typedef struct {
    uint8_t shader_float_16;
    uint8_t shader_int_8;
} PhysicalDeviceShaderFloat16Int8Features;

static void to_PhysicalDeviceShaderFloat16Int8Features(Call *call, VkPhysicalDeviceShaderFloat16Int8Features *out, const PhysicalDeviceShaderFloat16Int8Features *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_FLOAT16_INT8_FEATURES;
    out->shaderFloat16 = given->shader_float_16 ? VK_TRUE : VK_FALSE;
    out->shaderInt8 = given->shader_int_8 ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceShaderFloat16Int8Features(PhysicalDeviceShaderFloat16Int8Features *out, const VkPhysicalDeviceShaderFloat16Int8Features *given) {
    memset(out, 0, sizeof *out);
    out->shader_float_16 = given->shaderFloat16 != 0;
    out->shader_int_8 = given->shaderInt8 != 0;
}

typedef struct {
    uint8_t shader_input_attachment_array_dynamic_indexing;
    uint8_t shader_uniform_texel_buffer_array_dynamic_indexing;
    uint8_t shader_storage_texel_buffer_array_dynamic_indexing;
    uint8_t shader_uniform_buffer_array_non_uniform_indexing;
    uint8_t shader_sampled_image_array_non_uniform_indexing;
    uint8_t shader_storage_buffer_array_non_uniform_indexing;
    uint8_t shader_storage_image_array_non_uniform_indexing;
    uint8_t shader_input_attachment_array_non_uniform_indexing;
    uint8_t shader_uniform_texel_buffer_array_non_uniform_indexing;
    uint8_t shader_storage_texel_buffer_array_non_uniform_indexing;
    uint8_t descriptor_binding_uniform_buffer_update_after_bind;
    uint8_t descriptor_binding_sampled_image_update_after_bind;
    uint8_t descriptor_binding_storage_image_update_after_bind;
    uint8_t descriptor_binding_storage_buffer_update_after_bind;
    uint8_t descriptor_binding_uniform_texel_buffer_update_after_bind;
    uint8_t descriptor_binding_storage_texel_buffer_update_after_bind;
    uint8_t descriptor_binding_update_unused_while_pending;
    uint8_t descriptor_binding_partially_bound;
    uint8_t descriptor_binding_variable_descriptor_count;
    uint8_t runtime_descriptor_array;
} PhysicalDeviceDescriptorIndexingFeatures;

static void to_PhysicalDeviceDescriptorIndexingFeatures(Call *call, VkPhysicalDeviceDescriptorIndexingFeatures *out, const PhysicalDeviceDescriptorIndexingFeatures *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_INDEXING_FEATURES;
    out->shaderInputAttachmentArrayDynamicIndexing = given->shader_input_attachment_array_dynamic_indexing ? VK_TRUE : VK_FALSE;
    out->shaderUniformTexelBufferArrayDynamicIndexing = given->shader_uniform_texel_buffer_array_dynamic_indexing ? VK_TRUE : VK_FALSE;
    out->shaderStorageTexelBufferArrayDynamicIndexing = given->shader_storage_texel_buffer_array_dynamic_indexing ? VK_TRUE : VK_FALSE;
    out->shaderUniformBufferArrayNonUniformIndexing = given->shader_uniform_buffer_array_non_uniform_indexing ? VK_TRUE : VK_FALSE;
    out->shaderSampledImageArrayNonUniformIndexing = given->shader_sampled_image_array_non_uniform_indexing ? VK_TRUE : VK_FALSE;
    out->shaderStorageBufferArrayNonUniformIndexing = given->shader_storage_buffer_array_non_uniform_indexing ? VK_TRUE : VK_FALSE;
    out->shaderStorageImageArrayNonUniformIndexing = given->shader_storage_image_array_non_uniform_indexing ? VK_TRUE : VK_FALSE;
    out->shaderInputAttachmentArrayNonUniformIndexing = given->shader_input_attachment_array_non_uniform_indexing ? VK_TRUE : VK_FALSE;
    out->shaderUniformTexelBufferArrayNonUniformIndexing = given->shader_uniform_texel_buffer_array_non_uniform_indexing ? VK_TRUE : VK_FALSE;
    out->shaderStorageTexelBufferArrayNonUniformIndexing = given->shader_storage_texel_buffer_array_non_uniform_indexing ? VK_TRUE : VK_FALSE;
    out->descriptorBindingUniformBufferUpdateAfterBind = given->descriptor_binding_uniform_buffer_update_after_bind ? VK_TRUE : VK_FALSE;
    out->descriptorBindingSampledImageUpdateAfterBind = given->descriptor_binding_sampled_image_update_after_bind ? VK_TRUE : VK_FALSE;
    out->descriptorBindingStorageImageUpdateAfterBind = given->descriptor_binding_storage_image_update_after_bind ? VK_TRUE : VK_FALSE;
    out->descriptorBindingStorageBufferUpdateAfterBind = given->descriptor_binding_storage_buffer_update_after_bind ? VK_TRUE : VK_FALSE;
    out->descriptorBindingUniformTexelBufferUpdateAfterBind = given->descriptor_binding_uniform_texel_buffer_update_after_bind ? VK_TRUE : VK_FALSE;
    out->descriptorBindingStorageTexelBufferUpdateAfterBind = given->descriptor_binding_storage_texel_buffer_update_after_bind ? VK_TRUE : VK_FALSE;
    out->descriptorBindingUpdateUnusedWhilePending = given->descriptor_binding_update_unused_while_pending ? VK_TRUE : VK_FALSE;
    out->descriptorBindingPartiallyBound = given->descriptor_binding_partially_bound ? VK_TRUE : VK_FALSE;
    out->descriptorBindingVariableDescriptorCount = given->descriptor_binding_variable_descriptor_count ? VK_TRUE : VK_FALSE;
    out->runtimeDescriptorArray = given->runtime_descriptor_array ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceDescriptorIndexingFeatures(PhysicalDeviceDescriptorIndexingFeatures *out, const VkPhysicalDeviceDescriptorIndexingFeatures *given) {
    memset(out, 0, sizeof *out);
    out->shader_input_attachment_array_dynamic_indexing = given->shaderInputAttachmentArrayDynamicIndexing != 0;
    out->shader_uniform_texel_buffer_array_dynamic_indexing = given->shaderUniformTexelBufferArrayDynamicIndexing != 0;
    out->shader_storage_texel_buffer_array_dynamic_indexing = given->shaderStorageTexelBufferArrayDynamicIndexing != 0;
    out->shader_uniform_buffer_array_non_uniform_indexing = given->shaderUniformBufferArrayNonUniformIndexing != 0;
    out->shader_sampled_image_array_non_uniform_indexing = given->shaderSampledImageArrayNonUniformIndexing != 0;
    out->shader_storage_buffer_array_non_uniform_indexing = given->shaderStorageBufferArrayNonUniformIndexing != 0;
    out->shader_storage_image_array_non_uniform_indexing = given->shaderStorageImageArrayNonUniformIndexing != 0;
    out->shader_input_attachment_array_non_uniform_indexing = given->shaderInputAttachmentArrayNonUniformIndexing != 0;
    out->shader_uniform_texel_buffer_array_non_uniform_indexing = given->shaderUniformTexelBufferArrayNonUniformIndexing != 0;
    out->shader_storage_texel_buffer_array_non_uniform_indexing = given->shaderStorageTexelBufferArrayNonUniformIndexing != 0;
    out->descriptor_binding_uniform_buffer_update_after_bind = given->descriptorBindingUniformBufferUpdateAfterBind != 0;
    out->descriptor_binding_sampled_image_update_after_bind = given->descriptorBindingSampledImageUpdateAfterBind != 0;
    out->descriptor_binding_storage_image_update_after_bind = given->descriptorBindingStorageImageUpdateAfterBind != 0;
    out->descriptor_binding_storage_buffer_update_after_bind = given->descriptorBindingStorageBufferUpdateAfterBind != 0;
    out->descriptor_binding_uniform_texel_buffer_update_after_bind = given->descriptorBindingUniformTexelBufferUpdateAfterBind != 0;
    out->descriptor_binding_storage_texel_buffer_update_after_bind = given->descriptorBindingStorageTexelBufferUpdateAfterBind != 0;
    out->descriptor_binding_update_unused_while_pending = given->descriptorBindingUpdateUnusedWhilePending != 0;
    out->descriptor_binding_partially_bound = given->descriptorBindingPartiallyBound != 0;
    out->descriptor_binding_variable_descriptor_count = given->descriptorBindingVariableDescriptorCount != 0;
    out->runtime_descriptor_array = given->runtimeDescriptorArray != 0;
}

typedef struct {
    uint8_t vulkan_memory_model;
    uint8_t vulkan_memory_model_device_scope;
    uint8_t vulkan_memory_model_availability_visibility_chains;
} PhysicalDeviceVulkanMemoryModelFeatures;

static void to_PhysicalDeviceVulkanMemoryModelFeatures(Call *call, VkPhysicalDeviceVulkanMemoryModelFeatures *out, const PhysicalDeviceVulkanMemoryModelFeatures *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_MEMORY_MODEL_FEATURES;
    out->vulkanMemoryModel = given->vulkan_memory_model ? VK_TRUE : VK_FALSE;
    out->vulkanMemoryModelDeviceScope = given->vulkan_memory_model_device_scope ? VK_TRUE : VK_FALSE;
    out->vulkanMemoryModelAvailabilityVisibilityChains = given->vulkan_memory_model_availability_visibility_chains ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceVulkanMemoryModelFeatures(PhysicalDeviceVulkanMemoryModelFeatures *out, const VkPhysicalDeviceVulkanMemoryModelFeatures *given) {
    memset(out, 0, sizeof *out);
    out->vulkan_memory_model = given->vulkanMemoryModel != 0;
    out->vulkan_memory_model_device_scope = given->vulkanMemoryModelDeviceScope != 0;
    out->vulkan_memory_model_availability_visibility_chains = given->vulkanMemoryModelAvailabilityVisibilityChains != 0;
}

typedef struct {
    uint8_t acceleration_structure;
    uint8_t acceleration_structure_capture_replay;
    uint8_t acceleration_structure_indirect_build;
    uint8_t acceleration_structure_host_commands;
    uint8_t descriptor_binding_acceleration_structure_update_after_bind;
} PhysicalDeviceAccelerationStructureFeaturesKHR;

static void to_PhysicalDeviceAccelerationStructureFeaturesKHR(Call *call, VkPhysicalDeviceAccelerationStructureFeaturesKHR *out, const PhysicalDeviceAccelerationStructureFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_FEATURES_KHR;
    out->accelerationStructure = given->acceleration_structure ? VK_TRUE : VK_FALSE;
    out->accelerationStructureCaptureReplay = given->acceleration_structure_capture_replay ? VK_TRUE : VK_FALSE;
    out->accelerationStructureIndirectBuild = given->acceleration_structure_indirect_build ? VK_TRUE : VK_FALSE;
    out->accelerationStructureHostCommands = given->acceleration_structure_host_commands ? VK_TRUE : VK_FALSE;
    out->descriptorBindingAccelerationStructureUpdateAfterBind = given->descriptor_binding_acceleration_structure_update_after_bind ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceAccelerationStructureFeaturesKHR(PhysicalDeviceAccelerationStructureFeaturesKHR *out, const VkPhysicalDeviceAccelerationStructureFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->acceleration_structure = given->accelerationStructure != 0;
    out->acceleration_structure_capture_replay = given->accelerationStructureCaptureReplay != 0;
    out->acceleration_structure_indirect_build = given->accelerationStructureIndirectBuild != 0;
    out->acceleration_structure_host_commands = given->accelerationStructureHostCommands != 0;
    out->descriptor_binding_acceleration_structure_update_after_bind = given->descriptorBindingAccelerationStructureUpdateAfterBind != 0;
}

typedef struct {
    uint8_t ray_tracing_pipeline;
    uint8_t ray_tracing_pipeline_shader_group_handle_capture_replay;
    uint8_t ray_tracing_pipeline_shader_group_handle_capture_replay_mixed;
    uint8_t ray_tracing_pipeline_trace_rays_indirect;
    uint8_t ray_traversal_primitive_culling;
} PhysicalDeviceRayTracingPipelineFeaturesKHR;

static void to_PhysicalDeviceRayTracingPipelineFeaturesKHR(Call *call, VkPhysicalDeviceRayTracingPipelineFeaturesKHR *out, const PhysicalDeviceRayTracingPipelineFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_TRACING_PIPELINE_FEATURES_KHR;
    out->rayTracingPipeline = given->ray_tracing_pipeline ? VK_TRUE : VK_FALSE;
    out->rayTracingPipelineShaderGroupHandleCaptureReplay = given->ray_tracing_pipeline_shader_group_handle_capture_replay ? VK_TRUE : VK_FALSE;
    out->rayTracingPipelineShaderGroupHandleCaptureReplayMixed = given->ray_tracing_pipeline_shader_group_handle_capture_replay_mixed ? VK_TRUE : VK_FALSE;
    out->rayTracingPipelineTraceRaysIndirect = given->ray_tracing_pipeline_trace_rays_indirect ? VK_TRUE : VK_FALSE;
    out->rayTraversalPrimitiveCulling = given->ray_traversal_primitive_culling ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceRayTracingPipelineFeaturesKHR(PhysicalDeviceRayTracingPipelineFeaturesKHR *out, const VkPhysicalDeviceRayTracingPipelineFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->ray_tracing_pipeline = given->rayTracingPipeline != 0;
    out->ray_tracing_pipeline_shader_group_handle_capture_replay = given->rayTracingPipelineShaderGroupHandleCaptureReplay != 0;
    out->ray_tracing_pipeline_shader_group_handle_capture_replay_mixed = given->rayTracingPipelineShaderGroupHandleCaptureReplayMixed != 0;
    out->ray_tracing_pipeline_trace_rays_indirect = given->rayTracingPipelineTraceRaysIndirect != 0;
    out->ray_traversal_primitive_culling = given->rayTraversalPrimitiveCulling != 0;
}

typedef struct {
    uint8_t ray_query;
} PhysicalDeviceRayQueryFeaturesKHR;

static void to_PhysicalDeviceRayQueryFeaturesKHR(Call *call, VkPhysicalDeviceRayQueryFeaturesKHR *out, const PhysicalDeviceRayQueryFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_QUERY_FEATURES_KHR;
    out->rayQuery = given->ray_query ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceRayQueryFeaturesKHR(PhysicalDeviceRayQueryFeaturesKHR *out, const VkPhysicalDeviceRayQueryFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->ray_query = given->rayQuery != 0;
}

typedef struct {
    uint8_t scalar_block_layout;
} PhysicalDeviceScalarBlockLayoutFeatures;

static void to_PhysicalDeviceScalarBlockLayoutFeatures(Call *call, VkPhysicalDeviceScalarBlockLayoutFeatures *out, const PhysicalDeviceScalarBlockLayoutFeatures *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SCALAR_BLOCK_LAYOUT_FEATURES;
    out->scalarBlockLayout = given->scalar_block_layout ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceScalarBlockLayoutFeatures(PhysicalDeviceScalarBlockLayoutFeatures *out, const VkPhysicalDeviceScalarBlockLayoutFeatures *given) {
    memset(out, 0, sizeof *out);
    out->scalar_block_layout = given->scalarBlockLayout != 0;
}

typedef struct {
    uint8_t buffer_device_address;
    uint8_t buffer_device_address_capture_replay;
    uint8_t buffer_device_address_multi_device;
} PhysicalDeviceBufferDeviceAddressFeatures;

static void to_PhysicalDeviceBufferDeviceAddressFeatures(Call *call, VkPhysicalDeviceBufferDeviceAddressFeatures *out, const PhysicalDeviceBufferDeviceAddressFeatures *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BUFFER_DEVICE_ADDRESS_FEATURES;
    out->bufferDeviceAddress = given->buffer_device_address ? VK_TRUE : VK_FALSE;
    out->bufferDeviceAddressCaptureReplay = given->buffer_device_address_capture_replay ? VK_TRUE : VK_FALSE;
    out->bufferDeviceAddressMultiDevice = given->buffer_device_address_multi_device ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceBufferDeviceAddressFeatures(PhysicalDeviceBufferDeviceAddressFeatures *out, const VkPhysicalDeviceBufferDeviceAddressFeatures *given) {
    memset(out, 0, sizeof *out);
    out->buffer_device_address = given->bufferDeviceAddress != 0;
    out->buffer_device_address_capture_replay = given->bufferDeviceAddressCaptureReplay != 0;
    out->buffer_device_address_multi_device = given->bufferDeviceAddressMultiDevice != 0;
}

typedef struct {
    uint8_t shader_demote_to_helper_invocation;
} PhysicalDeviceShaderDemoteToHelperInvocationFeatures;

static void to_PhysicalDeviceShaderDemoteToHelperInvocationFeatures(Call *call, VkPhysicalDeviceShaderDemoteToHelperInvocationFeatures *out, const PhysicalDeviceShaderDemoteToHelperInvocationFeatures *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_DEMOTE_TO_HELPER_INVOCATION_FEATURES;
    out->shaderDemoteToHelperInvocation = given->shader_demote_to_helper_invocation ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceShaderDemoteToHelperInvocationFeatures(PhysicalDeviceShaderDemoteToHelperInvocationFeatures *out, const VkPhysicalDeviceShaderDemoteToHelperInvocationFeatures *given) {
    memset(out, 0, sizeof *out);
    out->shader_demote_to_helper_invocation = given->shaderDemoteToHelperInvocation != 0;
}

typedef struct {
    uint8_t subgroup_size_control;
    uint8_t compute_full_subgroups;
} PhysicalDeviceSubgroupSizeControlFeatures;

static void to_PhysicalDeviceSubgroupSizeControlFeatures(Call *call, VkPhysicalDeviceSubgroupSizeControlFeatures *out, const PhysicalDeviceSubgroupSizeControlFeatures *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SUBGROUP_SIZE_CONTROL_FEATURES;
    out->subgroupSizeControl = given->subgroup_size_control ? VK_TRUE : VK_FALSE;
    out->computeFullSubgroups = given->compute_full_subgroups ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceSubgroupSizeControlFeatures(PhysicalDeviceSubgroupSizeControlFeatures *out, const VkPhysicalDeviceSubgroupSizeControlFeatures *given) {
    memset(out, 0, sizeof *out);
    out->subgroup_size_control = given->subgroupSizeControl != 0;
    out->compute_full_subgroups = given->computeFullSubgroups != 0;
}

typedef struct {
    uint8_t synchronization_2;
} PhysicalDeviceSynchronization2Features;

static void to_PhysicalDeviceSynchronization2Features(Call *call, VkPhysicalDeviceSynchronization2Features *out, const PhysicalDeviceSynchronization2Features *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES;
    out->synchronization2 = given->synchronization_2 ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceSynchronization2Features(PhysicalDeviceSynchronization2Features *out, const VkPhysicalDeviceSynchronization2Features *given) {
    memset(out, 0, sizeof *out);
    out->synchronization_2 = given->synchronization2 != 0;
}

typedef struct {
    uint8_t unified_image_layouts;
    uint8_t unified_image_layouts_video;
} PhysicalDeviceUnifiedImageLayoutsFeaturesKHR;

static void to_PhysicalDeviceUnifiedImageLayoutsFeaturesKHR(Call *call, VkPhysicalDeviceUnifiedImageLayoutsFeaturesKHR *out, const PhysicalDeviceUnifiedImageLayoutsFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_UNIFIED_IMAGE_LAYOUTS_FEATURES_KHR;
    out->unifiedImageLayouts = given->unified_image_layouts ? VK_TRUE : VK_FALSE;
    out->unifiedImageLayoutsVideo = given->unified_image_layouts_video ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceUnifiedImageLayoutsFeaturesKHR(PhysicalDeviceUnifiedImageLayoutsFeaturesKHR *out, const VkPhysicalDeviceUnifiedImageLayoutsFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->unified_image_layouts = given->unifiedImageLayouts != 0;
    out->unified_image_layouts_video = given->unifiedImageLayoutsVideo != 0;
}

typedef struct {
    uint8_t dynamic_rendering;
} PhysicalDeviceDynamicRenderingFeatures;

static void to_PhysicalDeviceDynamicRenderingFeatures(Call *call, VkPhysicalDeviceDynamicRenderingFeatures *out, const PhysicalDeviceDynamicRenderingFeatures *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DYNAMIC_RENDERING_FEATURES;
    out->dynamicRendering = given->dynamic_rendering ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceDynamicRenderingFeatures(PhysicalDeviceDynamicRenderingFeatures *out, const VkPhysicalDeviceDynamicRenderingFeatures *given) {
    memset(out, 0, sizeof *out);
    out->dynamic_rendering = given->dynamicRendering != 0;
}

typedef struct {
    uint8_t cooperative_matrix;
    uint8_t cooperative_matrix_robust_buffer_access;
} PhysicalDeviceCooperativeMatrixFeaturesKHR;

static void to_PhysicalDeviceCooperativeMatrixFeaturesKHR(Call *call, VkPhysicalDeviceCooperativeMatrixFeaturesKHR *out, const PhysicalDeviceCooperativeMatrixFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_COOPERATIVE_MATRIX_FEATURES_KHR;
    out->cooperativeMatrix = given->cooperative_matrix ? VK_TRUE : VK_FALSE;
    out->cooperativeMatrixRobustBufferAccess = given->cooperative_matrix_robust_buffer_access ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceCooperativeMatrixFeaturesKHR(PhysicalDeviceCooperativeMatrixFeaturesKHR *out, const VkPhysicalDeviceCooperativeMatrixFeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->cooperative_matrix = given->cooperativeMatrix != 0;
    out->cooperative_matrix_robust_buffer_access = given->cooperativeMatrixRobustBufferAccess != 0;
}

typedef struct {
    uint8_t shader_b_float_16_type;
    uint8_t shader_b_float_16_dot_product;
    uint8_t shader_b_float_16_cooperative_matrix;
} PhysicalDeviceShaderBfloat16FeaturesKHR;

static void to_PhysicalDeviceShaderBfloat16FeaturesKHR(Call *call, VkPhysicalDeviceShaderBfloat16FeaturesKHR *out, const PhysicalDeviceShaderBfloat16FeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_BFLOAT16_FEATURES_KHR;
    out->shaderBFloat16Type = given->shader_b_float_16_type ? VK_TRUE : VK_FALSE;
    out->shaderBFloat16DotProduct = given->shader_b_float_16_dot_product ? VK_TRUE : VK_FALSE;
    out->shaderBFloat16CooperativeMatrix = given->shader_b_float_16_cooperative_matrix ? VK_TRUE : VK_FALSE;
}

static void from_PhysicalDeviceShaderBfloat16FeaturesKHR(PhysicalDeviceShaderBfloat16FeaturesKHR *out, const VkPhysicalDeviceShaderBfloat16FeaturesKHR *given) {
    memset(out, 0, sizeof *out);
    out->shader_b_float_16_type = given->shaderBFloat16Type != 0;
    out->shader_b_float_16_dot_product = given->shaderBFloat16DotProduct != 0;
    out->shader_b_float_16_cooperative_matrix = given->shaderBFloat16CooperativeMatrix != 0;
}

typedef union {
    uint32_t tag;
    struct {
        uint32_t tag;
        PhysicalDevice16BitStorageFeatures it;
    } physical_device_16_bit_storage_features;
    struct {
        uint32_t tag;
        PhysicalDeviceShaderFloat16Int8Features it;
    } physical_device_shader_float_16_int_8_features;
    struct {
        uint32_t tag;
        PhysicalDeviceDescriptorIndexingFeatures it;
    } physical_device_descriptor_indexing_features;
    struct {
        uint32_t tag;
        PhysicalDeviceVulkanMemoryModelFeatures it;
    } physical_device_vulkan_memory_model_features;
    struct {
        uint32_t tag;
        PhysicalDeviceAccelerationStructureFeaturesKHR it;
    } physical_device_acceleration_structure_features_khr;
    struct {
        uint32_t tag;
        PhysicalDeviceRayTracingPipelineFeaturesKHR it;
    } physical_device_ray_tracing_pipeline_features_khr;
    struct {
        uint32_t tag;
        PhysicalDeviceRayQueryFeaturesKHR it;
    } physical_device_ray_query_features_khr;
    struct {
        uint32_t tag;
        PhysicalDeviceScalarBlockLayoutFeatures it;
    } physical_device_scalar_block_layout_features;
    struct {
        uint32_t tag;
        PhysicalDeviceBufferDeviceAddressFeatures it;
    } physical_device_buffer_device_address_features;
    struct {
        uint32_t tag;
        PhysicalDeviceShaderDemoteToHelperInvocationFeatures it;
    } physical_device_shader_demote_to_helper_invocation_features;
    struct {
        uint32_t tag;
        PhysicalDeviceSubgroupSizeControlFeatures it;
    } physical_device_subgroup_size_control_features;
    struct {
        uint32_t tag;
        PhysicalDeviceSynchronization2Features it;
    } physical_device_synchronization_2_features;
    struct {
        uint32_t tag;
        PhysicalDeviceUnifiedImageLayoutsFeaturesKHR it;
    } physical_device_unified_image_layouts_features_khr;
    struct {
        uint32_t tag;
        PhysicalDeviceDynamicRenderingFeatures it;
    } physical_device_dynamic_rendering_features;
    struct {
        uint32_t tag;
        PhysicalDeviceCooperativeMatrixFeaturesKHR it;
    } physical_device_cooperative_matrix_features_khr;
    struct {
        uint32_t tag;
        PhysicalDeviceShaderBfloat16FeaturesKHR it;
    } physical_device_shader_bfloat_16_features_khr;
} DeviceCreateInfoNext;

static void chain_DeviceCreateInfo(Call *call, const void **next, const VoluteSpan *links) {
    for (size_t i = 0; i < links->len; ++i) {
        const DeviceCreateInfoNext *link = (const DeviceCreateInfoNext *)links->data + i;
        switch (link->tag) {
        case 0: {
            VkPhysicalDevice16BitStorageFeatures *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDevice16BitStorageFeatures(call, one, &link->physical_device_16_bit_storage_features.it);
            next = chained_at(next, one);
            break;
        }
        case 1: {
            VkPhysicalDeviceShaderFloat16Int8Features *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceShaderFloat16Int8Features(call, one, &link->physical_device_shader_float_16_int_8_features.it);
            next = chained_at(next, one);
            break;
        }
        case 2: {
            VkPhysicalDeviceDescriptorIndexingFeatures *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceDescriptorIndexingFeatures(call, one, &link->physical_device_descriptor_indexing_features.it);
            next = chained_at(next, one);
            break;
        }
        case 3: {
            VkPhysicalDeviceVulkanMemoryModelFeatures *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceVulkanMemoryModelFeatures(call, one, &link->physical_device_vulkan_memory_model_features.it);
            next = chained_at(next, one);
            break;
        }
        case 4: {
            VkPhysicalDeviceAccelerationStructureFeaturesKHR *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceAccelerationStructureFeaturesKHR(call, one, &link->physical_device_acceleration_structure_features_khr.it);
            next = chained_at(next, one);
            break;
        }
        case 5: {
            VkPhysicalDeviceRayTracingPipelineFeaturesKHR *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceRayTracingPipelineFeaturesKHR(call, one, &link->physical_device_ray_tracing_pipeline_features_khr.it);
            next = chained_at(next, one);
            break;
        }
        case 6: {
            VkPhysicalDeviceRayQueryFeaturesKHR *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceRayQueryFeaturesKHR(call, one, &link->physical_device_ray_query_features_khr.it);
            next = chained_at(next, one);
            break;
        }
        case 7: {
            VkPhysicalDeviceScalarBlockLayoutFeatures *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceScalarBlockLayoutFeatures(call, one, &link->physical_device_scalar_block_layout_features.it);
            next = chained_at(next, one);
            break;
        }
        case 8: {
            VkPhysicalDeviceBufferDeviceAddressFeatures *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceBufferDeviceAddressFeatures(call, one, &link->physical_device_buffer_device_address_features.it);
            next = chained_at(next, one);
            break;
        }
        case 9: {
            VkPhysicalDeviceShaderDemoteToHelperInvocationFeatures *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceShaderDemoteToHelperInvocationFeatures(call, one, &link->physical_device_shader_demote_to_helper_invocation_features.it);
            next = chained_at(next, one);
            break;
        }
        case 10: {
            VkPhysicalDeviceSubgroupSizeControlFeatures *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceSubgroupSizeControlFeatures(call, one, &link->physical_device_subgroup_size_control_features.it);
            next = chained_at(next, one);
            break;
        }
        case 11: {
            VkPhysicalDeviceSynchronization2Features *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceSynchronization2Features(call, one, &link->physical_device_synchronization_2_features.it);
            next = chained_at(next, one);
            break;
        }
        case 12: {
            VkPhysicalDeviceUnifiedImageLayoutsFeaturesKHR *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceUnifiedImageLayoutsFeaturesKHR(call, one, &link->physical_device_unified_image_layouts_features_khr.it);
            next = chained_at(next, one);
            break;
        }
        case 13: {
            VkPhysicalDeviceDynamicRenderingFeatures *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceDynamicRenderingFeatures(call, one, &link->physical_device_dynamic_rendering_features.it);
            next = chained_at(next, one);
            break;
        }
        case 14: {
            VkPhysicalDeviceCooperativeMatrixFeaturesKHR *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceCooperativeMatrixFeaturesKHR(call, one, &link->physical_device_cooperative_matrix_features_khr.it);
            next = chained_at(next, one);
            break;
        }
        case 15: {
            VkPhysicalDeviceShaderBfloat16FeaturesKHR *one = call_allocate(call, 1, sizeof *one);
            to_PhysicalDeviceShaderBfloat16FeaturesKHR(call, one, &link->physical_device_shader_bfloat_16_features_khr.it);
            next = chained_at(next, one);
            break;
        }
        }
    }
}

typedef struct {
    VoluteSpan next;
    uint32_t flags;
    VoluteSpan queue_create_infos;
    VoluteSpan enabled_layer_names;
    VoluteSpan enabled_extension_names;
    VoluteSpan enabled_features;
} DeviceCreateInfo;

static void to_DeviceCreateInfo(Call *call, VkDeviceCreateInfo *out, const DeviceCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO;
    chain_DeviceCreateInfo(call, &out->pNext, &given->next);
    out->flags = (VkDeviceCreateFlags)given->flags;
    if (given->queue_create_infos.len) {
        VkDeviceQueueCreateInfo *many = call_allocate(call, given->queue_create_infos.len, sizeof *many);
        for (size_t i = 0; i < given->queue_create_infos.len; ++i) to_DeviceQueueCreateInfo(call, &many[i], (const DeviceQueueCreateInfo *)given->queue_create_infos.data + i);
        out->pQueueCreateInfos = many;
    }
    if (!out->queueCreateInfoCount) out->queueCreateInfoCount = given->queue_create_infos.len;
    if (given->queue_create_infos.len && given->queue_create_infos.len != out->queueCreateInfoCount) die("VkDeviceCreateInfo", "pQueueCreateInfos and queueCreateInfoCount differ");
    if (given->enabled_layer_names.len) out->ppEnabledLayerNames = c_strings(call, &given->enabled_layer_names);
    if (!out->enabledLayerCount) out->enabledLayerCount = given->enabled_layer_names.len;
    if (given->enabled_layer_names.len && given->enabled_layer_names.len != out->enabledLayerCount) die("VkDeviceCreateInfo", "ppEnabledLayerNames and enabledLayerCount differ");
    if (given->enabled_extension_names.len) out->ppEnabledExtensionNames = c_strings(call, &given->enabled_extension_names);
    if (!out->enabledExtensionCount) out->enabledExtensionCount = given->enabled_extension_names.len;
    if (given->enabled_extension_names.len && given->enabled_extension_names.len != out->enabledExtensionCount) die("VkDeviceCreateInfo", "ppEnabledExtensionNames and enabledExtensionCount differ");
    if (given->enabled_features.len) {
        VkPhysicalDeviceFeatures *one = call_allocate(call, 1, sizeof *one);
        to_PhysicalDeviceFeatures(call, one, (const PhysicalDeviceFeatures *)given->enabled_features.data);
        out->pEnabledFeatures = one;
    }
}

typedef struct {
    VoluteSpan wait_semaphores;
    VoluteSpan wait_dst_stage_mask;
    VoluteSpan command_buffers;
    VoluteSpan signal_semaphores;
} SubmitInfo;

static void to_SubmitInfo(Call *call, VkSubmitInfo *out, const SubmitInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_SUBMIT_INFO;
    if (given->wait_semaphores.len) out->pWaitSemaphores = vk_handles(call, &given->wait_semaphores);
    if (!out->waitSemaphoreCount) out->waitSemaphoreCount = given->wait_semaphores.len;
    if (given->wait_semaphores.len && given->wait_semaphores.len != out->waitSemaphoreCount) die("VkSubmitInfo", "pWaitSemaphores and waitSemaphoreCount differ");
    out->pWaitDstStageMask = (const VkPipelineStageFlags *)given->wait_dst_stage_mask.data;
    if (!out->waitSemaphoreCount) out->waitSemaphoreCount = given->wait_dst_stage_mask.len;
    if (given->wait_dst_stage_mask.len && given->wait_dst_stage_mask.len != out->waitSemaphoreCount) die("VkSubmitInfo", "pWaitDstStageMask and waitSemaphoreCount differ");
    if (given->command_buffers.len) out->pCommandBuffers = vk_handles(call, &given->command_buffers);
    if (!out->commandBufferCount) out->commandBufferCount = given->command_buffers.len;
    if (given->command_buffers.len && given->command_buffers.len != out->commandBufferCount) die("VkSubmitInfo", "pCommandBuffers and commandBufferCount differ");
    if (given->signal_semaphores.len) out->pSignalSemaphores = vk_handles(call, &given->signal_semaphores);
    if (!out->signalSemaphoreCount) out->signalSemaphoreCount = given->signal_semaphores.len;
    if (given->signal_semaphores.len && given->signal_semaphores.len != out->signalSemaphoreCount) die("VkSubmitInfo", "pSignalSemaphores and signalSemaphoreCount differ");
}

typedef struct {
    uint32_t flags;
    VoluteSpan code;
} ShaderModuleCreateInfo;

static void to_ShaderModuleCreateInfo(Call *call, VkShaderModuleCreateInfo *out, const ShaderModuleCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO;
    out->flags = (VkShaderModuleCreateFlags)given->flags;
    out->pCode = (const uint32_t *)given->code.data;
    if (!out->codeSize) out->codeSize = given->code.len * 4;
    if (given->code.len && given->code.len * 4 != out->codeSize) die("VkShaderModuleCreateInfo", "pCode and codeSize differ");
}

typedef struct {
    uint32_t binding;
    int32_t descriptor_type;
    uint32_t descriptor_count;
    uint32_t stage_flags;
    VoluteSpan immutable_samplers;
} DescriptorSetLayoutBinding;

static void to_DescriptorSetLayoutBinding(Call *call, VkDescriptorSetLayoutBinding *out, const DescriptorSetLayoutBinding *given) {
    memset(out, 0, sizeof *out);
    out->binding = given->binding;
    out->descriptorType = (VkDescriptorType)given->descriptor_type;
    out->descriptorCount = given->descriptor_count;
    out->stageFlags = (VkShaderStageFlags)given->stage_flags;
    if (given->immutable_samplers.len) out->pImmutableSamplers = vk_handles(call, &given->immutable_samplers);
    if (given->immutable_samplers.len && given->immutable_samplers.len != out->descriptorCount) die("VkDescriptorSetLayoutBinding", "pImmutableSamplers and descriptorCount differ");
}

typedef struct {
    uint32_t flags;
    VoluteSpan bindings;
} DescriptorSetLayoutCreateInfo;

static void to_DescriptorSetLayoutCreateInfo(Call *call, VkDescriptorSetLayoutCreateInfo *out, const DescriptorSetLayoutCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO;
    out->flags = (VkDescriptorSetLayoutCreateFlags)given->flags;
    if (given->bindings.len) {
        VkDescriptorSetLayoutBinding *many = call_allocate(call, given->bindings.len, sizeof *many);
        for (size_t i = 0; i < given->bindings.len; ++i) to_DescriptorSetLayoutBinding(call, &many[i], (const DescriptorSetLayoutBinding *)given->bindings.data + i);
        out->pBindings = many;
    }
    if (!out->bindingCount) out->bindingCount = given->bindings.len;
    if (given->bindings.len && given->bindings.len != out->bindingCount) die("VkDescriptorSetLayoutCreateInfo", "pBindings and bindingCount differ");
}

typedef struct {
    uint32_t stage_flags;
    uint32_t offset;
    uint32_t size;
} PushConstantRange;

static void to_PushConstantRange(Call *call, VkPushConstantRange *out, const PushConstantRange *given) {
    memset(out, 0, sizeof *out);
    out->stageFlags = (VkShaderStageFlags)given->stage_flags;
    out->offset = given->offset;
    out->size = given->size;
}

typedef struct {
    uint32_t flags;
    VoluteSpan set_layouts;
    VoluteSpan push_constant_ranges;
} PipelineLayoutCreateInfo;

static void to_PipelineLayoutCreateInfo(Call *call, VkPipelineLayoutCreateInfo *out, const PipelineLayoutCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO;
    out->flags = (VkPipelineLayoutCreateFlags)given->flags;
    if (given->set_layouts.len) out->pSetLayouts = vk_handles(call, &given->set_layouts);
    if (!out->setLayoutCount) out->setLayoutCount = given->set_layouts.len;
    if (given->set_layouts.len && given->set_layouts.len != out->setLayoutCount) die("VkPipelineLayoutCreateInfo", "pSetLayouts and setLayoutCount differ");
    if (given->push_constant_ranges.len) {
        VkPushConstantRange *many = call_allocate(call, given->push_constant_ranges.len, sizeof *many);
        for (size_t i = 0; i < given->push_constant_ranges.len; ++i) to_PushConstantRange(call, &many[i], (const PushConstantRange *)given->push_constant_ranges.data + i);
        out->pPushConstantRanges = many;
    }
    if (!out->pushConstantRangeCount) out->pushConstantRangeCount = given->push_constant_ranges.len;
    if (given->push_constant_ranges.len && given->push_constant_ranges.len != out->pushConstantRangeCount) die("VkPipelineLayoutCreateInfo", "pPushConstantRanges and pushConstantRangeCount differ");
}

typedef struct {
    uint32_t constant_id;
    uint32_t offset;
    size_t size;
} SpecializationMapEntry;

static void to_SpecializationMapEntry(Call *call, VkSpecializationMapEntry *out, const SpecializationMapEntry *given) {
    memset(out, 0, sizeof *out);
    out->constantID = given->constant_id;
    out->offset = given->offset;
    out->size = given->size;
}

typedef struct {
    VoluteSpan map_entries;
    VoluteSpan data;
} SpecializationInfo;

static void to_SpecializationInfo(Call *call, VkSpecializationInfo *out, const SpecializationInfo *given) {
    memset(out, 0, sizeof *out);
    if (given->map_entries.len) {
        VkSpecializationMapEntry *many = call_allocate(call, given->map_entries.len, sizeof *many);
        for (size_t i = 0; i < given->map_entries.len; ++i) to_SpecializationMapEntry(call, &many[i], (const SpecializationMapEntry *)given->map_entries.data + i);
        out->pMapEntries = many;
    }
    if (!out->mapEntryCount) out->mapEntryCount = given->map_entries.len;
    if (given->map_entries.len && given->map_entries.len != out->mapEntryCount) die("VkSpecializationInfo", "pMapEntries and mapEntryCount differ");
    out->pData = given->data.data;
    if (!out->dataSize) out->dataSize = given->data.len;
    if (given->data.len && given->data.len != out->dataSize) die("VkSpecializationInfo", "pData and dataSize differ");
}

typedef struct {
    uint32_t required_subgroup_size;
} PipelineShaderStageRequiredSubgroupSizeCreateInfo;

static void to_PipelineShaderStageRequiredSubgroupSizeCreateInfo(Call *call, VkPipelineShaderStageRequiredSubgroupSizeCreateInfo *out, const PipelineShaderStageRequiredSubgroupSizeCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_REQUIRED_SUBGROUP_SIZE_CREATE_INFO;
    out->requiredSubgroupSize = given->required_subgroup_size;
}

typedef union {
    struct {
        PipelineShaderStageRequiredSubgroupSizeCreateInfo it;
    } pipeline_shader_stage_required_subgroup_size_create_info;
} PipelineShaderStageCreateInfoNext;

static void chain_PipelineShaderStageCreateInfo(Call *call, const void **next, const VoluteSpan *links) {
    for (size_t i = 0; i < links->len; ++i) {
        const PipelineShaderStageCreateInfoNext *link = (const PipelineShaderStageCreateInfoNext *)links->data + i;
        switch (0) {
        case 0: {
            VkPipelineShaderStageRequiredSubgroupSizeCreateInfo *one = call_allocate(call, 1, sizeof *one);
            to_PipelineShaderStageRequiredSubgroupSizeCreateInfo(call, one, &link->pipeline_shader_stage_required_subgroup_size_create_info.it);
            next = chained_at(next, one);
            break;
        }
        }
    }
}

typedef struct {
    VoluteSpan next;
    uint32_t flags;
    uint32_t stage;
    const VoluteHostRef * module;
    VoluteSpan name;
    VoluteSpan specialization_info;
} PipelineShaderStageCreateInfo;

static void to_PipelineShaderStageCreateInfo(Call *call, VkPipelineShaderStageCreateInfo *out, const PipelineShaderStageCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
    chain_PipelineShaderStageCreateInfo(call, &out->pNext, &given->next);
    out->flags = (VkPipelineShaderStageCreateFlags)given->flags;
    out->stage = (VkShaderStageFlagBits)given->stage;
    out->module = given->module ? HANDLE(VkShaderModule, note(call, given->module->value)) : VK_NULL_HANDLE;
    out->pName = c_string(call, &given->name);
    if (given->specialization_info.len) {
        VkSpecializationInfo *one = call_allocate(call, 1, sizeof *one);
        to_SpecializationInfo(call, one, (const SpecializationInfo *)given->specialization_info.data);
        out->pSpecializationInfo = one;
    }
}

typedef struct {
    uint32_t flags;
    PipelineShaderStageCreateInfo stage;
    const VoluteHostRef * layout;
    const VoluteHostRef * base_pipeline_handle;
    int32_t base_pipeline_index;
} ComputePipelineCreateInfo;

static void to_ComputePipelineCreateInfo(Call *call, VkComputePipelineCreateInfo *out, const ComputePipelineCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO;
    out->flags = (VkPipelineCreateFlags)given->flags;
    to_PipelineShaderStageCreateInfo(call, &out->stage, &given->stage);
    out->layout = given->layout ? HANDLE(VkPipelineLayout, note(call, given->layout->value)) : VK_NULL_HANDLE;
    out->basePipelineHandle = given->base_pipeline_handle ? HANDLE(VkPipeline, note(call, given->base_pipeline_handle->value)) : VK_NULL_HANDLE;
    out->basePipelineIndex = given->base_pipeline_index;
}

typedef struct {
    int32_t type;
    uint32_t descriptor_count;
} DescriptorPoolSize;

static void to_DescriptorPoolSize(Call *call, VkDescriptorPoolSize *out, const DescriptorPoolSize *given) {
    memset(out, 0, sizeof *out);
    out->type = (VkDescriptorType)given->type;
    out->descriptorCount = given->descriptor_count;
}

typedef struct {
    uint32_t flags;
    uint32_t max_sets;
    VoluteSpan pool_sizes;
} DescriptorPoolCreateInfo;

static void to_DescriptorPoolCreateInfo(Call *call, VkDescriptorPoolCreateInfo *out, const DescriptorPoolCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO;
    out->flags = (VkDescriptorPoolCreateFlags)given->flags;
    out->maxSets = given->max_sets;
    if (given->pool_sizes.len) {
        VkDescriptorPoolSize *many = call_allocate(call, given->pool_sizes.len, sizeof *many);
        for (size_t i = 0; i < given->pool_sizes.len; ++i) to_DescriptorPoolSize(call, &many[i], (const DescriptorPoolSize *)given->pool_sizes.data + i);
        out->pPoolSizes = many;
    }
    if (!out->poolSizeCount) out->poolSizeCount = given->pool_sizes.len;
    if (given->pool_sizes.len && given->pool_sizes.len != out->poolSizeCount) die("VkDescriptorPoolCreateInfo", "pPoolSizes and poolSizeCount differ");
}

typedef struct {
    const VoluteHostRef * descriptor_pool;
    VoluteSpan set_layouts;
} DescriptorSetAllocateInfo;

static void to_DescriptorSetAllocateInfo(Call *call, VkDescriptorSetAllocateInfo *out, const DescriptorSetAllocateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO;
    out->descriptorPool = HANDLE(VkDescriptorPool, note(call, given->descriptor_pool->value));
    if (given->set_layouts.len) out->pSetLayouts = vk_handles(call, &given->set_layouts);
    if (!out->descriptorSetCount) out->descriptorSetCount = given->set_layouts.len;
    if (given->set_layouts.len && given->set_layouts.len != out->descriptorSetCount) die("VkDescriptorSetAllocateInfo", "pSetLayouts and descriptorSetCount differ");
}

typedef struct {
    const VoluteHostRef * sampler;
    const VoluteHostRef * image_view;
    int32_t image_layout;
} DescriptorImageInfo;

static void to_DescriptorImageInfo(Call *call, VkDescriptorImageInfo *out, const DescriptorImageInfo *given) {
    memset(out, 0, sizeof *out);
    out->sampler = given->sampler ? HANDLE(VkSampler, note(call, given->sampler->value)) : VK_NULL_HANDLE;
    out->imageView = given->image_view ? HANDLE(VkImageView, note(call, given->image_view->value)) : VK_NULL_HANDLE;
    out->imageLayout = (VkImageLayout)given->image_layout;
}

typedef struct {
    const VoluteHostRef * buffer;
    uint64_t offset;
    uint64_t range;
} DescriptorBufferInfo;

static void to_DescriptorBufferInfo(Call *call, VkDescriptorBufferInfo *out, const DescriptorBufferInfo *given) {
    memset(out, 0, sizeof *out);
    out->buffer = given->buffer ? HANDLE(VkBuffer, note(call, given->buffer->value)) : VK_NULL_HANDLE;
    out->offset = given->offset;
    out->range = given->range;
}

typedef struct {
    VoluteSpan acceleration_structures;
} WriteDescriptorSetAccelerationStructureKHR;

static void to_WriteDescriptorSetAccelerationStructureKHR(Call *call, VkWriteDescriptorSetAccelerationStructureKHR *out, const WriteDescriptorSetAccelerationStructureKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET_ACCELERATION_STRUCTURE_KHR;
    if (given->acceleration_structures.len) out->pAccelerationStructures = vk_handles(call, &given->acceleration_structures);
    if (!out->accelerationStructureCount) out->accelerationStructureCount = given->acceleration_structures.len;
    if (given->acceleration_structures.len && given->acceleration_structures.len != out->accelerationStructureCount) die("VkWriteDescriptorSetAccelerationStructureKHR", "pAccelerationStructures and accelerationStructureCount differ");
}

typedef union {
    struct {
        WriteDescriptorSetAccelerationStructureKHR it;
    } write_descriptor_set_acceleration_structure_khr;
} WriteDescriptorSetNext;

static void chain_WriteDescriptorSet(Call *call, const void **next, const VoluteSpan *links) {
    for (size_t i = 0; i < links->len; ++i) {
        const WriteDescriptorSetNext *link = (const WriteDescriptorSetNext *)links->data + i;
        switch (0) {
        case 0: {
            VkWriteDescriptorSetAccelerationStructureKHR *one = call_allocate(call, 1, sizeof *one);
            to_WriteDescriptorSetAccelerationStructureKHR(call, one, &link->write_descriptor_set_acceleration_structure_khr.it);
            next = chained_at(next, one);
            break;
        }
        }
    }
}

typedef struct {
    VoluteSpan next;
    const VoluteHostRef * dst_set;
    uint32_t dst_binding;
    uint32_t dst_array_element;
    uint32_t descriptor_count;
    int32_t descriptor_type;
    VoluteSpan image_info;
    VoluteSpan buffer_info;
    VoluteSpan texel_buffer_view;
} WriteDescriptorSet;

static void to_WriteDescriptorSet(Call *call, VkWriteDescriptorSet *out, const WriteDescriptorSet *given) {
    memset(out, 0, sizeof *out);
    size_t noted = call->noted_count;
    out->sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
    chain_WriteDescriptorSet(call, &out->pNext, &given->next);
    out->dstSet = HANDLE(VkDescriptorSet, note(call, given->dst_set->value));
    out->dstBinding = given->dst_binding;
    out->dstArrayElement = given->dst_array_element;
    out->descriptorCount = given->descriptor_count;
    out->descriptorType = (VkDescriptorType)given->descriptor_type;
    if (given->image_info.len) {
        VkDescriptorImageInfo *many = call_allocate(call, given->image_info.len, sizeof *many);
        for (size_t i = 0; i < given->image_info.len; ++i) to_DescriptorImageInfo(call, &many[i], (const DescriptorImageInfo *)given->image_info.data + i);
        out->pImageInfo = many;
    }
    if (given->image_info.len && given->image_info.len != out->descriptorCount) die("VkWriteDescriptorSet", "pImageInfo and descriptorCount differ");
    if (given->buffer_info.len) {
        VkDescriptorBufferInfo *many = call_allocate(call, given->buffer_info.len, sizeof *many);
        for (size_t i = 0; i < given->buffer_info.len; ++i) to_DescriptorBufferInfo(call, &many[i], (const DescriptorBufferInfo *)given->buffer_info.data + i);
        out->pBufferInfo = many;
    }
    if (given->buffer_info.len && given->buffer_info.len != out->descriptorCount) die("VkWriteDescriptorSet", "pBufferInfo and descriptorCount differ");
    if (given->texel_buffer_view.len) out->pTexelBufferView = vk_handles(call, &given->texel_buffer_view);
    if (given->texel_buffer_view.len && given->texel_buffer_view.len != out->descriptorCount) die("VkWriteDescriptorSet", "pTexelBufferView and descriptorCount differ");
    hold_noted(call, given->dst_set->value, noted);
}

typedef struct {
    const VoluteHostRef * src_set;
    uint32_t src_binding;
    uint32_t src_array_element;
    const VoluteHostRef * dst_set;
    uint32_t dst_binding;
    uint32_t dst_array_element;
    uint32_t descriptor_count;
} CopyDescriptorSet;

static void to_CopyDescriptorSet(Call *call, VkCopyDescriptorSet *out, const CopyDescriptorSet *given) {
    memset(out, 0, sizeof *out);
    size_t noted = call->noted_count;
    out->sType = VK_STRUCTURE_TYPE_COPY_DESCRIPTOR_SET;
    out->srcSet = HANDLE(VkDescriptorSet, note(call, given->src_set->value));
    out->srcBinding = given->src_binding;
    out->srcArrayElement = given->src_array_element;
    out->dstSet = HANDLE(VkDescriptorSet, note(call, given->dst_set->value));
    out->dstBinding = given->dst_binding;
    out->dstArrayElement = given->dst_array_element;
    out->descriptorCount = given->descriptor_count;
    hold_noted(call, given->dst_set->value, noted);
}

typedef struct {
    uint32_t flags;
    uint64_t size;
    uint32_t usage;
    int32_t sharing_mode;
    VoluteSpan queue_family_indices;
} BufferCreateInfo;

static void to_BufferCreateInfo(Call *call, VkBufferCreateInfo *out, const BufferCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO;
    out->flags = (VkBufferCreateFlags)given->flags;
    out->size = given->size;
    out->usage = (VkBufferUsageFlags)given->usage;
    out->sharingMode = (VkSharingMode)given->sharing_mode;
    out->pQueueFamilyIndices = (const uint32_t *)given->queue_family_indices.data;
    if (!out->queueFamilyIndexCount) out->queueFamilyIndexCount = given->queue_family_indices.len;
    if (given->queue_family_indices.len && given->queue_family_indices.len != out->queueFamilyIndexCount) die("VkBufferCreateInfo", "pQueueFamilyIndices and queueFamilyIndexCount differ");
}

typedef struct {
    uint32_t flags;
    uint32_t device_mask;
} MemoryAllocateFlagsInfo;

static void to_MemoryAllocateFlagsInfo(Call *call, VkMemoryAllocateFlagsInfo *out, const MemoryAllocateFlagsInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_FLAGS_INFO;
    out->flags = (VkMemoryAllocateFlags)given->flags;
    out->deviceMask = given->device_mask;
}

typedef union {
    struct {
        MemoryAllocateFlagsInfo it;
    } memory_allocate_flags_info;
} MemoryAllocateInfoNext;

static void chain_MemoryAllocateInfo(Call *call, const void **next, const VoluteSpan *links) {
    for (size_t i = 0; i < links->len; ++i) {
        const MemoryAllocateInfoNext *link = (const MemoryAllocateInfoNext *)links->data + i;
        switch (0) {
        case 0: {
            VkMemoryAllocateFlagsInfo *one = call_allocate(call, 1, sizeof *one);
            to_MemoryAllocateFlagsInfo(call, one, &link->memory_allocate_flags_info.it);
            next = chained_at(next, one);
            break;
        }
        }
    }
}

typedef struct {
    VoluteSpan next;
    uint64_t allocation_size;
    uint32_t memory_type_index;
} MemoryAllocateInfo;

static void to_MemoryAllocateInfo(Call *call, VkMemoryAllocateInfo *out, const MemoryAllocateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO;
    chain_MemoryAllocateInfo(call, &out->pNext, &given->next);
    out->allocationSize = given->allocation_size;
    out->memoryTypeIndex = given->memory_type_index;
}

typedef struct {
    uint32_t flags;
    uint32_t queue_family_index;
} CommandPoolCreateInfo;

static void to_CommandPoolCreateInfo(Call *call, VkCommandPoolCreateInfo *out, const CommandPoolCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO;
    out->flags = (VkCommandPoolCreateFlags)given->flags;
    out->queueFamilyIndex = given->queue_family_index;
}

typedef struct {
    const VoluteHostRef * command_pool;
    int32_t level;
    uint32_t command_buffer_count;
} CommandBufferAllocateInfo;

static void to_CommandBufferAllocateInfo(Call *call, VkCommandBufferAllocateInfo *out, const CommandBufferAllocateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO;
    out->commandPool = HANDLE(VkCommandPool, note(call, given->command_pool->value));
    out->level = (VkCommandBufferLevel)given->level;
    out->commandBufferCount = given->command_buffer_count;
}

typedef struct {
    uint8_t occlusion_query_enable;
    uint32_t query_flags;
    uint32_t pipeline_statistics;
} CommandBufferInheritanceInfo;

static void to_CommandBufferInheritanceInfo(Call *call, VkCommandBufferInheritanceInfo *out, const CommandBufferInheritanceInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_INHERITANCE_INFO;
    out->occlusionQueryEnable = given->occlusion_query_enable ? VK_TRUE : VK_FALSE;
    out->queryFlags = (VkQueryControlFlags)given->query_flags;
    out->pipelineStatistics = (VkQueryPipelineStatisticFlags)given->pipeline_statistics;
}

typedef struct {
    uint32_t flags;
    VoluteSpan inheritance_info;
} CommandBufferBeginInfo;

static void to_CommandBufferBeginInfo(Call *call, VkCommandBufferBeginInfo *out, const CommandBufferBeginInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO;
    out->flags = (VkCommandBufferUsageFlags)given->flags;
    if (given->inheritance_info.len) {
        VkCommandBufferInheritanceInfo *one = call_allocate(call, 1, sizeof *one);
        to_CommandBufferInheritanceInfo(call, one, (const CommandBufferInheritanceInfo *)given->inheritance_info.data);
        out->pInheritanceInfo = one;
    }
}

typedef struct {
    uint32_t width;
    uint32_t height;
    uint32_t depth;
} Extent3D;

static void to_Extent3D(Call *call, VkExtent3D *out, const Extent3D *given) {
    memset(out, 0, sizeof *out);
    out->width = given->width;
    out->height = given->height;
    out->depth = given->depth;
}

static void from_Extent3D(Extent3D *out, const VkExtent3D *given) {
    memset(out, 0, sizeof *out);
    out->width = given->width;
    out->height = given->height;
    out->depth = given->depth;
}

typedef struct {
    uint32_t flags;
    int32_t image_type;
    int32_t format;
    Extent3D extent;
    uint32_t mip_levels;
    uint32_t array_layers;
    uint32_t samples;
    int32_t tiling;
    uint32_t usage;
    int32_t sharing_mode;
    VoluteSpan queue_family_indices;
    int32_t initial_layout;
} ImageCreateInfo;

static void to_ImageCreateInfo(Call *call, VkImageCreateInfo *out, const ImageCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO;
    out->flags = (VkImageCreateFlags)given->flags;
    out->imageType = (VkImageType)given->image_type;
    out->format = (VkFormat)given->format;
    to_Extent3D(call, &out->extent, &given->extent);
    out->mipLevels = given->mip_levels;
    out->arrayLayers = given->array_layers;
    out->samples = (VkSampleCountFlagBits)given->samples;
    out->tiling = (VkImageTiling)given->tiling;
    out->usage = (VkImageUsageFlags)given->usage;
    out->sharingMode = (VkSharingMode)given->sharing_mode;
    out->pQueueFamilyIndices = (const uint32_t *)given->queue_family_indices.data;
    if (!out->queueFamilyIndexCount) out->queueFamilyIndexCount = given->queue_family_indices.len;
    if (given->queue_family_indices.len && given->queue_family_indices.len != out->queueFamilyIndexCount) die("VkImageCreateInfo", "pQueueFamilyIndices and queueFamilyIndexCount differ");
    out->initialLayout = (VkImageLayout)given->initial_layout;
}

typedef struct {
    int32_t r;
    int32_t g;
    int32_t b;
    int32_t a;
} ComponentMapping;

static void to_ComponentMapping(Call *call, VkComponentMapping *out, const ComponentMapping *given) {
    memset(out, 0, sizeof *out);
    out->r = (VkComponentSwizzle)given->r;
    out->g = (VkComponentSwizzle)given->g;
    out->b = (VkComponentSwizzle)given->b;
    out->a = (VkComponentSwizzle)given->a;
}

typedef struct {
    uint32_t aspect_mask;
    uint32_t base_mip_level;
    uint32_t level_count;
    uint32_t base_array_layer;
    uint32_t layer_count;
} ImageSubresourceRange;

static void to_ImageSubresourceRange(Call *call, VkImageSubresourceRange *out, const ImageSubresourceRange *given) {
    memset(out, 0, sizeof *out);
    out->aspectMask = (VkImageAspectFlags)given->aspect_mask;
    out->baseMipLevel = given->base_mip_level;
    out->levelCount = given->level_count;
    out->baseArrayLayer = given->base_array_layer;
    out->layerCount = given->layer_count;
}

typedef struct {
    uint32_t flags;
    const VoluteHostRef * image;
    int32_t view_type;
    int32_t format;
    ComponentMapping components;
    ImageSubresourceRange subresource_range;
} ImageViewCreateInfo;

static void to_ImageViewCreateInfo(Call *call, VkImageViewCreateInfo *out, const ImageViewCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO;
    out->flags = (VkImageViewCreateFlags)given->flags;
    out->image = HANDLE(VkImage, note(call, given->image->value));
    out->viewType = (VkImageViewType)given->view_type;
    out->format = (VkFormat)given->format;
    to_ComponentMapping(call, &out->components, &given->components);
    to_ImageSubresourceRange(call, &out->subresourceRange, &given->subresource_range);
}

typedef struct {
    uint32_t flags;
    int32_t mag_filter;
    int32_t min_filter;
    int32_t mipmap_mode;
    int32_t address_mode_u;
    int32_t address_mode_v;
    int32_t address_mode_w;
    float mip_lod_bias;
    uint8_t anisotropy_enable;
    float max_anisotropy;
    uint8_t compare_enable;
    int32_t compare_op;
    float min_lod;
    float max_lod;
    int32_t border_color;
    uint8_t unnormalized_coordinates;
} SamplerCreateInfo;

static void to_SamplerCreateInfo(Call *call, VkSamplerCreateInfo *out, const SamplerCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO;
    out->flags = (VkSamplerCreateFlags)given->flags;
    out->magFilter = (VkFilter)given->mag_filter;
    out->minFilter = (VkFilter)given->min_filter;
    out->mipmapMode = (VkSamplerMipmapMode)given->mipmap_mode;
    out->addressModeU = (VkSamplerAddressMode)given->address_mode_u;
    out->addressModeV = (VkSamplerAddressMode)given->address_mode_v;
    out->addressModeW = (VkSamplerAddressMode)given->address_mode_w;
    out->mipLodBias = given->mip_lod_bias;
    out->anisotropyEnable = given->anisotropy_enable ? VK_TRUE : VK_FALSE;
    out->maxAnisotropy = given->max_anisotropy;
    out->compareEnable = given->compare_enable ? VK_TRUE : VK_FALSE;
    out->compareOp = (VkCompareOp)given->compare_op;
    out->minLod = given->min_lod;
    out->maxLod = given->max_lod;
    out->borderColor = (VkBorderColor)given->border_color;
    out->unnormalizedCoordinates = given->unnormalized_coordinates ? VK_TRUE : VK_FALSE;
}

typedef struct {
    uint64_t src_stage_mask;
    uint64_t src_access_mask;
    uint64_t dst_stage_mask;
    uint64_t dst_access_mask;
} MemoryBarrier2;

static void to_MemoryBarrier2(Call *call, VkMemoryBarrier2 *out, const MemoryBarrier2 *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2;
    out->srcStageMask = (VkPipelineStageFlags2)given->src_stage_mask;
    out->srcAccessMask = (VkAccessFlags2)given->src_access_mask;
    out->dstStageMask = (VkPipelineStageFlags2)given->dst_stage_mask;
    out->dstAccessMask = (VkAccessFlags2)given->dst_access_mask;
}

typedef struct {
    uint64_t src_stage_mask;
    uint64_t src_access_mask;
    uint64_t dst_stage_mask;
    uint64_t dst_access_mask;
    uint32_t src_queue_family_index;
    uint32_t dst_queue_family_index;
    const VoluteHostRef * buffer;
    uint64_t offset;
    uint64_t size;
} BufferMemoryBarrier2;

static void to_BufferMemoryBarrier2(Call *call, VkBufferMemoryBarrier2 *out, const BufferMemoryBarrier2 *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER_2;
    out->srcStageMask = (VkPipelineStageFlags2)given->src_stage_mask;
    out->srcAccessMask = (VkAccessFlags2)given->src_access_mask;
    out->dstStageMask = (VkPipelineStageFlags2)given->dst_stage_mask;
    out->dstAccessMask = (VkAccessFlags2)given->dst_access_mask;
    out->srcQueueFamilyIndex = given->src_queue_family_index;
    out->dstQueueFamilyIndex = given->dst_queue_family_index;
    out->buffer = HANDLE(VkBuffer, note(call, given->buffer->value));
    out->offset = given->offset;
    out->size = given->size;
}

typedef struct {
    uint64_t src_stage_mask;
    uint64_t src_access_mask;
    uint64_t dst_stage_mask;
    uint64_t dst_access_mask;
    int32_t old_layout;
    int32_t new_layout;
    uint32_t src_queue_family_index;
    uint32_t dst_queue_family_index;
    const VoluteHostRef * image;
    ImageSubresourceRange subresource_range;
} ImageMemoryBarrier2;

static void to_ImageMemoryBarrier2(Call *call, VkImageMemoryBarrier2 *out, const ImageMemoryBarrier2 *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2;
    out->srcStageMask = (VkPipelineStageFlags2)given->src_stage_mask;
    out->srcAccessMask = (VkAccessFlags2)given->src_access_mask;
    out->dstStageMask = (VkPipelineStageFlags2)given->dst_stage_mask;
    out->dstAccessMask = (VkAccessFlags2)given->dst_access_mask;
    out->oldLayout = (VkImageLayout)given->old_layout;
    out->newLayout = (VkImageLayout)given->new_layout;
    out->srcQueueFamilyIndex = given->src_queue_family_index;
    out->dstQueueFamilyIndex = given->dst_queue_family_index;
    out->image = HANDLE(VkImage, note(call, given->image->value));
    to_ImageSubresourceRange(call, &out->subresourceRange, &given->subresource_range);
}

typedef struct {
    uint32_t dependency_flags;
    VoluteSpan memory_barriers;
    VoluteSpan buffer_memory_barriers;
    VoluteSpan image_memory_barriers;
} DependencyInfo;

static void to_DependencyInfo(Call *call, VkDependencyInfo *out, const DependencyInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO;
    out->dependencyFlags = (VkDependencyFlags)given->dependency_flags;
    if (given->memory_barriers.len) {
        VkMemoryBarrier2 *many = call_allocate(call, given->memory_barriers.len, sizeof *many);
        for (size_t i = 0; i < given->memory_barriers.len; ++i) to_MemoryBarrier2(call, &many[i], (const MemoryBarrier2 *)given->memory_barriers.data + i);
        out->pMemoryBarriers = many;
    }
    if (!out->memoryBarrierCount) out->memoryBarrierCount = given->memory_barriers.len;
    if (given->memory_barriers.len && given->memory_barriers.len != out->memoryBarrierCount) die("VkDependencyInfo", "pMemoryBarriers and memoryBarrierCount differ");
    if (given->buffer_memory_barriers.len) {
        VkBufferMemoryBarrier2 *many = call_allocate(call, given->buffer_memory_barriers.len, sizeof *many);
        for (size_t i = 0; i < given->buffer_memory_barriers.len; ++i) to_BufferMemoryBarrier2(call, &many[i], (const BufferMemoryBarrier2 *)given->buffer_memory_barriers.data + i);
        out->pBufferMemoryBarriers = many;
    }
    if (!out->bufferMemoryBarrierCount) out->bufferMemoryBarrierCount = given->buffer_memory_barriers.len;
    if (given->buffer_memory_barriers.len && given->buffer_memory_barriers.len != out->bufferMemoryBarrierCount) die("VkDependencyInfo", "pBufferMemoryBarriers and bufferMemoryBarrierCount differ");
    if (given->image_memory_barriers.len) {
        VkImageMemoryBarrier2 *many = call_allocate(call, given->image_memory_barriers.len, sizeof *many);
        for (size_t i = 0; i < given->image_memory_barriers.len; ++i) to_ImageMemoryBarrier2(call, &many[i], (const ImageMemoryBarrier2 *)given->image_memory_barriers.data + i);
        out->pImageMemoryBarriers = many;
    }
    if (!out->imageMemoryBarrierCount) out->imageMemoryBarrierCount = given->image_memory_barriers.len;
    if (given->image_memory_barriers.len && given->image_memory_barriers.len != out->imageMemoryBarrierCount) die("VkDependencyInfo", "pImageMemoryBarriers and imageMemoryBarrierCount differ");
}

typedef struct {
    uint64_t src_offset;
    uint64_t dst_offset;
    uint64_t size;
} BufferCopy;

static void to_BufferCopy(Call *call, VkBufferCopy *out, const BufferCopy *given) {
    memset(out, 0, sizeof *out);
    out->srcOffset = given->src_offset;
    out->dstOffset = given->dst_offset;
    out->size = given->size;
}

typedef struct {
    uint32_t aspect_mask;
    uint32_t mip_level;
    uint32_t base_array_layer;
    uint32_t layer_count;
} ImageSubresourceLayers;

static void to_ImageSubresourceLayers(Call *call, VkImageSubresourceLayers *out, const ImageSubresourceLayers *given) {
    memset(out, 0, sizeof *out);
    out->aspectMask = (VkImageAspectFlags)given->aspect_mask;
    out->mipLevel = given->mip_level;
    out->baseArrayLayer = given->base_array_layer;
    out->layerCount = given->layer_count;
}

typedef struct {
    int32_t x;
    int32_t y;
    int32_t z;
} Offset3D;

static void to_Offset3D(Call *call, VkOffset3D *out, const Offset3D *given) {
    memset(out, 0, sizeof *out);
    out->x = given->x;
    out->y = given->y;
    out->z = given->z;
}

typedef struct {
    ImageSubresourceLayers src_subresource;
    Offset3D src_offset;
    ImageSubresourceLayers dst_subresource;
    Offset3D dst_offset;
    Extent3D extent;
} ImageCopy;

static void to_ImageCopy(Call *call, VkImageCopy *out, const ImageCopy *given) {
    memset(out, 0, sizeof *out);
    to_ImageSubresourceLayers(call, &out->srcSubresource, &given->src_subresource);
    to_Offset3D(call, &out->srcOffset, &given->src_offset);
    to_ImageSubresourceLayers(call, &out->dstSubresource, &given->dst_subresource);
    to_Offset3D(call, &out->dstOffset, &given->dst_offset);
    to_Extent3D(call, &out->extent, &given->extent);
}

typedef struct {
    uint64_t buffer_offset;
    uint32_t buffer_row_length;
    uint32_t buffer_image_height;
    ImageSubresourceLayers image_subresource;
    Offset3D image_offset;
    Extent3D image_extent;
} BufferImageCopy;

static void to_BufferImageCopy(Call *call, VkBufferImageCopy *out, const BufferImageCopy *given) {
    memset(out, 0, sizeof *out);
    out->bufferOffset = given->buffer_offset;
    out->bufferRowLength = given->buffer_row_length;
    out->bufferImageHeight = given->buffer_image_height;
    to_ImageSubresourceLayers(call, &out->imageSubresource, &given->image_subresource);
    to_Offset3D(call, &out->imageOffset, &given->image_offset);
    to_Extent3D(call, &out->imageExtent, &given->image_extent);
}

typedef struct {
    uint32_t binding;
    uint32_t stride;
    int32_t input_rate;
} VertexInputBindingDescription;

static void to_VertexInputBindingDescription(Call *call, VkVertexInputBindingDescription *out, const VertexInputBindingDescription *given) {
    memset(out, 0, sizeof *out);
    out->binding = given->binding;
    out->stride = given->stride;
    out->inputRate = (VkVertexInputRate)given->input_rate;
}

typedef struct {
    uint32_t location;
    uint32_t binding;
    int32_t format;
    uint32_t offset;
} VertexInputAttributeDescription;

static void to_VertexInputAttributeDescription(Call *call, VkVertexInputAttributeDescription *out, const VertexInputAttributeDescription *given) {
    memset(out, 0, sizeof *out);
    out->location = given->location;
    out->binding = given->binding;
    out->format = (VkFormat)given->format;
    out->offset = given->offset;
}

typedef struct {
    uint32_t flags;
    VoluteSpan vertex_binding_descriptions;
    VoluteSpan vertex_attribute_descriptions;
} PipelineVertexInputStateCreateInfo;

static void to_PipelineVertexInputStateCreateInfo(Call *call, VkPipelineVertexInputStateCreateInfo *out, const PipelineVertexInputStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO;
    out->flags = (VkPipelineVertexInputStateCreateFlags)given->flags;
    if (given->vertex_binding_descriptions.len) {
        VkVertexInputBindingDescription *many = call_allocate(call, given->vertex_binding_descriptions.len, sizeof *many);
        for (size_t i = 0; i < given->vertex_binding_descriptions.len; ++i) to_VertexInputBindingDescription(call, &many[i], (const VertexInputBindingDescription *)given->vertex_binding_descriptions.data + i);
        out->pVertexBindingDescriptions = many;
    }
    if (!out->vertexBindingDescriptionCount) out->vertexBindingDescriptionCount = given->vertex_binding_descriptions.len;
    if (given->vertex_binding_descriptions.len && given->vertex_binding_descriptions.len != out->vertexBindingDescriptionCount) die("VkPipelineVertexInputStateCreateInfo", "pVertexBindingDescriptions and vertexBindingDescriptionCount differ");
    if (given->vertex_attribute_descriptions.len) {
        VkVertexInputAttributeDescription *many = call_allocate(call, given->vertex_attribute_descriptions.len, sizeof *many);
        for (size_t i = 0; i < given->vertex_attribute_descriptions.len; ++i) to_VertexInputAttributeDescription(call, &many[i], (const VertexInputAttributeDescription *)given->vertex_attribute_descriptions.data + i);
        out->pVertexAttributeDescriptions = many;
    }
    if (!out->vertexAttributeDescriptionCount) out->vertexAttributeDescriptionCount = given->vertex_attribute_descriptions.len;
    if (given->vertex_attribute_descriptions.len && given->vertex_attribute_descriptions.len != out->vertexAttributeDescriptionCount) die("VkPipelineVertexInputStateCreateInfo", "pVertexAttributeDescriptions and vertexAttributeDescriptionCount differ");
}

typedef struct {
    uint32_t flags;
    int32_t topology;
    uint8_t primitive_restart_enable;
} PipelineInputAssemblyStateCreateInfo;

static void to_PipelineInputAssemblyStateCreateInfo(Call *call, VkPipelineInputAssemblyStateCreateInfo *out, const PipelineInputAssemblyStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO;
    out->flags = (VkPipelineInputAssemblyStateCreateFlags)given->flags;
    out->topology = (VkPrimitiveTopology)given->topology;
    out->primitiveRestartEnable = given->primitive_restart_enable ? VK_TRUE : VK_FALSE;
}

typedef struct {
    uint32_t flags;
    uint32_t patch_control_points;
} PipelineTessellationStateCreateInfo;

static void to_PipelineTessellationStateCreateInfo(Call *call, VkPipelineTessellationStateCreateInfo *out, const PipelineTessellationStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_TESSELLATION_STATE_CREATE_INFO;
    out->flags = (VkPipelineTessellationStateCreateFlags)given->flags;
    out->patchControlPoints = given->patch_control_points;
}

typedef struct {
    float x;
    float y;
    float width;
    float height;
    float min_depth;
    float max_depth;
} Viewport;

static void to_Viewport(Call *call, VkViewport *out, const Viewport *given) {
    memset(out, 0, sizeof *out);
    out->x = given->x;
    out->y = given->y;
    out->width = given->width;
    out->height = given->height;
    out->minDepth = given->min_depth;
    out->maxDepth = given->max_depth;
}

typedef struct {
    int32_t x;
    int32_t y;
} Offset2D;

static void to_Offset2D(Call *call, VkOffset2D *out, const Offset2D *given) {
    memset(out, 0, sizeof *out);
    out->x = given->x;
    out->y = given->y;
}

typedef struct {
    uint32_t width;
    uint32_t height;
} Extent2D;

static void to_Extent2D(Call *call, VkExtent2D *out, const Extent2D *given) {
    memset(out, 0, sizeof *out);
    out->width = given->width;
    out->height = given->height;
}

typedef struct {
    Offset2D offset;
    Extent2D extent;
} Rect2D;

static void to_Rect2D(Call *call, VkRect2D *out, const Rect2D *given) {
    memset(out, 0, sizeof *out);
    to_Offset2D(call, &out->offset, &given->offset);
    to_Extent2D(call, &out->extent, &given->extent);
}

typedef struct {
    uint32_t flags;
    uint32_t viewport_count;
    VoluteSpan viewports;
    uint32_t scissor_count;
    VoluteSpan scissors;
} PipelineViewportStateCreateInfo;

static void to_PipelineViewportStateCreateInfo(Call *call, VkPipelineViewportStateCreateInfo *out, const PipelineViewportStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO;
    out->flags = (VkPipelineViewportStateCreateFlags)given->flags;
    out->viewportCount = given->viewport_count;
    if (given->viewports.len) {
        VkViewport *many = call_allocate(call, given->viewports.len, sizeof *many);
        for (size_t i = 0; i < given->viewports.len; ++i) to_Viewport(call, &many[i], (const Viewport *)given->viewports.data + i);
        out->pViewports = many;
    }
    if (given->viewports.len && given->viewports.len != out->viewportCount) die("VkPipelineViewportStateCreateInfo", "pViewports and viewportCount differ");
    out->scissorCount = given->scissor_count;
    if (given->scissors.len) {
        VkRect2D *many = call_allocate(call, given->scissors.len, sizeof *many);
        for (size_t i = 0; i < given->scissors.len; ++i) to_Rect2D(call, &many[i], (const Rect2D *)given->scissors.data + i);
        out->pScissors = many;
    }
    if (given->scissors.len && given->scissors.len != out->scissorCount) die("VkPipelineViewportStateCreateInfo", "pScissors and scissorCount differ");
}

typedef struct {
    uint32_t flags;
    uint8_t depth_clamp_enable;
    uint8_t rasterizer_discard_enable;
    int32_t polygon_mode;
    uint32_t cull_mode;
    int32_t front_face;
    uint8_t depth_bias_enable;
    float depth_bias_constant_factor;
    float depth_bias_clamp;
    float depth_bias_slope_factor;
    float line_width;
} PipelineRasterizationStateCreateInfo;

static void to_PipelineRasterizationStateCreateInfo(Call *call, VkPipelineRasterizationStateCreateInfo *out, const PipelineRasterizationStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO;
    out->flags = (VkPipelineRasterizationStateCreateFlags)given->flags;
    out->depthClampEnable = given->depth_clamp_enable ? VK_TRUE : VK_FALSE;
    out->rasterizerDiscardEnable = given->rasterizer_discard_enable ? VK_TRUE : VK_FALSE;
    out->polygonMode = (VkPolygonMode)given->polygon_mode;
    out->cullMode = (VkCullModeFlags)given->cull_mode;
    out->frontFace = (VkFrontFace)given->front_face;
    out->depthBiasEnable = given->depth_bias_enable ? VK_TRUE : VK_FALSE;
    out->depthBiasConstantFactor = given->depth_bias_constant_factor;
    out->depthBiasClamp = given->depth_bias_clamp;
    out->depthBiasSlopeFactor = given->depth_bias_slope_factor;
    out->lineWidth = given->line_width;
}

typedef struct {
    uint32_t flags;
    uint32_t rasterization_samples;
    uint8_t sample_shading_enable;
    float min_sample_shading;
    uint8_t alpha_to_coverage_enable;
    uint8_t alpha_to_one_enable;
} PipelineMultisampleStateCreateInfo;

static void to_PipelineMultisampleStateCreateInfo(Call *call, VkPipelineMultisampleStateCreateInfo *out, const PipelineMultisampleStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO;
    out->flags = (VkPipelineMultisampleStateCreateFlags)given->flags;
    out->rasterizationSamples = (VkSampleCountFlagBits)given->rasterization_samples;
    out->sampleShadingEnable = given->sample_shading_enable ? VK_TRUE : VK_FALSE;
    out->minSampleShading = given->min_sample_shading;
    out->alphaToCoverageEnable = given->alpha_to_coverage_enable ? VK_TRUE : VK_FALSE;
    out->alphaToOneEnable = given->alpha_to_one_enable ? VK_TRUE : VK_FALSE;
}

typedef struct {
    int32_t fail_op;
    int32_t pass_op;
    int32_t depth_fail_op;
    int32_t compare_op;
    uint32_t compare_mask;
    uint32_t write_mask;
    uint32_t reference;
} StencilOpState;

static void to_StencilOpState(Call *call, VkStencilOpState *out, const StencilOpState *given) {
    memset(out, 0, sizeof *out);
    out->failOp = (VkStencilOp)given->fail_op;
    out->passOp = (VkStencilOp)given->pass_op;
    out->depthFailOp = (VkStencilOp)given->depth_fail_op;
    out->compareOp = (VkCompareOp)given->compare_op;
    out->compareMask = given->compare_mask;
    out->writeMask = given->write_mask;
    out->reference = given->reference;
}

typedef struct {
    uint32_t flags;
    uint8_t depth_test_enable;
    uint8_t depth_write_enable;
    int32_t depth_compare_op;
    uint8_t depth_bounds_test_enable;
    uint8_t stencil_test_enable;
    StencilOpState front;
    StencilOpState back;
    float min_depth_bounds;
    float max_depth_bounds;
} PipelineDepthStencilStateCreateInfo;

static void to_PipelineDepthStencilStateCreateInfo(Call *call, VkPipelineDepthStencilStateCreateInfo *out, const PipelineDepthStencilStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO;
    out->flags = (VkPipelineDepthStencilStateCreateFlags)given->flags;
    out->depthTestEnable = given->depth_test_enable ? VK_TRUE : VK_FALSE;
    out->depthWriteEnable = given->depth_write_enable ? VK_TRUE : VK_FALSE;
    out->depthCompareOp = (VkCompareOp)given->depth_compare_op;
    out->depthBoundsTestEnable = given->depth_bounds_test_enable ? VK_TRUE : VK_FALSE;
    out->stencilTestEnable = given->stencil_test_enable ? VK_TRUE : VK_FALSE;
    to_StencilOpState(call, &out->front, &given->front);
    to_StencilOpState(call, &out->back, &given->back);
    out->minDepthBounds = given->min_depth_bounds;
    out->maxDepthBounds = given->max_depth_bounds;
}

typedef struct {
    uint8_t blend_enable;
    int32_t src_color_blend_factor;
    int32_t dst_color_blend_factor;
    int32_t color_blend_op;
    int32_t src_alpha_blend_factor;
    int32_t dst_alpha_blend_factor;
    int32_t alpha_blend_op;
    uint32_t color_write_mask;
} PipelineColorBlendAttachmentState;

static void to_PipelineColorBlendAttachmentState(Call *call, VkPipelineColorBlendAttachmentState *out, const PipelineColorBlendAttachmentState *given) {
    memset(out, 0, sizeof *out);
    out->blendEnable = given->blend_enable ? VK_TRUE : VK_FALSE;
    out->srcColorBlendFactor = (VkBlendFactor)given->src_color_blend_factor;
    out->dstColorBlendFactor = (VkBlendFactor)given->dst_color_blend_factor;
    out->colorBlendOp = (VkBlendOp)given->color_blend_op;
    out->srcAlphaBlendFactor = (VkBlendFactor)given->src_alpha_blend_factor;
    out->dstAlphaBlendFactor = (VkBlendFactor)given->dst_alpha_blend_factor;
    out->alphaBlendOp = (VkBlendOp)given->alpha_blend_op;
    out->colorWriteMask = (VkColorComponentFlags)given->color_write_mask;
}

typedef struct {
    uint32_t flags;
    uint8_t logic_op_enable;
    int32_t logic_op;
    uint32_t attachment_count;
    VoluteSpan attachments;
    float blend_constants[4];
} PipelineColorBlendStateCreateInfo;

static void to_PipelineColorBlendStateCreateInfo(Call *call, VkPipelineColorBlendStateCreateInfo *out, const PipelineColorBlendStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO;
    out->flags = (VkPipelineColorBlendStateCreateFlags)given->flags;
    out->logicOpEnable = given->logic_op_enable ? VK_TRUE : VK_FALSE;
    out->logicOp = (VkLogicOp)given->logic_op;
    out->attachmentCount = given->attachment_count;
    if (given->attachments.len) {
        VkPipelineColorBlendAttachmentState *many = call_allocate(call, given->attachments.len, sizeof *many);
        for (size_t i = 0; i < given->attachments.len; ++i) to_PipelineColorBlendAttachmentState(call, &many[i], (const PipelineColorBlendAttachmentState *)given->attachments.data + i);
        out->pAttachments = many;
    }
    if (given->attachments.len && given->attachments.len != out->attachmentCount) die("VkPipelineColorBlendStateCreateInfo", "pAttachments and attachmentCount differ");
    memcpy(out->blendConstants, given->blend_constants, sizeof out->blendConstants);
}

typedef struct {
    uint32_t flags;
    VoluteSpan dynamic_states;
} PipelineDynamicStateCreateInfo;

static void to_PipelineDynamicStateCreateInfo(Call *call, VkPipelineDynamicStateCreateInfo *out, const PipelineDynamicStateCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO;
    out->flags = (VkPipelineDynamicStateCreateFlags)given->flags;
    out->pDynamicStates = (const VkDynamicState *)given->dynamic_states.data;
    if (!out->dynamicStateCount) out->dynamicStateCount = given->dynamic_states.len;
    if (given->dynamic_states.len && given->dynamic_states.len != out->dynamicStateCount) die("VkPipelineDynamicStateCreateInfo", "pDynamicStates and dynamicStateCount differ");
}

typedef struct {
    uint32_t view_mask;
    VoluteSpan color_attachment_formats;
    int32_t depth_attachment_format;
    int32_t stencil_attachment_format;
} PipelineRenderingCreateInfo;

static void to_PipelineRenderingCreateInfo(Call *call, VkPipelineRenderingCreateInfo *out, const PipelineRenderingCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO;
    out->viewMask = given->view_mask;
    out->pColorAttachmentFormats = (const VkFormat *)given->color_attachment_formats.data;
    if (!out->colorAttachmentCount) out->colorAttachmentCount = given->color_attachment_formats.len;
    if (given->color_attachment_formats.len && given->color_attachment_formats.len != out->colorAttachmentCount) die("VkPipelineRenderingCreateInfo", "pColorAttachmentFormats and colorAttachmentCount differ");
    out->depthAttachmentFormat = (VkFormat)given->depth_attachment_format;
    out->stencilAttachmentFormat = (VkFormat)given->stencil_attachment_format;
}

typedef union {
    struct {
        PipelineRenderingCreateInfo it;
    } pipeline_rendering_create_info;
} GraphicsPipelineCreateInfoNext;

static void chain_GraphicsPipelineCreateInfo(Call *call, const void **next, const VoluteSpan *links) {
    for (size_t i = 0; i < links->len; ++i) {
        const GraphicsPipelineCreateInfoNext *link = (const GraphicsPipelineCreateInfoNext *)links->data + i;
        switch (0) {
        case 0: {
            VkPipelineRenderingCreateInfo *one = call_allocate(call, 1, sizeof *one);
            to_PipelineRenderingCreateInfo(call, one, &link->pipeline_rendering_create_info.it);
            next = chained_at(next, one);
            break;
        }
        }
    }
}

typedef struct {
    VoluteSpan next;
    uint32_t flags;
    uint32_t stage_count;
    VoluteSpan stages;
    VoluteSpan vertex_input_state;
    VoluteSpan input_assembly_state;
    VoluteSpan tessellation_state;
    VoluteSpan viewport_state;
    VoluteSpan rasterization_state;
    VoluteSpan multisample_state;
    VoluteSpan depth_stencil_state;
    VoluteSpan color_blend_state;
    VoluteSpan dynamic_state;
    const VoluteHostRef * layout;
    const VoluteHostRef * base_pipeline_handle;
    int32_t base_pipeline_index;
} GraphicsPipelineCreateInfo;

static void to_GraphicsPipelineCreateInfo(Call *call, VkGraphicsPipelineCreateInfo *out, const GraphicsPipelineCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO;
    chain_GraphicsPipelineCreateInfo(call, &out->pNext, &given->next);
    out->flags = (VkPipelineCreateFlags)given->flags;
    out->stageCount = given->stage_count;
    if (given->stages.len) {
        VkPipelineShaderStageCreateInfo *many = call_allocate(call, given->stages.len, sizeof *many);
        for (size_t i = 0; i < given->stages.len; ++i) to_PipelineShaderStageCreateInfo(call, &many[i], (const PipelineShaderStageCreateInfo *)given->stages.data + i);
        out->pStages = many;
    }
    if (given->stages.len && given->stages.len != out->stageCount) die("VkGraphicsPipelineCreateInfo", "pStages and stageCount differ");
    if (given->vertex_input_state.len) {
        VkPipelineVertexInputStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineVertexInputStateCreateInfo(call, one, (const PipelineVertexInputStateCreateInfo *)given->vertex_input_state.data);
        out->pVertexInputState = one;
    }
    if (given->input_assembly_state.len) {
        VkPipelineInputAssemblyStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineInputAssemblyStateCreateInfo(call, one, (const PipelineInputAssemblyStateCreateInfo *)given->input_assembly_state.data);
        out->pInputAssemblyState = one;
    }
    if (given->tessellation_state.len) {
        VkPipelineTessellationStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineTessellationStateCreateInfo(call, one, (const PipelineTessellationStateCreateInfo *)given->tessellation_state.data);
        out->pTessellationState = one;
    }
    if (given->viewport_state.len) {
        VkPipelineViewportStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineViewportStateCreateInfo(call, one, (const PipelineViewportStateCreateInfo *)given->viewport_state.data);
        out->pViewportState = one;
    }
    if (given->rasterization_state.len) {
        VkPipelineRasterizationStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineRasterizationStateCreateInfo(call, one, (const PipelineRasterizationStateCreateInfo *)given->rasterization_state.data);
        out->pRasterizationState = one;
    }
    if (given->multisample_state.len) {
        VkPipelineMultisampleStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineMultisampleStateCreateInfo(call, one, (const PipelineMultisampleStateCreateInfo *)given->multisample_state.data);
        out->pMultisampleState = one;
    }
    if (given->depth_stencil_state.len) {
        VkPipelineDepthStencilStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineDepthStencilStateCreateInfo(call, one, (const PipelineDepthStencilStateCreateInfo *)given->depth_stencil_state.data);
        out->pDepthStencilState = one;
    }
    if (given->color_blend_state.len) {
        VkPipelineColorBlendStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineColorBlendStateCreateInfo(call, one, (const PipelineColorBlendStateCreateInfo *)given->color_blend_state.data);
        out->pColorBlendState = one;
    }
    if (given->dynamic_state.len) {
        VkPipelineDynamicStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineDynamicStateCreateInfo(call, one, (const PipelineDynamicStateCreateInfo *)given->dynamic_state.data);
        out->pDynamicState = one;
    }
    out->layout = given->layout ? HANDLE(VkPipelineLayout, note(call, given->layout->value)) : VK_NULL_HANDLE;
    out->basePipelineHandle = given->base_pipeline_handle ? HANDLE(VkPipeline, note(call, given->base_pipeline_handle->value)) : VK_NULL_HANDLE;
    out->basePipelineIndex = given->base_pipeline_index;
}

typedef union {
    uint32_t tag;
    struct {
        uint32_t tag;
        float float_32[4];
    } float_32;
    struct {
        uint32_t tag;
        int32_t int_32[4];
    } int_32;
    struct {
        uint32_t tag;
        uint32_t uint_32[4];
    } uint_32;
} ClearColorValue;

static void to_ClearColorValue(Call *call, VkClearColorValue *out, const ClearColorValue *given) {
    memset(out, 0, sizeof *out);
    switch (given->tag) {
    case 0:
        memcpy(out->float32, given->float_32.float_32, sizeof out->float32);
        break;
    case 1:
        memcpy(out->int32, given->int_32.int_32, sizeof out->int32);
        break;
    case 2:
        memcpy(out->uint32, given->uint_32.uint_32, sizeof out->uint32);
        break;
    }
}

typedef struct {
    float depth;
    uint32_t stencil;
} ClearDepthStencilValue;

static void to_ClearDepthStencilValue(Call *call, VkClearDepthStencilValue *out, const ClearDepthStencilValue *given) {
    memset(out, 0, sizeof *out);
    out->depth = given->depth;
    out->stencil = given->stencil;
}

typedef union {
    uint32_t tag;
    struct {
        uint32_t tag;
        ClearColorValue color;
    } color;
    struct {
        uint32_t tag;
        ClearDepthStencilValue depth_stencil;
    } depth_stencil;
} ClearValue;

static void to_ClearValue(Call *call, VkClearValue *out, const ClearValue *given) {
    memset(out, 0, sizeof *out);
    switch (given->tag) {
    case 0:
        to_ClearColorValue(call, &out->color, &given->color.color);
        break;
    case 1:
        to_ClearDepthStencilValue(call, &out->depthStencil, &given->depth_stencil.depth_stencil);
        break;
    }
}

typedef struct {
    const VoluteHostRef * image_view;
    int32_t image_layout;
    uint32_t resolve_mode;
    const VoluteHostRef * resolve_image_view;
    int32_t resolve_image_layout;
    int32_t load_op;
    int32_t store_op;
    ClearValue clear_value;
} RenderingAttachmentInfo;

static void to_RenderingAttachmentInfo(Call *call, VkRenderingAttachmentInfo *out, const RenderingAttachmentInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO;
    out->imageView = given->image_view ? HANDLE(VkImageView, note(call, given->image_view->value)) : VK_NULL_HANDLE;
    out->imageLayout = (VkImageLayout)given->image_layout;
    out->resolveMode = (VkResolveModeFlagBits)given->resolve_mode;
    out->resolveImageView = given->resolve_image_view ? HANDLE(VkImageView, note(call, given->resolve_image_view->value)) : VK_NULL_HANDLE;
    out->resolveImageLayout = (VkImageLayout)given->resolve_image_layout;
    out->loadOp = (VkAttachmentLoadOp)given->load_op;
    out->storeOp = (VkAttachmentStoreOp)given->store_op;
    to_ClearValue(call, &out->clearValue, &given->clear_value);
}

typedef struct {
    uint32_t flags;
    Rect2D render_area;
    uint32_t layer_count;
    uint32_t view_mask;
    VoluteSpan color_attachments;
    VoluteSpan depth_attachment;
    VoluteSpan stencil_attachment;
} RenderingInfo;

static void to_RenderingInfo(Call *call, VkRenderingInfo *out, const RenderingInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_RENDERING_INFO;
    out->flags = (VkRenderingFlags)given->flags;
    to_Rect2D(call, &out->renderArea, &given->render_area);
    out->layerCount = given->layer_count;
    out->viewMask = given->view_mask;
    if (given->color_attachments.len) {
        VkRenderingAttachmentInfo *many = call_allocate(call, given->color_attachments.len, sizeof *many);
        for (size_t i = 0; i < given->color_attachments.len; ++i) to_RenderingAttachmentInfo(call, &many[i], (const RenderingAttachmentInfo *)given->color_attachments.data + i);
        out->pColorAttachments = many;
    }
    if (!out->colorAttachmentCount) out->colorAttachmentCount = given->color_attachments.len;
    if (given->color_attachments.len && given->color_attachments.len != out->colorAttachmentCount) die("VkRenderingInfo", "pColorAttachments and colorAttachmentCount differ");
    if (given->depth_attachment.len) {
        VkRenderingAttachmentInfo *one = call_allocate(call, 1, sizeof *one);
        to_RenderingAttachmentInfo(call, one, (const RenderingAttachmentInfo *)given->depth_attachment.data);
        out->pDepthAttachment = one;
    }
    if (given->stencil_attachment.len) {
        VkRenderingAttachmentInfo *one = call_allocate(call, 1, sizeof *one);
        to_RenderingAttachmentInfo(call, one, (const RenderingAttachmentInfo *)given->stencil_attachment.data);
        out->pStencilAttachment = one;
    }
}

typedef struct {
    const VoluteHostRef * buffer;
} BufferDeviceAddressInfo;

static void to_BufferDeviceAddressInfo(Call *call, VkBufferDeviceAddressInfo *out, const BufferDeviceAddressInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO;
    out->buffer = HANDLE(VkBuffer, note(call, given->buffer->value));
}

typedef struct {
    uint32_t create_flags;
    const VoluteHostRef * buffer;
    uint64_t offset;
    uint64_t size;
    int32_t type;
    DeviceAddress device_address;
} AccelerationStructureCreateInfoKHR;

static void to_AccelerationStructureCreateInfoKHR(Call *call, VkAccelerationStructureCreateInfoKHR *out, const AccelerationStructureCreateInfoKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_CREATE_INFO_KHR;
    out->createFlags = (VkAccelerationStructureCreateFlagsKHR)given->create_flags;
    out->buffer = HANDLE(VkBuffer, note(call, given->buffer->value));
    out->offset = given->offset;
    out->size = given->size;
    out->type = (VkAccelerationStructureTypeKHR)given->type;
    out->deviceAddress = address_of(call, &given->device_address);
}

typedef struct {
    int32_t vertex_format;
    DeviceAddress vertex_data;
    uint64_t vertex_stride;
    uint32_t max_vertex;
    int32_t index_type;
    DeviceAddress index_data;
    DeviceAddress transform_data;
} AccelerationStructureGeometryTrianglesDataKHR;

static void to_AccelerationStructureGeometryTrianglesDataKHR(Call *call, VkAccelerationStructureGeometryTrianglesDataKHR *out, const AccelerationStructureGeometryTrianglesDataKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_TRIANGLES_DATA_KHR;
    out->vertexFormat = (VkFormat)given->vertex_format;
    out->vertexData.deviceAddress = address_of(call, &given->vertex_data);
    out->vertexStride = given->vertex_stride;
    out->maxVertex = given->max_vertex;
    out->indexType = (VkIndexType)given->index_type;
    out->indexData.deviceAddress = address_of(call, &given->index_data);
    out->transformData.deviceAddress = address_of(call, &given->transform_data);
}

typedef struct {
    DeviceAddress data;
    uint64_t stride;
} AccelerationStructureGeometryAabbsDataKHR;

static void to_AccelerationStructureGeometryAabbsDataKHR(Call *call, VkAccelerationStructureGeometryAabbsDataKHR *out, const AccelerationStructureGeometryAabbsDataKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_AABBS_DATA_KHR;
    out->data.deviceAddress = address_of(call, &given->data);
    out->stride = given->stride;
}

typedef struct {
    uint8_t array_of_pointers;
    DeviceAddress data;
} AccelerationStructureGeometryInstancesDataKHR;

static void to_AccelerationStructureGeometryInstancesDataKHR(Call *call, VkAccelerationStructureGeometryInstancesDataKHR *out, const AccelerationStructureGeometryInstancesDataKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_INSTANCES_DATA_KHR;
    out->arrayOfPointers = given->array_of_pointers ? VK_TRUE : VK_FALSE;
    out->data.deviceAddress = address_of(call, &given->data);
}

typedef union {
    uint32_t tag;
    struct {
        uint32_t tag;
        AccelerationStructureGeometryTrianglesDataKHR triangles;
    } triangles;
    struct {
        uint32_t tag;
        AccelerationStructureGeometryAabbsDataKHR aabbs;
    } aabbs;
    struct {
        uint32_t tag;
        AccelerationStructureGeometryInstancesDataKHR instances;
    } instances;
} AccelerationStructureGeometryDataKHR;

static void to_AccelerationStructureGeometryDataKHR(Call *call, VkAccelerationStructureGeometryDataKHR *out, const AccelerationStructureGeometryDataKHR *given) {
    memset(out, 0, sizeof *out);
    switch (given->tag) {
    case 0:
        to_AccelerationStructureGeometryTrianglesDataKHR(call, &out->triangles, &given->triangles.triangles);
        break;
    case 1:
        to_AccelerationStructureGeometryAabbsDataKHR(call, &out->aabbs, &given->aabbs.aabbs);
        break;
    case 2:
        to_AccelerationStructureGeometryInstancesDataKHR(call, &out->instances, &given->instances.instances);
        break;
    }
}

static int32_t selected_AccelerationStructureGeometryDataKHR(const AccelerationStructureGeometryDataKHR *given) {
    switch (given->tag) {
    case 0: return VK_GEOMETRY_TYPE_TRIANGLES_KHR;
    case 1: return VK_GEOMETRY_TYPE_AABBS_KHR;
    case 2: return VK_GEOMETRY_TYPE_INSTANCES_KHR;
    default: return 0;
    }
}

typedef struct {
    AccelerationStructureGeometryDataKHR geometry;
    uint32_t flags;
} AccelerationStructureGeometryKHR;

static void to_AccelerationStructureGeometryKHR(Call *call, VkAccelerationStructureGeometryKHR *out, const AccelerationStructureGeometryKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_KHR;
    out->geometryType = selected_AccelerationStructureGeometryDataKHR(&given->geometry);
    to_AccelerationStructureGeometryDataKHR(call, &out->geometry, &given->geometry);
    out->flags = (VkGeometryFlagsKHR)given->flags;
}

typedef struct {
    int32_t type;
    uint32_t flags;
    int32_t mode;
    const VoluteHostRef * src_acceleration_structure;
    const VoluteHostRef * dst_acceleration_structure;
    uint32_t geometry_count;
    VoluteSpan geometries;
    DeviceAddress scratch_data;
} AccelerationStructureBuildGeometryInfoKHR;

static void to_AccelerationStructureBuildGeometryInfoKHR(Call *call, VkAccelerationStructureBuildGeometryInfoKHR *out, const AccelerationStructureBuildGeometryInfoKHR *given) {
    memset(out, 0, sizeof *out);
    size_t noted = call->noted_count;
    out->sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_BUILD_GEOMETRY_INFO_KHR;
    out->type = (VkAccelerationStructureTypeKHR)given->type;
    out->flags = (VkBuildAccelerationStructureFlagsKHR)given->flags;
    out->mode = (VkBuildAccelerationStructureModeKHR)given->mode;
    out->srcAccelerationStructure = given->src_acceleration_structure ? HANDLE(VkAccelerationStructureKHR, note(call, given->src_acceleration_structure->value)) : VK_NULL_HANDLE;
    out->dstAccelerationStructure = given->dst_acceleration_structure ? HANDLE(VkAccelerationStructureKHR, note(call, given->dst_acceleration_structure->value)) : VK_NULL_HANDLE;
    out->geometryCount = given->geometry_count;
    if (given->geometries.len) {
        VkAccelerationStructureGeometryKHR *many = call_allocate(call, given->geometries.len, sizeof *many);
        for (size_t i = 0; i < given->geometries.len; ++i) to_AccelerationStructureGeometryKHR(call, &many[i], (const AccelerationStructureGeometryKHR *)given->geometries.data + i);
        out->pGeometries = many;
    }
    if (given->geometries.len && given->geometries.len != out->geometryCount) die("VkAccelerationStructureBuildGeometryInfoKHR", "pGeometries and geometryCount differ");
    out->scratchData.deviceAddress = address_of(call, &given->scratch_data);
    if (given->dst_acceleration_structure) hold_noted(call, given->dst_acceleration_structure->value, noted);
}

typedef struct {
    uint32_t primitive_count;
    uint32_t primitive_offset;
    uint32_t first_vertex;
    uint32_t transform_offset;
} AccelerationStructureBuildRangeInfoKHR;

static void to_AccelerationStructureBuildRangeInfoKHR(Call *call, VkAccelerationStructureBuildRangeInfoKHR *out, const AccelerationStructureBuildRangeInfoKHR *given) {
    memset(out, 0, sizeof *out);
    out->primitiveCount = given->primitive_count;
    out->primitiveOffset = given->primitive_offset;
    out->firstVertex = given->first_vertex;
    out->transformOffset = given->transform_offset;
}

typedef struct {
    int32_t type;
    uint32_t general_shader;
    uint32_t closest_hit_shader;
    uint32_t any_hit_shader;
    uint32_t intersection_shader;
} RayTracingShaderGroupCreateInfoKHR;

static void to_RayTracingShaderGroupCreateInfoKHR(Call *call, VkRayTracingShaderGroupCreateInfoKHR *out, const RayTracingShaderGroupCreateInfoKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_RAY_TRACING_SHADER_GROUP_CREATE_INFO_KHR;
    out->type = (VkRayTracingShaderGroupTypeKHR)given->type;
    out->generalShader = given->general_shader;
    out->closestHitShader = given->closest_hit_shader;
    out->anyHitShader = given->any_hit_shader;
    out->intersectionShader = given->intersection_shader;
}

typedef struct {
    VoluteSpan libraries;
} PipelineLibraryCreateInfoKHR;

static void to_PipelineLibraryCreateInfoKHR(Call *call, VkPipelineLibraryCreateInfoKHR *out, const PipelineLibraryCreateInfoKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_PIPELINE_LIBRARY_CREATE_INFO_KHR;
    if (given->libraries.len) out->pLibraries = vk_handles(call, &given->libraries);
    if (!out->libraryCount) out->libraryCount = given->libraries.len;
    if (given->libraries.len && given->libraries.len != out->libraryCount) die("VkPipelineLibraryCreateInfoKHR", "pLibraries and libraryCount differ");
}

typedef struct {
    uint32_t max_pipeline_ray_payload_size;
    uint32_t max_pipeline_ray_hit_attribute_size;
} RayTracingPipelineInterfaceCreateInfoKHR;

static void to_RayTracingPipelineInterfaceCreateInfoKHR(Call *call, VkRayTracingPipelineInterfaceCreateInfoKHR *out, const RayTracingPipelineInterfaceCreateInfoKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_RAY_TRACING_PIPELINE_INTERFACE_CREATE_INFO_KHR;
    out->maxPipelineRayPayloadSize = given->max_pipeline_ray_payload_size;
    out->maxPipelineRayHitAttributeSize = given->max_pipeline_ray_hit_attribute_size;
}

typedef struct {
    uint32_t flags;
    VoluteSpan stages;
    VoluteSpan groups;
    uint32_t max_pipeline_ray_recursion_depth;
    VoluteSpan library_info;
    VoluteSpan library_interface;
    VoluteSpan dynamic_state;
    const VoluteHostRef * layout;
    const VoluteHostRef * base_pipeline_handle;
    int32_t base_pipeline_index;
} RayTracingPipelineCreateInfoKHR;

static void to_RayTracingPipelineCreateInfoKHR(Call *call, VkRayTracingPipelineCreateInfoKHR *out, const RayTracingPipelineCreateInfoKHR *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_RAY_TRACING_PIPELINE_CREATE_INFO_KHR;
    out->flags = (VkPipelineCreateFlags)given->flags;
    if (given->stages.len) {
        VkPipelineShaderStageCreateInfo *many = call_allocate(call, given->stages.len, sizeof *many);
        for (size_t i = 0; i < given->stages.len; ++i) to_PipelineShaderStageCreateInfo(call, &many[i], (const PipelineShaderStageCreateInfo *)given->stages.data + i);
        out->pStages = many;
    }
    if (!out->stageCount) out->stageCount = given->stages.len;
    if (given->stages.len && given->stages.len != out->stageCount) die("VkRayTracingPipelineCreateInfoKHR", "pStages and stageCount differ");
    if (given->groups.len) {
        VkRayTracingShaderGroupCreateInfoKHR *many = call_allocate(call, given->groups.len, sizeof *many);
        for (size_t i = 0; i < given->groups.len; ++i) to_RayTracingShaderGroupCreateInfoKHR(call, &many[i], (const RayTracingShaderGroupCreateInfoKHR *)given->groups.data + i);
        out->pGroups = many;
    }
    if (!out->groupCount) out->groupCount = given->groups.len;
    if (given->groups.len && given->groups.len != out->groupCount) die("VkRayTracingPipelineCreateInfoKHR", "pGroups and groupCount differ");
    out->maxPipelineRayRecursionDepth = given->max_pipeline_ray_recursion_depth;
    if (given->library_info.len) {
        VkPipelineLibraryCreateInfoKHR *one = call_allocate(call, 1, sizeof *one);
        to_PipelineLibraryCreateInfoKHR(call, one, (const PipelineLibraryCreateInfoKHR *)given->library_info.data);
        out->pLibraryInfo = one;
    }
    if (given->library_interface.len) {
        VkRayTracingPipelineInterfaceCreateInfoKHR *one = call_allocate(call, 1, sizeof *one);
        to_RayTracingPipelineInterfaceCreateInfoKHR(call, one, (const RayTracingPipelineInterfaceCreateInfoKHR *)given->library_interface.data);
        out->pLibraryInterface = one;
    }
    if (given->dynamic_state.len) {
        VkPipelineDynamicStateCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineDynamicStateCreateInfo(call, one, (const PipelineDynamicStateCreateInfo *)given->dynamic_state.data);
        out->pDynamicState = one;
    }
    out->layout = given->layout ? HANDLE(VkPipelineLayout, note(call, given->layout->value)) : VK_NULL_HANDLE;
    out->basePipelineHandle = given->base_pipeline_handle ? HANDLE(VkPipeline, note(call, given->base_pipeline_handle->value)) : VK_NULL_HANDLE;
    out->basePipelineIndex = given->base_pipeline_index;
}

typedef struct {
    DeviceAddress device_address;
    uint64_t stride;
    uint64_t size;
} StridedDeviceAddressRegionKHR;

static void to_StridedDeviceAddressRegionKHR(Call *call, VkStridedDeviceAddressRegionKHR *out, const StridedDeviceAddressRegionKHR *given) {
    memset(out, 0, sizeof *out);
    out->deviceAddress = address_of(call, &given->device_address);
    out->stride = given->stride;
    out->size = given->size;
}

typedef struct {
    uint32_t flags;
} FenceCreateInfo;

static void to_FenceCreateInfo(Call *call, VkFenceCreateInfo *out, const FenceCreateInfo *given) {
    memset(out, 0, sizeof *out);
    out->sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO;
    out->flags = (VkFenceCreateFlags)given->flags;
}

typedef struct {
    float matrix[12];
} TransformMatrixKHR;

static void to_TransformMatrixKHR(Call *call, VkTransformMatrixKHR *out, const TransformMatrixKHR *given) {
    memset(out, 0, sizeof *out);
    memcpy(out->matrix, given->matrix, sizeof out->matrix);
}

typedef struct {
    TransformMatrixKHR transform;
    uint32_t instance_custom_index;
    uint32_t mask;
    uint32_t instance_shader_binding_table_record_offset;
    uint32_t flags;
    const VoluteHostRef * acceleration_structure_reference;
} AccelerationStructureInstanceKHR;

static void to_AccelerationStructureInstanceKHR(Call *call, VkAccelerationStructureInstanceKHR *out, const AccelerationStructureInstanceKHR *given) {
    memset(out, 0, sizeof *out);
    to_TransformMatrixKHR(call, &out->transform, &given->transform);
    out->instanceCustomIndex = given->instance_custom_index;
    out->mask = given->mask;
    out->instanceShaderBindingTableRecordOffset = given->instance_shader_binding_table_record_offset;
    out->flags = (VkGeometryInstanceFlagsKHR)given->flags;
    out->accelerationStructureReference = structure_address(note(call, given->acceleration_structure_reference->value));
}

typedef struct {
    uint32_t max_image_dimension_1d;
    uint32_t max_image_dimension_2d;
    uint32_t max_image_dimension_3d;
    uint32_t max_image_dimension_cube;
    uint32_t max_image_array_layers;
    uint32_t max_texel_buffer_elements;
    uint32_t max_uniform_buffer_range;
    uint32_t max_storage_buffer_range;
    uint32_t max_push_constants_size;
    uint32_t max_memory_allocation_count;
    uint32_t max_sampler_allocation_count;
    uint64_t buffer_image_granularity;
    uint64_t sparse_address_space_size;
    uint32_t max_bound_descriptor_sets;
    uint32_t max_per_stage_descriptor_samplers;
    uint32_t max_per_stage_descriptor_uniform_buffers;
    uint32_t max_per_stage_descriptor_storage_buffers;
    uint32_t max_per_stage_descriptor_sampled_images;
    uint32_t max_per_stage_descriptor_storage_images;
    uint32_t max_per_stage_descriptor_input_attachments;
    uint32_t max_per_stage_resources;
    uint32_t max_descriptor_set_samplers;
    uint32_t max_descriptor_set_uniform_buffers;
    uint32_t max_descriptor_set_uniform_buffers_dynamic;
    uint32_t max_descriptor_set_storage_buffers;
    uint32_t max_descriptor_set_storage_buffers_dynamic;
    uint32_t max_descriptor_set_sampled_images;
    uint32_t max_descriptor_set_storage_images;
    uint32_t max_descriptor_set_input_attachments;
    uint32_t max_vertex_input_attributes;
    uint32_t max_vertex_input_bindings;
    uint32_t max_vertex_input_attribute_offset;
    uint32_t max_vertex_input_binding_stride;
    uint32_t max_vertex_output_components;
    uint32_t max_tessellation_generation_level;
    uint32_t max_tessellation_patch_size;
    uint32_t max_tessellation_control_per_vertex_input_components;
    uint32_t max_tessellation_control_per_vertex_output_components;
    uint32_t max_tessellation_control_per_patch_output_components;
    uint32_t max_tessellation_control_total_output_components;
    uint32_t max_tessellation_evaluation_input_components;
    uint32_t max_tessellation_evaluation_output_components;
    uint32_t max_geometry_shader_invocations;
    uint32_t max_geometry_input_components;
    uint32_t max_geometry_output_components;
    uint32_t max_geometry_output_vertices;
    uint32_t max_geometry_total_output_components;
    uint32_t max_fragment_input_components;
    uint32_t max_fragment_output_attachments;
    uint32_t max_fragment_dual_src_attachments;
    uint32_t max_fragment_combined_output_resources;
    uint32_t max_compute_shared_memory_size;
    uint32_t max_compute_work_group_count[3];
    uint32_t max_compute_work_group_invocations;
    uint32_t max_compute_work_group_size[3];
    uint32_t sub_pixel_precision_bits;
    uint32_t sub_texel_precision_bits;
    uint32_t mipmap_precision_bits;
    uint32_t max_draw_indexed_index_value;
    uint32_t max_draw_indirect_count;
    float max_sampler_lod_bias;
    float max_sampler_anisotropy;
    uint32_t max_viewports;
    uint32_t max_viewport_dimensions[2];
    float viewport_bounds_range[2];
    uint32_t viewport_sub_pixel_bits;
    size_t min_memory_map_alignment;
    uint64_t min_texel_buffer_offset_alignment;
    uint64_t min_uniform_buffer_offset_alignment;
    uint64_t min_storage_buffer_offset_alignment;
    int32_t min_texel_offset;
    uint32_t max_texel_offset;
    int32_t min_texel_gather_offset;
    uint32_t max_texel_gather_offset;
    float min_interpolation_offset;
    float max_interpolation_offset;
    uint32_t sub_pixel_interpolation_offset_bits;
    uint32_t max_framebuffer_width;
    uint32_t max_framebuffer_height;
    uint32_t max_framebuffer_layers;
    uint32_t framebuffer_color_sample_counts;
    uint32_t framebuffer_depth_sample_counts;
    uint32_t framebuffer_stencil_sample_counts;
    uint32_t framebuffer_no_attachments_sample_counts;
    uint32_t max_color_attachments;
    uint32_t sampled_image_color_sample_counts;
    uint32_t sampled_image_integer_sample_counts;
    uint32_t sampled_image_depth_sample_counts;
    uint32_t sampled_image_stencil_sample_counts;
    uint32_t storage_image_sample_counts;
    uint32_t max_sample_mask_words;
    uint8_t timestamp_compute_and_graphics;
    float timestamp_period;
    uint32_t max_clip_distances;
    uint32_t max_cull_distances;
    uint32_t max_combined_clip_and_cull_distances;
    uint32_t discrete_queue_priorities;
    float point_size_range[2];
    float line_width_range[2];
    float point_size_granularity;
    float line_width_granularity;
    uint8_t strict_lines;
    uint8_t standard_sample_locations;
    uint64_t optimal_buffer_copy_offset_alignment;
    uint64_t optimal_buffer_copy_row_pitch_alignment;
    uint64_t non_coherent_atom_size;
} PhysicalDeviceLimits;

static void from_PhysicalDeviceLimits(PhysicalDeviceLimits *out, const VkPhysicalDeviceLimits *given) {
    memset(out, 0, sizeof *out);
    out->max_image_dimension_1d = given->maxImageDimension1D;
    out->max_image_dimension_2d = given->maxImageDimension2D;
    out->max_image_dimension_3d = given->maxImageDimension3D;
    out->max_image_dimension_cube = given->maxImageDimensionCube;
    out->max_image_array_layers = given->maxImageArrayLayers;
    out->max_texel_buffer_elements = given->maxTexelBufferElements;
    out->max_uniform_buffer_range = given->maxUniformBufferRange;
    out->max_storage_buffer_range = given->maxStorageBufferRange;
    out->max_push_constants_size = given->maxPushConstantsSize;
    out->max_memory_allocation_count = given->maxMemoryAllocationCount;
    out->max_sampler_allocation_count = given->maxSamplerAllocationCount;
    out->buffer_image_granularity = given->bufferImageGranularity;
    out->sparse_address_space_size = given->sparseAddressSpaceSize;
    out->max_bound_descriptor_sets = given->maxBoundDescriptorSets;
    out->max_per_stage_descriptor_samplers = given->maxPerStageDescriptorSamplers;
    out->max_per_stage_descriptor_uniform_buffers = given->maxPerStageDescriptorUniformBuffers;
    out->max_per_stage_descriptor_storage_buffers = given->maxPerStageDescriptorStorageBuffers;
    out->max_per_stage_descriptor_sampled_images = given->maxPerStageDescriptorSampledImages;
    out->max_per_stage_descriptor_storage_images = given->maxPerStageDescriptorStorageImages;
    out->max_per_stage_descriptor_input_attachments = given->maxPerStageDescriptorInputAttachments;
    out->max_per_stage_resources = given->maxPerStageResources;
    out->max_descriptor_set_samplers = given->maxDescriptorSetSamplers;
    out->max_descriptor_set_uniform_buffers = given->maxDescriptorSetUniformBuffers;
    out->max_descriptor_set_uniform_buffers_dynamic = given->maxDescriptorSetUniformBuffersDynamic;
    out->max_descriptor_set_storage_buffers = given->maxDescriptorSetStorageBuffers;
    out->max_descriptor_set_storage_buffers_dynamic = given->maxDescriptorSetStorageBuffersDynamic;
    out->max_descriptor_set_sampled_images = given->maxDescriptorSetSampledImages;
    out->max_descriptor_set_storage_images = given->maxDescriptorSetStorageImages;
    out->max_descriptor_set_input_attachments = given->maxDescriptorSetInputAttachments;
    out->max_vertex_input_attributes = given->maxVertexInputAttributes;
    out->max_vertex_input_bindings = given->maxVertexInputBindings;
    out->max_vertex_input_attribute_offset = given->maxVertexInputAttributeOffset;
    out->max_vertex_input_binding_stride = given->maxVertexInputBindingStride;
    out->max_vertex_output_components = given->maxVertexOutputComponents;
    out->max_tessellation_generation_level = given->maxTessellationGenerationLevel;
    out->max_tessellation_patch_size = given->maxTessellationPatchSize;
    out->max_tessellation_control_per_vertex_input_components = given->maxTessellationControlPerVertexInputComponents;
    out->max_tessellation_control_per_vertex_output_components = given->maxTessellationControlPerVertexOutputComponents;
    out->max_tessellation_control_per_patch_output_components = given->maxTessellationControlPerPatchOutputComponents;
    out->max_tessellation_control_total_output_components = given->maxTessellationControlTotalOutputComponents;
    out->max_tessellation_evaluation_input_components = given->maxTessellationEvaluationInputComponents;
    out->max_tessellation_evaluation_output_components = given->maxTessellationEvaluationOutputComponents;
    out->max_geometry_shader_invocations = given->maxGeometryShaderInvocations;
    out->max_geometry_input_components = given->maxGeometryInputComponents;
    out->max_geometry_output_components = given->maxGeometryOutputComponents;
    out->max_geometry_output_vertices = given->maxGeometryOutputVertices;
    out->max_geometry_total_output_components = given->maxGeometryTotalOutputComponents;
    out->max_fragment_input_components = given->maxFragmentInputComponents;
    out->max_fragment_output_attachments = given->maxFragmentOutputAttachments;
    out->max_fragment_dual_src_attachments = given->maxFragmentDualSrcAttachments;
    out->max_fragment_combined_output_resources = given->maxFragmentCombinedOutputResources;
    out->max_compute_shared_memory_size = given->maxComputeSharedMemorySize;
    memcpy(out->max_compute_work_group_count, given->maxComputeWorkGroupCount, sizeof out->max_compute_work_group_count);
    out->max_compute_work_group_invocations = given->maxComputeWorkGroupInvocations;
    memcpy(out->max_compute_work_group_size, given->maxComputeWorkGroupSize, sizeof out->max_compute_work_group_size);
    out->sub_pixel_precision_bits = given->subPixelPrecisionBits;
    out->sub_texel_precision_bits = given->subTexelPrecisionBits;
    out->mipmap_precision_bits = given->mipmapPrecisionBits;
    out->max_draw_indexed_index_value = given->maxDrawIndexedIndexValue;
    out->max_draw_indirect_count = given->maxDrawIndirectCount;
    out->max_sampler_lod_bias = given->maxSamplerLodBias;
    out->max_sampler_anisotropy = given->maxSamplerAnisotropy;
    out->max_viewports = given->maxViewports;
    memcpy(out->max_viewport_dimensions, given->maxViewportDimensions, sizeof out->max_viewport_dimensions);
    memcpy(out->viewport_bounds_range, given->viewportBoundsRange, sizeof out->viewport_bounds_range);
    out->viewport_sub_pixel_bits = given->viewportSubPixelBits;
    out->min_memory_map_alignment = given->minMemoryMapAlignment;
    out->min_texel_buffer_offset_alignment = given->minTexelBufferOffsetAlignment;
    out->min_uniform_buffer_offset_alignment = given->minUniformBufferOffsetAlignment;
    out->min_storage_buffer_offset_alignment = given->minStorageBufferOffsetAlignment;
    out->min_texel_offset = given->minTexelOffset;
    out->max_texel_offset = given->maxTexelOffset;
    out->min_texel_gather_offset = given->minTexelGatherOffset;
    out->max_texel_gather_offset = given->maxTexelGatherOffset;
    out->min_interpolation_offset = given->minInterpolationOffset;
    out->max_interpolation_offset = given->maxInterpolationOffset;
    out->sub_pixel_interpolation_offset_bits = given->subPixelInterpolationOffsetBits;
    out->max_framebuffer_width = given->maxFramebufferWidth;
    out->max_framebuffer_height = given->maxFramebufferHeight;
    out->max_framebuffer_layers = given->maxFramebufferLayers;
    out->framebuffer_color_sample_counts = (uint32_t)given->framebufferColorSampleCounts;
    out->framebuffer_depth_sample_counts = (uint32_t)given->framebufferDepthSampleCounts;
    out->framebuffer_stencil_sample_counts = (uint32_t)given->framebufferStencilSampleCounts;
    out->framebuffer_no_attachments_sample_counts = (uint32_t)given->framebufferNoAttachmentsSampleCounts;
    out->max_color_attachments = given->maxColorAttachments;
    out->sampled_image_color_sample_counts = (uint32_t)given->sampledImageColorSampleCounts;
    out->sampled_image_integer_sample_counts = (uint32_t)given->sampledImageIntegerSampleCounts;
    out->sampled_image_depth_sample_counts = (uint32_t)given->sampledImageDepthSampleCounts;
    out->sampled_image_stencil_sample_counts = (uint32_t)given->sampledImageStencilSampleCounts;
    out->storage_image_sample_counts = (uint32_t)given->storageImageSampleCounts;
    out->max_sample_mask_words = given->maxSampleMaskWords;
    out->timestamp_compute_and_graphics = given->timestampComputeAndGraphics != 0;
    out->timestamp_period = given->timestampPeriod;
    out->max_clip_distances = given->maxClipDistances;
    out->max_cull_distances = given->maxCullDistances;
    out->max_combined_clip_and_cull_distances = given->maxCombinedClipAndCullDistances;
    out->discrete_queue_priorities = given->discreteQueuePriorities;
    memcpy(out->point_size_range, given->pointSizeRange, sizeof out->point_size_range);
    memcpy(out->line_width_range, given->lineWidthRange, sizeof out->line_width_range);
    out->point_size_granularity = given->pointSizeGranularity;
    out->line_width_granularity = given->lineWidthGranularity;
    out->strict_lines = given->strictLines != 0;
    out->standard_sample_locations = given->standardSampleLocations != 0;
    out->optimal_buffer_copy_offset_alignment = given->optimalBufferCopyOffsetAlignment;
    out->optimal_buffer_copy_row_pitch_alignment = given->optimalBufferCopyRowPitchAlignment;
    out->non_coherent_atom_size = given->nonCoherentAtomSize;
}

typedef struct {
    uint8_t residency_standard_2d_block_shape;
    uint8_t residency_standard_2d_multisample_block_shape;
    uint8_t residency_standard_3d_block_shape;
    uint8_t residency_aligned_mip_size;
    uint8_t residency_non_resident_strict;
} PhysicalDeviceSparseProperties;

static void from_PhysicalDeviceSparseProperties(PhysicalDeviceSparseProperties *out, const VkPhysicalDeviceSparseProperties *given) {
    memset(out, 0, sizeof *out);
    out->residency_standard_2d_block_shape = given->residencyStandard2DBlockShape != 0;
    out->residency_standard_2d_multisample_block_shape = given->residencyStandard2DMultisampleBlockShape != 0;
    out->residency_standard_3d_block_shape = given->residencyStandard3DBlockShape != 0;
    out->residency_aligned_mip_size = given->residencyAlignedMipSize != 0;
    out->residency_non_resident_strict = given->residencyNonResidentStrict != 0;
}

typedef struct {
    uint32_t api_version;
    uint32_t driver_version;
    uint32_t vendor_id;
    uint32_t device_id;
    int32_t device_type;
    VoluteSpan device_name;
    uint8_t pipeline_cache_uuid[16];
    PhysicalDeviceLimits limits;
    PhysicalDeviceSparseProperties sparse_properties;
} PhysicalDeviceProperties;

static void from_PhysicalDeviceProperties(PhysicalDeviceProperties *out, const VkPhysicalDeviceProperties *given) {
    memset(out, 0, sizeof *out);
    out->api_version = given->apiVersion;
    out->driver_version = given->driverVersion;
    out->vendor_id = given->vendorID;
    out->device_id = given->deviceID;
    out->device_type = (int32_t)given->deviceType;
    text_of(&out->device_name, given->deviceName);
    memcpy(out->pipeline_cache_uuid, given->pipelineCacheUUID, sizeof out->pipeline_cache_uuid);
    from_PhysicalDeviceLimits(&out->limits, &given->limits);
    from_PhysicalDeviceSparseProperties(&out->sparse_properties, &given->sparseProperties);
}

typedef struct {
    uint32_t queue_flags;
    uint32_t queue_count;
    uint32_t timestamp_valid_bits;
    Extent3D min_image_transfer_granularity;
} QueueFamilyProperties;

static void from_QueueFamilyProperties(QueueFamilyProperties *out, const VkQueueFamilyProperties *given) {
    memset(out, 0, sizeof *out);
    out->queue_flags = (uint32_t)given->queueFlags;
    out->queue_count = given->queueCount;
    out->timestamp_valid_bits = given->timestampValidBits;
    from_Extent3D(&out->min_image_transfer_granularity, &given->minImageTransferGranularity);
}

typedef struct {
    uint32_t property_flags;
    uint32_t heap_index;
} MemoryType;

static void from_MemoryType(MemoryType *out, const VkMemoryType *given) {
    memset(out, 0, sizeof *out);
    out->property_flags = (uint32_t)given->propertyFlags;
    out->heap_index = given->heapIndex;
}

typedef struct {
    uint64_t size;
    uint32_t flags;
} MemoryHeap;

static void from_MemoryHeap(MemoryHeap *out, const VkMemoryHeap *given) {
    memset(out, 0, sizeof *out);
    out->size = given->size;
    out->flags = (uint32_t)given->flags;
}

typedef struct {
    uint32_t memory_type_count;
    MemoryType memory_types[32];
    uint32_t memory_heap_count;
    MemoryHeap memory_heaps[16];
} PhysicalDeviceMemoryProperties;

static void from_PhysicalDeviceMemoryProperties(PhysicalDeviceMemoryProperties *out, const VkPhysicalDeviceMemoryProperties *given) {
    memset(out, 0, sizeof *out);
    out->memory_type_count = given->memoryTypeCount;
    for (size_t i = 0; i < 32; ++i) from_MemoryType(&out->memory_types[i], &given->memoryTypes[i]);
    out->memory_heap_count = given->memoryHeapCount;
    for (size_t i = 0; i < 16; ++i) from_MemoryHeap(&out->memory_heaps[i], &given->memoryHeaps[i]);
}

typedef struct {
    uint64_t size;
    uint64_t alignment;
    uint32_t memory_type_bits;
} MemoryRequirements;

static void from_MemoryRequirements(MemoryRequirements *out, const VkMemoryRequirements *given) {
    memset(out, 0, sizeof *out);
    out->size = given->size;
    out->alignment = given->alignment;
    out->memory_type_bits = given->memoryTypeBits;
}

typedef struct {
    VoluteSpan extension_name;
    uint32_t spec_version;
} ExtensionProperties;

static void from_ExtensionProperties(ExtensionProperties *out, const VkExtensionProperties *given) {
    memset(out, 0, sizeof *out);
    text_of(&out->extension_name, given->extensionName);
    out->spec_version = given->specVersion;
}

typedef struct {
    PhysicalDeviceFeatures features;
} PhysicalDeviceFeatures2;

static void from_PhysicalDeviceFeatures2(PhysicalDeviceFeatures2 *out, const VkPhysicalDeviceFeatures2 *given) {
    memset(out, 0, sizeof *out);
    from_PhysicalDeviceFeatures(&out->features, &given->features);
}

typedef struct {
    uint32_t subgroup_size;
    uint32_t supported_stages;
    uint32_t supported_operations;
    uint8_t quad_operations_in_all_stages;
} PhysicalDeviceSubgroupProperties;

static void from_PhysicalDeviceSubgroupProperties(PhysicalDeviceSubgroupProperties *out, const VkPhysicalDeviceSubgroupProperties *given) {
    memset(out, 0, sizeof *out);
    out->subgroup_size = given->subgroupSize;
    out->supported_stages = (uint32_t)given->supportedStages;
    out->supported_operations = (uint32_t)given->supportedOperations;
    out->quad_operations_in_all_stages = given->quadOperationsInAllStages != 0;
}

typedef struct {
    int32_t denorm_behavior_independence;
    int32_t rounding_mode_independence;
    uint8_t shader_signed_zero_inf_nan_preserve_float_16;
    uint8_t shader_signed_zero_inf_nan_preserve_float_32;
    uint8_t shader_signed_zero_inf_nan_preserve_float_64;
    uint8_t shader_denorm_preserve_float_16;
    uint8_t shader_denorm_preserve_float_32;
    uint8_t shader_denorm_preserve_float_64;
    uint8_t shader_denorm_flush_to_zero_float_16;
    uint8_t shader_denorm_flush_to_zero_float_32;
    uint8_t shader_denorm_flush_to_zero_float_64;
    uint8_t shader_rounding_mode_rte_float_16;
    uint8_t shader_rounding_mode_rte_float_32;
    uint8_t shader_rounding_mode_rte_float_64;
    uint8_t shader_rounding_mode_rtz_float_16;
    uint8_t shader_rounding_mode_rtz_float_32;
    uint8_t shader_rounding_mode_rtz_float_64;
} PhysicalDeviceFloatControlsProperties;

static void from_PhysicalDeviceFloatControlsProperties(PhysicalDeviceFloatControlsProperties *out, const VkPhysicalDeviceFloatControlsProperties *given) {
    memset(out, 0, sizeof *out);
    out->denorm_behavior_independence = (int32_t)given->denormBehaviorIndependence;
    out->rounding_mode_independence = (int32_t)given->roundingModeIndependence;
    out->shader_signed_zero_inf_nan_preserve_float_16 = given->shaderSignedZeroInfNanPreserveFloat16 != 0;
    out->shader_signed_zero_inf_nan_preserve_float_32 = given->shaderSignedZeroInfNanPreserveFloat32 != 0;
    out->shader_signed_zero_inf_nan_preserve_float_64 = given->shaderSignedZeroInfNanPreserveFloat64 != 0;
    out->shader_denorm_preserve_float_16 = given->shaderDenormPreserveFloat16 != 0;
    out->shader_denorm_preserve_float_32 = given->shaderDenormPreserveFloat32 != 0;
    out->shader_denorm_preserve_float_64 = given->shaderDenormPreserveFloat64 != 0;
    out->shader_denorm_flush_to_zero_float_16 = given->shaderDenormFlushToZeroFloat16 != 0;
    out->shader_denorm_flush_to_zero_float_32 = given->shaderDenormFlushToZeroFloat32 != 0;
    out->shader_denorm_flush_to_zero_float_64 = given->shaderDenormFlushToZeroFloat64 != 0;
    out->shader_rounding_mode_rte_float_16 = given->shaderRoundingModeRTEFloat16 != 0;
    out->shader_rounding_mode_rte_float_32 = given->shaderRoundingModeRTEFloat32 != 0;
    out->shader_rounding_mode_rte_float_64 = given->shaderRoundingModeRTEFloat64 != 0;
    out->shader_rounding_mode_rtz_float_16 = given->shaderRoundingModeRTZFloat16 != 0;
    out->shader_rounding_mode_rtz_float_32 = given->shaderRoundingModeRTZFloat32 != 0;
    out->shader_rounding_mode_rtz_float_64 = given->shaderRoundingModeRTZFloat64 != 0;
}

typedef struct {
    uint64_t max_geometry_count;
    uint64_t max_instance_count;
    uint64_t max_primitive_count;
    uint32_t max_per_stage_descriptor_acceleration_structures;
    uint32_t max_per_stage_descriptor_update_after_bind_acceleration_structures;
    uint32_t max_descriptor_set_acceleration_structures;
    uint32_t max_descriptor_set_update_after_bind_acceleration_structures;
    uint32_t min_acceleration_structure_scratch_offset_alignment;
} PhysicalDeviceAccelerationStructurePropertiesKHR;

static void from_PhysicalDeviceAccelerationStructurePropertiesKHR(PhysicalDeviceAccelerationStructurePropertiesKHR *out, const VkPhysicalDeviceAccelerationStructurePropertiesKHR *given) {
    memset(out, 0, sizeof *out);
    out->max_geometry_count = given->maxGeometryCount;
    out->max_instance_count = given->maxInstanceCount;
    out->max_primitive_count = given->maxPrimitiveCount;
    out->max_per_stage_descriptor_acceleration_structures = given->maxPerStageDescriptorAccelerationStructures;
    out->max_per_stage_descriptor_update_after_bind_acceleration_structures = given->maxPerStageDescriptorUpdateAfterBindAccelerationStructures;
    out->max_descriptor_set_acceleration_structures = given->maxDescriptorSetAccelerationStructures;
    out->max_descriptor_set_update_after_bind_acceleration_structures = given->maxDescriptorSetUpdateAfterBindAccelerationStructures;
    out->min_acceleration_structure_scratch_offset_alignment = given->minAccelerationStructureScratchOffsetAlignment;
}

typedef struct {
    uint32_t shader_group_handle_size;
    uint32_t max_ray_recursion_depth;
    uint32_t max_shader_group_stride;
    uint32_t shader_group_base_alignment;
    uint32_t shader_group_handle_capture_replay_size;
    uint32_t max_ray_dispatch_invocation_count;
    uint32_t shader_group_handle_alignment;
    uint32_t max_ray_hit_attribute_size;
} PhysicalDeviceRayTracingPipelinePropertiesKHR;

static void from_PhysicalDeviceRayTracingPipelinePropertiesKHR(PhysicalDeviceRayTracingPipelinePropertiesKHR *out, const VkPhysicalDeviceRayTracingPipelinePropertiesKHR *given) {
    memset(out, 0, sizeof *out);
    out->shader_group_handle_size = given->shaderGroupHandleSize;
    out->max_ray_recursion_depth = given->maxRayRecursionDepth;
    out->max_shader_group_stride = given->maxShaderGroupStride;
    out->shader_group_base_alignment = given->shaderGroupBaseAlignment;
    out->shader_group_handle_capture_replay_size = given->shaderGroupHandleCaptureReplaySize;
    out->max_ray_dispatch_invocation_count = given->maxRayDispatchInvocationCount;
    out->shader_group_handle_alignment = given->shaderGroupHandleAlignment;
    out->max_ray_hit_attribute_size = given->maxRayHitAttributeSize;
}

typedef struct {
    uint32_t min_subgroup_size;
    uint32_t max_subgroup_size;
    uint32_t max_compute_workgroup_subgroups;
    uint32_t required_subgroup_size_stages;
} PhysicalDeviceSubgroupSizeControlProperties;

static void from_PhysicalDeviceSubgroupSizeControlProperties(PhysicalDeviceSubgroupSizeControlProperties *out, const VkPhysicalDeviceSubgroupSizeControlProperties *given) {
    memset(out, 0, sizeof *out);
    out->min_subgroup_size = given->minSubgroupSize;
    out->max_subgroup_size = given->maxSubgroupSize;
    out->max_compute_workgroup_subgroups = given->maxComputeWorkgroupSubgroups;
    out->required_subgroup_size_stages = (uint32_t)given->requiredSubgroupSizeStages;
}

typedef struct {
    PhysicalDeviceProperties properties;
} PhysicalDeviceProperties2;

static void from_PhysicalDeviceProperties2(PhysicalDeviceProperties2 *out, const VkPhysicalDeviceProperties2 *given) {
    memset(out, 0, sizeof *out);
    from_PhysicalDeviceProperties(&out->properties, &given->properties);
}

typedef struct {
    uint64_t acceleration_structure_size;
    uint64_t update_scratch_size;
    uint64_t build_scratch_size;
} AccelerationStructureBuildSizesInfoKHR;

static void from_AccelerationStructureBuildSizesInfoKHR(AccelerationStructureBuildSizesInfoKHR *out, const VkAccelerationStructureBuildSizesInfoKHR *given) {
    memset(out, 0, sizeof *out);
    out->acceleration_structure_size = given->accelerationStructureSize;
    out->update_scratch_size = given->updateScratchSize;
    out->build_scratch_size = given->buildScratchSize;
}

typedef struct {
    uint32_t m_size;
    uint32_t n_size;
    uint32_t k_size;
    int32_t a_type;
    int32_t b_type;
    int32_t c_type;
    int32_t result_type;
    uint8_t saturating_accumulation;
    int32_t scope;
} CooperativeMatrixPropertiesKHR;

static void from_CooperativeMatrixPropertiesKHR(CooperativeMatrixPropertiesKHR *out, const VkCooperativeMatrixPropertiesKHR *given) {
    memset(out, 0, sizeof *out);
    out->m_size = given->MSize;
    out->n_size = given->NSize;
    out->k_size = given->KSize;
    out->a_type = (int32_t)given->AType;
    out->b_type = (int32_t)given->BType;
    out->c_type = (int32_t)given->CType;
    out->result_type = (int32_t)given->ResultType;
    out->saturating_accumulation = given->saturatingAccumulation != 0;
    out->scope = (int32_t)given->scope;
}

static void destroy_instance(Object *object) {
    vkDestroyInstance(HANDLE(VkInstance, object), NULL);
}

static void destroy_physical_device(Object *object) {
    (void)object;
}

static void destroy_device(Object *object) {
    vkDeviceWaitIdle(HANDLE(VkDevice, object));
    vkDestroyDevice(HANDLE(VkDevice, object), NULL);
}

static void destroy_queue(Object *object) {
    vkQueueWaitIdle(HANDLE(VkQueue, object));
}

static void destroy_shader_module(Object *object) {
    vkDestroyShaderModule(DEVICE(object), HANDLE(VkShaderModule, object), NULL);
}

static void destroy_descriptor_set_layout(Object *object) {
    vkDestroyDescriptorSetLayout(DEVICE(object), HANDLE(VkDescriptorSetLayout, object), NULL);
}

static void destroy_pipeline_layout(Object *object) {
    vkDestroyPipelineLayout(DEVICE(object), HANDLE(VkPipelineLayout, object), NULL);
}

static void destroy_pipeline(Object *object) {
    vkDestroyPipeline(DEVICE(object), HANDLE(VkPipeline, object), NULL);
}

static void destroy_descriptor_pool(Object *object) {
    vkDestroyDescriptorPool(DEVICE(object), HANDLE(VkDescriptorPool, object), NULL);
}

static void destroy_descriptor_set(Object *object) {
    VkDescriptorSet handle = HANDLE(VkDescriptorSet, object);
    vkFreeDescriptorSets(DEVICE(object), HANDLE(VkDescriptorPool, object->held[0]), 1, &handle);
}

static void destroy_buffer(Object *object) {
    vkDestroyBuffer(DEVICE(object), HANDLE(VkBuffer, object), NULL);
}

static void destroy_device_memory(Object *object) {
    vkFreeMemory(DEVICE(object), HANDLE(VkDeviceMemory, object), NULL);
}

static void destroy_command_pool(Object *object) {
    vkDestroyCommandPool(DEVICE(object), HANDLE(VkCommandPool, object), NULL);
}

static void destroy_command_buffer(Object *object) {
    VkCommandBuffer handle = HANDLE(VkCommandBuffer, object);
    vkFreeCommandBuffers(DEVICE(object), HANDLE(VkCommandPool, object->held[0]), 1, &handle);
}

static void destroy_image(Object *object) {
    vkDestroyImage(DEVICE(object), HANDLE(VkImage, object), NULL);
}

static void destroy_image_view(Object *object) {
    vkDestroyImageView(DEVICE(object), HANDLE(VkImageView, object), NULL);
}

static void destroy_sampler(Object *object) {
    vkDestroySampler(DEVICE(object), HANDLE(VkSampler, object), NULL);
}

static void destroy_acceleration_structure_khr(Object *object) {
    vkDestroyAccelerationStructureKHR(DEVICE(object), HANDLE(VkAccelerationStructureKHR, object), NULL);
}

static void destroy_fence(Object *object) {
    if (vkGetFenceStatus(DEVICE(object), HANDLE(VkFence, object)) == VK_NOT_READY) vkDeviceWaitIdle(DEVICE(object));
    vkDestroyFence(DEVICE(object), HANDLE(VkFence, object), NULL);
}

void volute_vk__create_instance(HandleResult *out, const InstanceCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    const VkInstanceCreateInfo* vk_pCreateInfo = {0};
    {
        VkInstanceCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_InstanceCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    load_vulkan();
    VkInstance made = VK_NULL_HANDLE;
    VkResult result = vkCreateInstance(vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, NULL, destroy_instance);
        hold_noted(call, object, 0);
        volkLoadInstance(made);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__enumerate_physical_devices(SpanResult *out, void *instance) {
    Call frame = {0};
    Call *call = &frame;
    VkInstance vk_instance = {0};
    vk_instance = HANDLE(VkInstance, note(call, instance));
    uint32_t count = 0;
    VkPhysicalDevice *made = NULL;
    VkResult result;
    do {
        result = vkEnumeratePhysicalDevices(vk_instance, &count, NULL);
        if (result < 0) break;
        made = call_allocate(call, count, sizeof *made);
        result = vkEnumeratePhysicalDevices(vk_instance, &count, made);
    } while (result == VK_INCOMPLETE);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        void **given = volute_alloc_span(&out->ok.value, count, sizeof *given, "Span(PhysicalDevice)");
        for (uint32_t i = 0; i < count; ++i) {
            Object *object = object_new(made[i], NULL, destroy_physical_device);
            object_hold(object, instance);
            hold_noted(call, object, 0);
            given[i] = boxed(object);
        }
    }
    call_end(call);
}

void volute_vk__get_physical_device_properties(PhysicalDeviceProperties *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceProperties made;
    memset(&made, 0, sizeof made);
    vkGetPhysicalDeviceProperties(vk_physicalDevice, &made);
    from_PhysicalDeviceProperties(out, &made);
    call_end(call);
}

void volute_vk__get_physical_device_queue_family_properties(VoluteSpan *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    uint32_t count = 0;
    VkQueueFamilyProperties *made = NULL;
    vkGetPhysicalDeviceQueueFamilyProperties(vk_physicalDevice, &count, NULL);
    made = call_allocate(call, count, sizeof *made);
    vkGetPhysicalDeviceQueueFamilyProperties(vk_physicalDevice, &count, made);
    {
        QueueFamilyProperties *given = volute_alloc_span(out, count, sizeof *given, "Span(QueueFamilyProperties)");
        for (uint32_t i = 0; i < count; ++i) from_QueueFamilyProperties(&given[i], &made[i]);
    }
    call_end(call);
}

void volute_vk__get_physical_device_memory_properties(PhysicalDeviceMemoryProperties *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceMemoryProperties made;
    memset(&made, 0, sizeof made);
    vkGetPhysicalDeviceMemoryProperties(vk_physicalDevice, &made);
    from_PhysicalDeviceMemoryProperties(out, &made);
    call_end(call);
}

void volute_vk__create_device(HandleResult *out, void *physical_device, const DeviceCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    const VkDeviceCreateInfo* vk_pCreateInfo = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    {
        VkDeviceCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_DeviceCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkDevice made = VK_NULL_HANDLE;
    VkResult result = vkCreateDevice(vk_physicalDevice, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, NULL, destroy_device);
        object_hold(object, physical_device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

VoluteHostRef volute_vk__get_device_queue(void *device, uint32_t queue_family_index, uint32_t queue_index) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    uint32_t vk_queueFamilyIndex = {0};
    uint32_t vk_queueIndex = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_queueFamilyIndex = queue_family_index;
    vk_queueIndex = queue_index;
    VkQueue made = VK_NULL_HANDLE;
    vkGetDeviceQueue(vk_device, vk_queueFamilyIndex, vk_queueIndex, &made);
    Object *object = object_new(made, device, destroy_queue);
    object_hold(object, device);
    hold_noted(call, object, 0);
    VoluteHostRef given = handle_of(object);
    call_end(call);
    return given;
}

void volute_vk__queue_submit(UnitResult *out, void *queue, const VoluteSpan *submits, void *fence) {
    Call frame = {0};
    Call *call = &frame;
    VkQueue vk_queue = {0};
    uint32_t vk_submitCount = {0};
    const VkSubmitInfo* vk_pSubmits = {0};
    VkFence vk_fence = {0};
    vk_queue = HANDLE(VkQueue, note(call, queue));
    if ((*submits).len) {
        VkSubmitInfo *many = call_allocate(call, (*submits).len, sizeof *many);
        for (size_t i = 0; i < (*submits).len; ++i) to_SubmitInfo(call, &many[i], (const SubmitInfo *)(*submits).data + i);
        vk_pSubmits = many;
    }
    if (!vk_submitCount) vk_submitCount = (*submits).len;
    if ((*submits).len && (*submits).len != vk_submitCount) die("vkQueueSubmit", "pSubmits and submitCount differ");
    vk_fence = fence ? HANDLE(VkFence, note(call, fence)) : VK_NULL_HANDLE;
    VkResult result = vkQueueSubmit(vk_queue, vk_submitCount, vk_pSubmits, vk_fence);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    hold_noted(call, fence ? fence : queue, 0);
    call_end(call);
}

void volute_vk__queue_wait_idle(UnitResult *out, void *queue) {
    Call frame = {0};
    Call *call = &frame;
    VkQueue vk_queue = {0};
    vk_queue = HANDLE(VkQueue, note(call, queue));
    VkResult result = vkQueueWaitIdle(vk_queue);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    object_release_held(queue, 1);
    call_end(call);
}

void volute_vk__create_shader_module(HandleResult *out, void *device, const ShaderModuleCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkShaderModuleCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkShaderModuleCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_ShaderModuleCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkShaderModule made = VK_NULL_HANDLE;
    VkResult result = vkCreateShaderModule(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_shader_module);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__create_descriptor_set_layout(HandleResult *out, void *device, const DescriptorSetLayoutCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkDescriptorSetLayoutCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkDescriptorSetLayoutCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_DescriptorSetLayoutCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkDescriptorSetLayout made = VK_NULL_HANDLE;
    VkResult result = vkCreateDescriptorSetLayout(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_descriptor_set_layout);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__create_pipeline_layout(HandleResult *out, void *device, const PipelineLayoutCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkPipelineLayoutCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkPipelineLayoutCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_PipelineLayoutCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkPipelineLayout made = VK_NULL_HANDLE;
    VkResult result = vkCreatePipelineLayout(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_pipeline_layout);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__create_compute_pipelines(SpanResult *out, void *device, void *pipeline_cache, const VoluteSpan *create_infos) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkPipelineCache vk_pipelineCache = {0};
    uint32_t vk_createInfoCount = {0};
    const VkComputePipelineCreateInfo* vk_pCreateInfos = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_pipelineCache = pipeline_cache ? HANDLE(VkPipelineCache, note(call, pipeline_cache)) : VK_NULL_HANDLE;
    if ((*create_infos).len) {
        VkComputePipelineCreateInfo *many = call_allocate(call, (*create_infos).len, sizeof *many);
        for (size_t i = 0; i < (*create_infos).len; ++i) to_ComputePipelineCreateInfo(call, &many[i], (const ComputePipelineCreateInfo *)(*create_infos).data + i);
        vk_pCreateInfos = many;
    }
    if (!vk_createInfoCount) vk_createInfoCount = (*create_infos).len;
    if ((*create_infos).len && (*create_infos).len != vk_createInfoCount) die("vkCreateComputePipelines", "pCreateInfos and createInfoCount differ");
    size_t count = vk_createInfoCount;
    VkPipeline *made = call_allocate(call, count, sizeof *made);
    VkResult result = vkCreateComputePipelines(vk_device, vk_pipelineCache, vk_createInfoCount, vk_pCreateInfos, NULL, made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        void **given = volute_alloc_span(&out->ok.value, count, sizeof *given, "Span(Pipeline)");
        for (uint32_t i = 0; i < count; ++i) {
            Object *object = object_new(made[i], device, destroy_pipeline);
            object_hold(object, device);
            hold_noted(call, object, 0);
            given[i] = boxed(object);
        }
    }
    call_end(call);
}

void volute_vk__create_descriptor_pool(HandleResult *out, void *device, const DescriptorPoolCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkDescriptorPoolCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkDescriptorPoolCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_DescriptorPoolCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    ((VkDescriptorPoolCreateInfo *)vk_pCreateInfo)->flags |= VK_DESCRIPTOR_POOL_CREATE_FREE_DESCRIPTOR_SET_BIT;
    VkDescriptorPool made = VK_NULL_HANDLE;
    VkResult result = vkCreateDescriptorPool(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_descriptor_pool);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__allocate_descriptor_sets(SpanResult *out, void *device, const DescriptorSetAllocateInfo *allocate_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkDescriptorSetAllocateInfo* vk_pAllocateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkDescriptorSetAllocateInfo *one = call_allocate(call, 1, sizeof *one);
        to_DescriptorSetAllocateInfo(call, one, &(*allocate_info));
        vk_pAllocateInfo = one;
    }
    size_t count = vk_pAllocateInfo->descriptorSetCount;
    VkDescriptorSet *made = call_allocate(call, count, sizeof *made);
    VkResult result = vkAllocateDescriptorSets(vk_device, vk_pAllocateInfo, made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        void **given = volute_alloc_span(&out->ok.value, count, sizeof *given, "Span(DescriptorSet)");
        for (uint32_t i = 0; i < count; ++i) {
            Object *object = object_new(made[i], ((Object *)allocate_info->descriptor_pool->value)->device, destroy_descriptor_set);
            object_hold(object, allocate_info->descriptor_pool->value);
            hold_noted(call, object, 0);
            given[i] = boxed(object);
        }
    }
    call_end(call);
}

void volute_vk__update_descriptor_sets(void *device, const VoluteSpan *descriptor_writes, const VoluteSpan *descriptor_copies) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    uint32_t vk_descriptorWriteCount = {0};
    const VkWriteDescriptorSet* vk_pDescriptorWrites = {0};
    uint32_t vk_descriptorCopyCount = {0};
    const VkCopyDescriptorSet* vk_pDescriptorCopies = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    if ((*descriptor_writes).len) {
        VkWriteDescriptorSet *many = call_allocate(call, (*descriptor_writes).len, sizeof *many);
        for (size_t i = 0; i < (*descriptor_writes).len; ++i) to_WriteDescriptorSet(call, &many[i], (const WriteDescriptorSet *)(*descriptor_writes).data + i);
        vk_pDescriptorWrites = many;
    }
    if (!vk_descriptorWriteCount) vk_descriptorWriteCount = (*descriptor_writes).len;
    if ((*descriptor_writes).len && (*descriptor_writes).len != vk_descriptorWriteCount) die("vkUpdateDescriptorSets", "pDescriptorWrites and descriptorWriteCount differ");
    if ((*descriptor_copies).len) {
        VkCopyDescriptorSet *many = call_allocate(call, (*descriptor_copies).len, sizeof *many);
        for (size_t i = 0; i < (*descriptor_copies).len; ++i) to_CopyDescriptorSet(call, &many[i], (const CopyDescriptorSet *)(*descriptor_copies).data + i);
        vk_pDescriptorCopies = many;
    }
    if (!vk_descriptorCopyCount) vk_descriptorCopyCount = (*descriptor_copies).len;
    if ((*descriptor_copies).len && (*descriptor_copies).len != vk_descriptorCopyCount) die("vkUpdateDescriptorSets", "pDescriptorCopies and descriptorCopyCount differ");
    vkUpdateDescriptorSets(vk_device, vk_descriptorWriteCount, vk_pDescriptorWrites, vk_descriptorCopyCount, vk_pDescriptorCopies);
    call_end(call);
}

void volute_vk__create_buffer(HandleResult *out, void *device, const BufferCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkBufferCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkBufferCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_BufferCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkBuffer made = VK_NULL_HANDLE;
    VkResult result = vkCreateBuffer(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_buffer);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__get_buffer_memory_requirements(MemoryRequirements *out, void *device, void *buffer) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkBuffer vk_buffer = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_buffer = HANDLE(VkBuffer, note(call, buffer));
    VkMemoryRequirements made;
    memset(&made, 0, sizeof made);
    vkGetBufferMemoryRequirements(vk_device, vk_buffer, &made);
    from_MemoryRequirements(out, &made);
    call_end(call);
}

void volute_vk__allocate_memory(HandleResult *out, void *device, const MemoryAllocateInfo *allocate_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkMemoryAllocateInfo* vk_pAllocateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkMemoryAllocateInfo *one = call_allocate(call, 1, sizeof *one);
        to_MemoryAllocateInfo(call, one, &(*allocate_info));
        vk_pAllocateInfo = one;
    }
    VkDeviceMemory made = VK_NULL_HANDLE;
    VkResult result = vkAllocateMemory(vk_device, vk_pAllocateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_device_memory);
        object_hold(object, device);
        hold_noted(call, object, 0);
        memory_allocated(object, device, vk_pAllocateInfo->allocationSize, vk_pAllocateInfo->memoryTypeIndex);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__bind_buffer_memory(UnitResult *out, void *device, void *buffer, void *memory, uint64_t memory_offset) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkBuffer vk_buffer = {0};
    VkDeviceMemory vk_memory = {0};
    VkDeviceSize vk_memoryOffset = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_buffer = HANDLE(VkBuffer, note(call, buffer));
    vk_memory = HANDLE(VkDeviceMemory, note(call, memory));
    vk_memoryOffset = memory_offset;
    VkResult result = vkBindBufferMemory(vk_device, vk_buffer, vk_memory, vk_memoryOffset);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    hold_noted(call, buffer, 0);
    call_end(call);
}

void volute_vk__create_command_pool(HandleResult *out, void *device, const CommandPoolCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkCommandPoolCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkCommandPoolCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_CommandPoolCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkCommandPool made = VK_NULL_HANDLE;
    VkResult result = vkCreateCommandPool(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_command_pool);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__allocate_command_buffers(SpanResult *out, void *device, const CommandBufferAllocateInfo *allocate_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkCommandBufferAllocateInfo* vk_pAllocateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkCommandBufferAllocateInfo *one = call_allocate(call, 1, sizeof *one);
        to_CommandBufferAllocateInfo(call, one, &(*allocate_info));
        vk_pAllocateInfo = one;
    }
    size_t count = vk_pAllocateInfo->commandBufferCount;
    VkCommandBuffer *made = call_allocate(call, count, sizeof *made);
    VkResult result = vkAllocateCommandBuffers(vk_device, vk_pAllocateInfo, made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        void **given = volute_alloc_span(&out->ok.value, count, sizeof *given, "Span(CommandBuffer)");
        for (uint32_t i = 0; i < count; ++i) {
            Object *object = object_new(made[i], ((Object *)allocate_info->command_pool->value)->device, destroy_command_buffer);
            object_hold(object, allocate_info->command_pool->value);
            hold_noted(call, object, 0);
            given[i] = boxed(object);
        }
    }
    call_end(call);
}

void volute_vk__begin_command_buffer(UnitResult *out, void *command_buffer, const CommandBufferBeginInfo *begin_info) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    const VkCommandBufferBeginInfo* vk_pBeginInfo = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    {
        VkCommandBufferBeginInfo *one = call_allocate(call, 1, sizeof *one);
        to_CommandBufferBeginInfo(call, one, &(*begin_info));
        vk_pBeginInfo = one;
    }
    VkResult result = vkBeginCommandBuffer(vk_commandBuffer, vk_pBeginInfo);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    call_end(call);
}

void volute_vk__end_command_buffer(UnitResult *out, void *command_buffer) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    VkResult result = vkEndCommandBuffer(vk_commandBuffer);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    call_end(call);
}

void volute_vk__cmd_bind_pipeline(void *command_buffer, const int32_t *pipeline_bind_point, void *pipeline) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkPipelineBindPoint vk_pipelineBindPoint = {0};
    VkPipeline vk_pipeline = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_pipelineBindPoint = (VkPipelineBindPoint)(*pipeline_bind_point);
    vk_pipeline = HANDLE(VkPipeline, note(call, pipeline));
    vkCmdBindPipeline(vk_commandBuffer, vk_pipelineBindPoint, vk_pipeline);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_bind_descriptor_sets(void *command_buffer, const int32_t *pipeline_bind_point, void *layout, uint32_t first_set, const VoluteSpan *descriptor_sets, const VoluteSpan *dynamic_offsets) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkPipelineBindPoint vk_pipelineBindPoint = {0};
    VkPipelineLayout vk_layout = {0};
    uint32_t vk_firstSet = {0};
    uint32_t vk_descriptorSetCount = {0};
    const VkDescriptorSet* vk_pDescriptorSets = {0};
    uint32_t vk_dynamicOffsetCount = {0};
    const uint32_t* vk_pDynamicOffsets = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_pipelineBindPoint = (VkPipelineBindPoint)(*pipeline_bind_point);
    vk_layout = HANDLE(VkPipelineLayout, note(call, layout));
    vk_firstSet = first_set;
    if ((*descriptor_sets).len) vk_pDescriptorSets = vk_handles(call, &(*descriptor_sets));
    if (!vk_descriptorSetCount) vk_descriptorSetCount = (*descriptor_sets).len;
    if ((*descriptor_sets).len && (*descriptor_sets).len != vk_descriptorSetCount) die("vkCmdBindDescriptorSets", "pDescriptorSets and descriptorSetCount differ");
    vk_pDynamicOffsets = (const uint32_t *)(*dynamic_offsets).data;
    if (!vk_dynamicOffsetCount) vk_dynamicOffsetCount = (*dynamic_offsets).len;
    if ((*dynamic_offsets).len && (*dynamic_offsets).len != vk_dynamicOffsetCount) die("vkCmdBindDescriptorSets", "pDynamicOffsets and dynamicOffsetCount differ");
    vkCmdBindDescriptorSets(vk_commandBuffer, vk_pipelineBindPoint, vk_layout, vk_firstSet, vk_descriptorSetCount, vk_pDescriptorSets, vk_dynamicOffsetCount, vk_pDynamicOffsets);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_dispatch(void *command_buffer, uint32_t group_count_x, uint32_t group_count_y, uint32_t group_count_z) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    uint32_t vk_groupCountX = {0};
    uint32_t vk_groupCountY = {0};
    uint32_t vk_groupCountZ = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_groupCountX = group_count_x;
    vk_groupCountY = group_count_y;
    vk_groupCountZ = group_count_z;
    vkCmdDispatch(vk_commandBuffer, vk_groupCountX, vk_groupCountY, vk_groupCountZ);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__enumerate_device_extension_properties(SpanResult *out, void *physical_device, const VoluteSpan *layer_name) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    const char* vk_pLayerName = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    if ((*layer_name).len) vk_pLayerName = c_string(call, &(*layer_name));
    uint32_t count = 0;
    VkExtensionProperties *made = NULL;
    VkResult result;
    do {
        result = vkEnumerateDeviceExtensionProperties(vk_physicalDevice, vk_pLayerName, &count, NULL);
        if (result < 0) break;
        made = call_allocate(call, count, sizeof *made);
        result = vkEnumerateDeviceExtensionProperties(vk_physicalDevice, vk_pLayerName, &count, made);
    } while (result == VK_INCOMPLETE);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        ExtensionProperties *given = volute_alloc_span(&out->ok.value, count, sizeof *given, "Span(ExtensionProperties)");
        for (uint32_t i = 0; i < count; ++i) from_ExtensionProperties(&given[i], &made[i]);
    }
    call_end(call);
}

void volute_vk__get_physical_device_features_2(PhysicalDeviceFeatures2 *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceFeatures2(out, &made);
    call_end(call);
}

void volute_vk__get_physical_device_16_bit_storage_features(PhysicalDevice16BitStorageFeatures *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDevice16BitStorageFeatures link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_16BIT_STORAGE_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDevice16BitStorageFeatures(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_shader_float_16_int_8_features(PhysicalDeviceShaderFloat16Int8Features *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceShaderFloat16Int8Features link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_FLOAT16_INT8_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceShaderFloat16Int8Features(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_descriptor_indexing_features(PhysicalDeviceDescriptorIndexingFeatures *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceDescriptorIndexingFeatures link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_INDEXING_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceDescriptorIndexingFeatures(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_vulkan_memory_model_features(PhysicalDeviceVulkanMemoryModelFeatures *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceVulkanMemoryModelFeatures link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_MEMORY_MODEL_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceVulkanMemoryModelFeatures(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_acceleration_structure_features_khr(PhysicalDeviceAccelerationStructureFeaturesKHR *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceAccelerationStructureFeaturesKHR link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_FEATURES_KHR;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceAccelerationStructureFeaturesKHR(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_ray_tracing_pipeline_features_khr(PhysicalDeviceRayTracingPipelineFeaturesKHR *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceRayTracingPipelineFeaturesKHR link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_TRACING_PIPELINE_FEATURES_KHR;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceRayTracingPipelineFeaturesKHR(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_ray_query_features_khr(PhysicalDeviceRayQueryFeaturesKHR *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceRayQueryFeaturesKHR link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_QUERY_FEATURES_KHR;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceRayQueryFeaturesKHR(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_scalar_block_layout_features(PhysicalDeviceScalarBlockLayoutFeatures *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceScalarBlockLayoutFeatures link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SCALAR_BLOCK_LAYOUT_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceScalarBlockLayoutFeatures(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_buffer_device_address_features(PhysicalDeviceBufferDeviceAddressFeatures *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceBufferDeviceAddressFeatures link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BUFFER_DEVICE_ADDRESS_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceBufferDeviceAddressFeatures(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_shader_demote_to_helper_invocation_features(PhysicalDeviceShaderDemoteToHelperInvocationFeatures *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceShaderDemoteToHelperInvocationFeatures link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_DEMOTE_TO_HELPER_INVOCATION_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceShaderDemoteToHelperInvocationFeatures(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_subgroup_size_control_features(PhysicalDeviceSubgroupSizeControlFeatures *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceSubgroupSizeControlFeatures link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SUBGROUP_SIZE_CONTROL_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceSubgroupSizeControlFeatures(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_synchronization_2_features(PhysicalDeviceSynchronization2Features *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceSynchronization2Features link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceSynchronization2Features(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_unified_image_layouts_features_khr(PhysicalDeviceUnifiedImageLayoutsFeaturesKHR *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceUnifiedImageLayoutsFeaturesKHR link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_UNIFIED_IMAGE_LAYOUTS_FEATURES_KHR;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceUnifiedImageLayoutsFeaturesKHR(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_dynamic_rendering_features(PhysicalDeviceDynamicRenderingFeatures *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceDynamicRenderingFeatures link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DYNAMIC_RENDERING_FEATURES;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceDynamicRenderingFeatures(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_cooperative_matrix_features_khr(PhysicalDeviceCooperativeMatrixFeaturesKHR *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceCooperativeMatrixFeaturesKHR link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_COOPERATIVE_MATRIX_FEATURES_KHR;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceCooperativeMatrixFeaturesKHR(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_shader_bfloat_16_features_khr(PhysicalDeviceShaderBfloat16FeaturesKHR *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceFeatures2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    VkPhysicalDeviceShaderBfloat16FeaturesKHR link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_BFLOAT16_FEATURES_KHR;
    made.pNext = &link;
    vkGetPhysicalDeviceFeatures2(vk_physicalDevice, &made);
    from_PhysicalDeviceShaderBfloat16FeaturesKHR(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_properties_2(PhysicalDeviceProperties2 *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceProperties2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
    vkGetPhysicalDeviceProperties2(vk_physicalDevice, &made);
    from_PhysicalDeviceProperties2(out, &made);
    call_end(call);
}

void volute_vk__get_physical_device_subgroup_properties(PhysicalDeviceSubgroupProperties *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceProperties2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
    VkPhysicalDeviceSubgroupProperties link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SUBGROUP_PROPERTIES;
    made.pNext = &link;
    vkGetPhysicalDeviceProperties2(vk_physicalDevice, &made);
    from_PhysicalDeviceSubgroupProperties(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_float_controls_properties(PhysicalDeviceFloatControlsProperties *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceProperties2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
    VkPhysicalDeviceFloatControlsProperties link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FLOAT_CONTROLS_PROPERTIES;
    made.pNext = &link;
    vkGetPhysicalDeviceProperties2(vk_physicalDevice, &made);
    from_PhysicalDeviceFloatControlsProperties(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_acceleration_structure_properties_khr(PhysicalDeviceAccelerationStructurePropertiesKHR *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceProperties2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
    VkPhysicalDeviceAccelerationStructurePropertiesKHR link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_PROPERTIES_KHR;
    made.pNext = &link;
    vkGetPhysicalDeviceProperties2(vk_physicalDevice, &made);
    from_PhysicalDeviceAccelerationStructurePropertiesKHR(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_ray_tracing_pipeline_properties_khr(PhysicalDeviceRayTracingPipelinePropertiesKHR *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceProperties2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
    VkPhysicalDeviceRayTracingPipelinePropertiesKHR link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_TRACING_PIPELINE_PROPERTIES_KHR;
    made.pNext = &link;
    vkGetPhysicalDeviceProperties2(vk_physicalDevice, &made);
    from_PhysicalDeviceRayTracingPipelinePropertiesKHR(out, &link);
    call_end(call);
}

void volute_vk__get_physical_device_subgroup_size_control_properties(PhysicalDeviceSubgroupSizeControlProperties *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    VkPhysicalDeviceProperties2 made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
    VkPhysicalDeviceSubgroupSizeControlProperties link;
    memset(&link, 0, sizeof link);
    link.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SUBGROUP_SIZE_CONTROL_PROPERTIES;
    made.pNext = &link;
    vkGetPhysicalDeviceProperties2(vk_physicalDevice, &made);
    from_PhysicalDeviceSubgroupSizeControlProperties(out, &link);
    call_end(call);
}

void volute_vk__device_wait_idle(UnitResult *out, void *device) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    VkResult result = vkDeviceWaitIdle(vk_device);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    call_end(call);
}

void volute_vk__create_image(HandleResult *out, void *device, const ImageCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkImageCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkImageCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_ImageCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkImage made = VK_NULL_HANDLE;
    VkResult result = vkCreateImage(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_image);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__get_image_memory_requirements(MemoryRequirements *out, void *device, void *image) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkImage vk_image = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_image = HANDLE(VkImage, note(call, image));
    VkMemoryRequirements made;
    memset(&made, 0, sizeof made);
    vkGetImageMemoryRequirements(vk_device, vk_image, &made);
    from_MemoryRequirements(out, &made);
    call_end(call);
}

void volute_vk__bind_image_memory(UnitResult *out, void *device, void *image, void *memory, uint64_t memory_offset) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkImage vk_image = {0};
    VkDeviceMemory vk_memory = {0};
    VkDeviceSize vk_memoryOffset = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_image = HANDLE(VkImage, note(call, image));
    vk_memory = HANDLE(VkDeviceMemory, note(call, memory));
    vk_memoryOffset = memory_offset;
    VkResult result = vkBindImageMemory(vk_device, vk_image, vk_memory, vk_memoryOffset);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    hold_noted(call, image, 0);
    call_end(call);
}

void volute_vk__create_image_view(HandleResult *out, void *device, const ImageViewCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkImageViewCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkImageViewCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_ImageViewCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkImageView made = VK_NULL_HANDLE;
    VkResult result = vkCreateImageView(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_image_view);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__create_sampler(HandleResult *out, void *device, const SamplerCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkSamplerCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkSamplerCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_SamplerCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkSampler made = VK_NULL_HANDLE;
    VkResult result = vkCreateSampler(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_sampler);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__cmd_pipeline_barrier_2(void *command_buffer, const DependencyInfo *dependency_info) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    const VkDependencyInfo* vk_pDependencyInfo = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    {
        VkDependencyInfo *one = call_allocate(call, 1, sizeof *one);
        to_DependencyInfo(call, one, &(*dependency_info));
        vk_pDependencyInfo = one;
    }
    vkCmdPipelineBarrier2(vk_commandBuffer, vk_pDependencyInfo);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_copy_buffer(void *command_buffer, void *src_buffer, void *dst_buffer, const VoluteSpan *regions) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkBuffer vk_srcBuffer = {0};
    VkBuffer vk_dstBuffer = {0};
    uint32_t vk_regionCount = {0};
    const VkBufferCopy* vk_pRegions = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_srcBuffer = HANDLE(VkBuffer, note(call, src_buffer));
    vk_dstBuffer = HANDLE(VkBuffer, note(call, dst_buffer));
    if ((*regions).len) {
        VkBufferCopy *many = call_allocate(call, (*regions).len, sizeof *many);
        for (size_t i = 0; i < (*regions).len; ++i) to_BufferCopy(call, &many[i], (const BufferCopy *)(*regions).data + i);
        vk_pRegions = many;
    }
    if (!vk_regionCount) vk_regionCount = (*regions).len;
    if ((*regions).len && (*regions).len != vk_regionCount) die("vkCmdCopyBuffer", "pRegions and regionCount differ");
    vkCmdCopyBuffer(vk_commandBuffer, vk_srcBuffer, vk_dstBuffer, vk_regionCount, vk_pRegions);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_copy_image(void *command_buffer, void *src_image, const int32_t *src_image_layout, void *dst_image, const int32_t *dst_image_layout, const VoluteSpan *regions) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkImage vk_srcImage = {0};
    VkImageLayout vk_srcImageLayout = {0};
    VkImage vk_dstImage = {0};
    VkImageLayout vk_dstImageLayout = {0};
    uint32_t vk_regionCount = {0};
    const VkImageCopy* vk_pRegions = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_srcImage = HANDLE(VkImage, note(call, src_image));
    vk_srcImageLayout = (VkImageLayout)(*src_image_layout);
    vk_dstImage = HANDLE(VkImage, note(call, dst_image));
    vk_dstImageLayout = (VkImageLayout)(*dst_image_layout);
    if ((*regions).len) {
        VkImageCopy *many = call_allocate(call, (*regions).len, sizeof *many);
        for (size_t i = 0; i < (*regions).len; ++i) to_ImageCopy(call, &many[i], (const ImageCopy *)(*regions).data + i);
        vk_pRegions = many;
    }
    if (!vk_regionCount) vk_regionCount = (*regions).len;
    if ((*regions).len && (*regions).len != vk_regionCount) die("vkCmdCopyImage", "pRegions and regionCount differ");
    vkCmdCopyImage(vk_commandBuffer, vk_srcImage, vk_srcImageLayout, vk_dstImage, vk_dstImageLayout, vk_regionCount, vk_pRegions);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_copy_buffer_to_image(void *command_buffer, void *src_buffer, void *dst_image, const int32_t *dst_image_layout, const VoluteSpan *regions) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkBuffer vk_srcBuffer = {0};
    VkImage vk_dstImage = {0};
    VkImageLayout vk_dstImageLayout = {0};
    uint32_t vk_regionCount = {0};
    const VkBufferImageCopy* vk_pRegions = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_srcBuffer = HANDLE(VkBuffer, note(call, src_buffer));
    vk_dstImage = HANDLE(VkImage, note(call, dst_image));
    vk_dstImageLayout = (VkImageLayout)(*dst_image_layout);
    if ((*regions).len) {
        VkBufferImageCopy *many = call_allocate(call, (*regions).len, sizeof *many);
        for (size_t i = 0; i < (*regions).len; ++i) to_BufferImageCopy(call, &many[i], (const BufferImageCopy *)(*regions).data + i);
        vk_pRegions = many;
    }
    if (!vk_regionCount) vk_regionCount = (*regions).len;
    if ((*regions).len && (*regions).len != vk_regionCount) die("vkCmdCopyBufferToImage", "pRegions and regionCount differ");
    vkCmdCopyBufferToImage(vk_commandBuffer, vk_srcBuffer, vk_dstImage, vk_dstImageLayout, vk_regionCount, vk_pRegions);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_copy_image_to_buffer(void *command_buffer, void *src_image, const int32_t *src_image_layout, void *dst_buffer, const VoluteSpan *regions) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkImage vk_srcImage = {0};
    VkImageLayout vk_srcImageLayout = {0};
    VkBuffer vk_dstBuffer = {0};
    uint32_t vk_regionCount = {0};
    const VkBufferImageCopy* vk_pRegions = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_srcImage = HANDLE(VkImage, note(call, src_image));
    vk_srcImageLayout = (VkImageLayout)(*src_image_layout);
    vk_dstBuffer = HANDLE(VkBuffer, note(call, dst_buffer));
    if ((*regions).len) {
        VkBufferImageCopy *many = call_allocate(call, (*regions).len, sizeof *many);
        for (size_t i = 0; i < (*regions).len; ++i) to_BufferImageCopy(call, &many[i], (const BufferImageCopy *)(*regions).data + i);
        vk_pRegions = many;
    }
    if (!vk_regionCount) vk_regionCount = (*regions).len;
    if ((*regions).len && (*regions).len != vk_regionCount) die("vkCmdCopyImageToBuffer", "pRegions and regionCount differ");
    vkCmdCopyImageToBuffer(vk_commandBuffer, vk_srcImage, vk_srcImageLayout, vk_dstBuffer, vk_regionCount, vk_pRegions);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__create_graphics_pipelines(SpanResult *out, void *device, void *pipeline_cache, const VoluteSpan *create_infos) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkPipelineCache vk_pipelineCache = {0};
    uint32_t vk_createInfoCount = {0};
    const VkGraphicsPipelineCreateInfo* vk_pCreateInfos = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_pipelineCache = pipeline_cache ? HANDLE(VkPipelineCache, note(call, pipeline_cache)) : VK_NULL_HANDLE;
    if ((*create_infos).len) {
        VkGraphicsPipelineCreateInfo *many = call_allocate(call, (*create_infos).len, sizeof *many);
        for (size_t i = 0; i < (*create_infos).len; ++i) to_GraphicsPipelineCreateInfo(call, &many[i], (const GraphicsPipelineCreateInfo *)(*create_infos).data + i);
        vk_pCreateInfos = many;
    }
    if (!vk_createInfoCount) vk_createInfoCount = (*create_infos).len;
    if ((*create_infos).len && (*create_infos).len != vk_createInfoCount) die("vkCreateGraphicsPipelines", "pCreateInfos and createInfoCount differ");
    size_t count = vk_createInfoCount;
    VkPipeline *made = call_allocate(call, count, sizeof *made);
    VkResult result = vkCreateGraphicsPipelines(vk_device, vk_pipelineCache, vk_createInfoCount, vk_pCreateInfos, NULL, made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        void **given = volute_alloc_span(&out->ok.value, count, sizeof *given, "Span(Pipeline)");
        for (uint32_t i = 0; i < count; ++i) {
            Object *object = object_new(made[i], device, destroy_pipeline);
            object_hold(object, device);
            hold_noted(call, object, 0);
            given[i] = boxed(object);
        }
    }
    call_end(call);
}

void volute_vk__cmd_begin_rendering(void *command_buffer, const RenderingInfo *rendering_info) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    const VkRenderingInfo* vk_pRenderingInfo = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    {
        VkRenderingInfo *one = call_allocate(call, 1, sizeof *one);
        to_RenderingInfo(call, one, &(*rendering_info));
        vk_pRenderingInfo = one;
    }
    vkCmdBeginRendering(vk_commandBuffer, vk_pRenderingInfo);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_end_rendering(void *command_buffer) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vkCmdEndRendering(vk_commandBuffer);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_set_viewport(void *command_buffer, uint32_t first_viewport, const VoluteSpan *viewports) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    uint32_t vk_firstViewport = {0};
    uint32_t vk_viewportCount = {0};
    const VkViewport* vk_pViewports = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_firstViewport = first_viewport;
    if ((*viewports).len) {
        VkViewport *many = call_allocate(call, (*viewports).len, sizeof *many);
        for (size_t i = 0; i < (*viewports).len; ++i) to_Viewport(call, &many[i], (const Viewport *)(*viewports).data + i);
        vk_pViewports = many;
    }
    if (!vk_viewportCount) vk_viewportCount = (*viewports).len;
    if ((*viewports).len && (*viewports).len != vk_viewportCount) die("vkCmdSetViewport", "pViewports and viewportCount differ");
    vkCmdSetViewport(vk_commandBuffer, vk_firstViewport, vk_viewportCount, vk_pViewports);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_set_scissor(void *command_buffer, uint32_t first_scissor, const VoluteSpan *scissors) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    uint32_t vk_firstScissor = {0};
    uint32_t vk_scissorCount = {0};
    const VkRect2D* vk_pScissors = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_firstScissor = first_scissor;
    if ((*scissors).len) {
        VkRect2D *many = call_allocate(call, (*scissors).len, sizeof *many);
        for (size_t i = 0; i < (*scissors).len; ++i) to_Rect2D(call, &many[i], (const Rect2D *)(*scissors).data + i);
        vk_pScissors = many;
    }
    if (!vk_scissorCount) vk_scissorCount = (*scissors).len;
    if ((*scissors).len && (*scissors).len != vk_scissorCount) die("vkCmdSetScissor", "pScissors and scissorCount differ");
    vkCmdSetScissor(vk_commandBuffer, vk_firstScissor, vk_scissorCount, vk_pScissors);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_bind_vertex_buffers(void *command_buffer, uint32_t first_binding, const VoluteSpan *buffers, const VoluteSpan *offsets) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    uint32_t vk_firstBinding = {0};
    uint32_t vk_bindingCount = {0};
    const VkBuffer* vk_pBuffers = {0};
    const VkDeviceSize* vk_pOffsets = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_firstBinding = first_binding;
    if ((*buffers).len) vk_pBuffers = vk_handles(call, &(*buffers));
    if (!vk_bindingCount) vk_bindingCount = (*buffers).len;
    if ((*buffers).len && (*buffers).len != vk_bindingCount) die("vkCmdBindVertexBuffers", "pBuffers and bindingCount differ");
    vk_pOffsets = (const VkDeviceSize *)(*offsets).data;
    if (!vk_bindingCount) vk_bindingCount = (*offsets).len;
    if ((*offsets).len && (*offsets).len != vk_bindingCount) die("vkCmdBindVertexBuffers", "pOffsets and bindingCount differ");
    vkCmdBindVertexBuffers(vk_commandBuffer, vk_firstBinding, vk_bindingCount, vk_pBuffers, vk_pOffsets);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_bind_index_buffer(void *command_buffer, void *buffer, uint64_t offset, const int32_t *index_type) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkBuffer vk_buffer = {0};
    VkDeviceSize vk_offset = {0};
    VkIndexType vk_indexType = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_buffer = buffer ? HANDLE(VkBuffer, note(call, buffer)) : VK_NULL_HANDLE;
    vk_offset = offset;
    vk_indexType = (VkIndexType)(*index_type);
    vkCmdBindIndexBuffer(vk_commandBuffer, vk_buffer, vk_offset, vk_indexType);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_draw(void *command_buffer, uint32_t vertex_count, uint32_t instance_count, uint32_t first_vertex, uint32_t first_instance) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    uint32_t vk_vertexCount = {0};
    uint32_t vk_instanceCount = {0};
    uint32_t vk_firstVertex = {0};
    uint32_t vk_firstInstance = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_vertexCount = vertex_count;
    vk_instanceCount = instance_count;
    vk_firstVertex = first_vertex;
    vk_firstInstance = first_instance;
    vkCmdDraw(vk_commandBuffer, vk_vertexCount, vk_instanceCount, vk_firstVertex, vk_firstInstance);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_draw_indexed(void *command_buffer, uint32_t index_count, uint32_t instance_count, uint32_t first_index, uint32_t vertex_offset, uint32_t first_instance) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    uint32_t vk_indexCount = {0};
    uint32_t vk_instanceCount = {0};
    uint32_t vk_firstIndex = {0};
    int32_t vk_vertexOffset = {0};
    uint32_t vk_firstInstance = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_indexCount = index_count;
    vk_instanceCount = instance_count;
    vk_firstIndex = first_index;
    vk_vertexOffset = vertex_offset;
    vk_firstInstance = first_instance;
    vkCmdDrawIndexed(vk_commandBuffer, vk_indexCount, vk_instanceCount, vk_firstIndex, vk_vertexOffset, vk_firstInstance);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

uint64_t volute_vk__get_buffer_device_address(void *device, const BufferDeviceAddressInfo *info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkBufferDeviceAddressInfo* vk_pInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkBufferDeviceAddressInfo *one = call_allocate(call, 1, sizeof *one);
        to_BufferDeviceAddressInfo(call, one, &(*info));
        vk_pInfo = one;
    }
    uint64_t given = vkGetBufferDeviceAddress(vk_device, vk_pInfo);
    call_end(call);
    return given;
}

void volute_vk__create_acceleration_structure_khr(HandleResult *out, void *device, const AccelerationStructureCreateInfoKHR *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkAccelerationStructureCreateInfoKHR* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkAccelerationStructureCreateInfoKHR *one = call_allocate(call, 1, sizeof *one);
        to_AccelerationStructureCreateInfoKHR(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkAccelerationStructureKHR made = VK_NULL_HANDLE;
    VkResult result = vkCreateAccelerationStructureKHR(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_acceleration_structure_khr);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__get_acceleration_structure_build_sizes_khr(AccelerationStructureBuildSizesInfoKHR *out, void *device, const int32_t *build_type, const AccelerationStructureBuildGeometryInfoKHR *build_info, const VoluteSpan *max_primitive_counts) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkAccelerationStructureBuildTypeKHR vk_buildType = {0};
    const VkAccelerationStructureBuildGeometryInfoKHR* vk_pBuildInfo = {0};
    const uint32_t* vk_pMaxPrimitiveCounts = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_buildType = (VkAccelerationStructureBuildTypeKHR)(*build_type);
    {
        VkAccelerationStructureBuildGeometryInfoKHR *one = call_allocate(call, 1, sizeof *one);
        to_AccelerationStructureBuildGeometryInfoKHR(call, one, &(*build_info));
        vk_pBuildInfo = one;
    }
    vk_pMaxPrimitiveCounts = (const uint32_t *)(*max_primitive_counts).data;
    if ((*max_primitive_counts).len && (*max_primitive_counts).len != vk_pBuildInfo->geometryCount) die("vkGetAccelerationStructureBuildSizesKHR", "pMaxPrimitiveCounts and pBuildInfo->geometryCount differ");
    VkAccelerationStructureBuildSizesInfoKHR made;
    memset(&made, 0, sizeof made);
    made.sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_BUILD_SIZES_INFO_KHR;
    vkGetAccelerationStructureBuildSizesKHR(vk_device, vk_buildType, vk_pBuildInfo, vk_pMaxPrimitiveCounts, &made);
    from_AccelerationStructureBuildSizesInfoKHR(out, &made);
    call_end(call);
}

void volute_vk__cmd_build_acceleration_structures_khr(void *command_buffer, const VoluteSpan *infos, const VoluteSpan *build_range_infos) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    uint32_t vk_infoCount = {0};
    const VkAccelerationStructureBuildGeometryInfoKHR* vk_pInfos = {0};
    const VkAccelerationStructureBuildRangeInfoKHR* const* vk_ppBuildRangeInfos = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    if ((*infos).len) {
        VkAccelerationStructureBuildGeometryInfoKHR *many = call_allocate(call, (*infos).len, sizeof *many);
        for (size_t i = 0; i < (*infos).len; ++i) to_AccelerationStructureBuildGeometryInfoKHR(call, &many[i], (const AccelerationStructureBuildGeometryInfoKHR *)(*infos).data + i);
        vk_pInfos = many;
    }
    if (!vk_infoCount) vk_infoCount = (*infos).len;
    if ((*infos).len && (*infos).len != vk_infoCount) die("vkCmdBuildAccelerationStructuresKHR", "pInfos and infoCount differ");
    if ((*build_range_infos).len) {
        const VkAccelerationStructureBuildRangeInfoKHR **many = call_allocate(call, (*build_range_infos).len, sizeof *many);
        for (size_t i = 0; i < (*build_range_infos).len; ++i) {
            const VoluteSpan *row = (const VoluteSpan *)(*build_range_infos).data + i;
            VkAccelerationStructureBuildRangeInfoKHR *each = call_allocate(call, row->len, sizeof *each);
            for (size_t j = 0; j < row->len; ++j) to_AccelerationStructureBuildRangeInfoKHR(call, &each[j], (const AccelerationStructureBuildRangeInfoKHR *)row->data + j);
            many[i] = each;
        }
        vk_ppBuildRangeInfos = many;
    }
    if (!vk_infoCount) vk_infoCount = (*build_range_infos).len;
    if ((*build_range_infos).len && (*build_range_infos).len != vk_infoCount) die("vkCmdBuildAccelerationStructuresKHR", "ppBuildRangeInfos and infoCount differ");
    if (build_range_infos->len != vk_infoCount) die("vkCmdBuildAccelerationStructuresKHR", "ppBuildRangeInfos and infoCount differ");
    for (uint32_t i = 0; i < vk_infoCount; ++i) {
        if (((const VoluteSpan *)build_range_infos->data)[i].len != vk_pInfos[i].geometryCount) die("vkCmdBuildAccelerationStructuresKHR", "ppBuildRangeInfos and geometryCount differ");
    }
    vkCmdBuildAccelerationStructuresKHR(vk_commandBuffer, vk_infoCount, vk_pInfos, vk_ppBuildRangeInfos);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__create_ray_tracing_pipelines_khr(SpanResult *out, void *device, void *deferred_operation, void *pipeline_cache, const VoluteSpan *create_infos) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkDeferredOperationKHR vk_deferredOperation = {0};
    VkPipelineCache vk_pipelineCache = {0};
    uint32_t vk_createInfoCount = {0};
    const VkRayTracingPipelineCreateInfoKHR* vk_pCreateInfos = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_deferredOperation = deferred_operation ? HANDLE(VkDeferredOperationKHR, note(call, deferred_operation)) : VK_NULL_HANDLE;
    vk_pipelineCache = pipeline_cache ? HANDLE(VkPipelineCache, note(call, pipeline_cache)) : VK_NULL_HANDLE;
    if ((*create_infos).len) {
        VkRayTracingPipelineCreateInfoKHR *many = call_allocate(call, (*create_infos).len, sizeof *many);
        for (size_t i = 0; i < (*create_infos).len; ++i) to_RayTracingPipelineCreateInfoKHR(call, &many[i], (const RayTracingPipelineCreateInfoKHR *)(*create_infos).data + i);
        vk_pCreateInfos = many;
    }
    if (!vk_createInfoCount) vk_createInfoCount = (*create_infos).len;
    if ((*create_infos).len && (*create_infos).len != vk_createInfoCount) die("vkCreateRayTracingPipelinesKHR", "pCreateInfos and createInfoCount differ");
    size_t count = vk_createInfoCount;
    VkPipeline *made = call_allocate(call, count, sizeof *made);
    VkResult result = vkCreateRayTracingPipelinesKHR(vk_device, vk_deferredOperation, vk_pipelineCache, vk_createInfoCount, vk_pCreateInfos, NULL, made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        void **given = volute_alloc_span(&out->ok.value, count, sizeof *given, "Span(Pipeline)");
        for (uint32_t i = 0; i < count; ++i) {
            Object *object = object_new(made[i], device, destroy_pipeline);
            object_hold(object, device);
            hold_noted(call, object, 0);
            given[i] = boxed(object);
        }
    }
    call_end(call);
}

void volute_vk__get_ray_tracing_shader_group_handles_khr(SpanResult *out, void *device, void *pipeline, uint32_t first_group, uint32_t group_count, uint64_t data_size) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    VkPipeline vk_pipeline = {0};
    uint32_t vk_firstGroup = {0};
    uint32_t vk_groupCount = {0};
    size_t vk_dataSize = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    vk_pipeline = HANDLE(VkPipeline, note(call, pipeline));
    vk_firstGroup = first_group;
    vk_groupCount = group_count;
    vk_dataSize = data_size;
    size_t count = vk_dataSize;
    uint8_t *made = call_allocate(call, count, sizeof *made);
    VkResult result = vkGetRayTracingShaderGroupHandlesKHR(vk_device, vk_pipeline, vk_firstGroup, vk_groupCount, vk_dataSize, made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        uint8_t *given = volute_alloc_span(&out->ok.value, count, 1, "Span(u8)");
        if (count) memcpy(given, made, count);
    }
    call_end(call);
}

void volute_vk__cmd_trace_rays_khr(void *command_buffer, const StridedDeviceAddressRegionKHR *raygen_shader_binding_table, const StridedDeviceAddressRegionKHR *miss_shader_binding_table, const StridedDeviceAddressRegionKHR *hit_shader_binding_table, const StridedDeviceAddressRegionKHR *callable_shader_binding_table, uint32_t width, uint32_t height, uint32_t depth) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    const VkStridedDeviceAddressRegionKHR* vk_pRaygenShaderBindingTable = {0};
    const VkStridedDeviceAddressRegionKHR* vk_pMissShaderBindingTable = {0};
    const VkStridedDeviceAddressRegionKHR* vk_pHitShaderBindingTable = {0};
    const VkStridedDeviceAddressRegionKHR* vk_pCallableShaderBindingTable = {0};
    uint32_t vk_width = {0};
    uint32_t vk_height = {0};
    uint32_t vk_depth = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    {
        VkStridedDeviceAddressRegionKHR *one = call_allocate(call, 1, sizeof *one);
        to_StridedDeviceAddressRegionKHR(call, one, &(*raygen_shader_binding_table));
        vk_pRaygenShaderBindingTable = one;
    }
    {
        VkStridedDeviceAddressRegionKHR *one = call_allocate(call, 1, sizeof *one);
        to_StridedDeviceAddressRegionKHR(call, one, &(*miss_shader_binding_table));
        vk_pMissShaderBindingTable = one;
    }
    {
        VkStridedDeviceAddressRegionKHR *one = call_allocate(call, 1, sizeof *one);
        to_StridedDeviceAddressRegionKHR(call, one, &(*hit_shader_binding_table));
        vk_pHitShaderBindingTable = one;
    }
    {
        VkStridedDeviceAddressRegionKHR *one = call_allocate(call, 1, sizeof *one);
        to_StridedDeviceAddressRegionKHR(call, one, &(*callable_shader_binding_table));
        vk_pCallableShaderBindingTable = one;
    }
    vk_width = width;
    vk_height = height;
    vk_depth = depth;
    vkCmdTraceRaysKHR(vk_commandBuffer, vk_pRaygenShaderBindingTable, vk_pMissShaderBindingTable, vk_pHitShaderBindingTable, vk_pCallableShaderBindingTable, vk_width, vk_height, vk_depth);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_push_constants(void *command_buffer, void *layout, const uint32_t *stage_flags, uint32_t offset, const VoluteSpan *values) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkPipelineLayout vk_layout = {0};
    VkShaderStageFlags vk_stageFlags = {0};
    uint32_t vk_offset = {0};
    uint32_t vk_size = {0};
    const void* vk_pValues = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_layout = HANDLE(VkPipelineLayout, note(call, layout));
    vk_stageFlags = (VkShaderStageFlags)(*stage_flags);
    vk_offset = offset;
    vk_pValues = (*values).data;
    if (!vk_size) vk_size = (*values).len;
    if ((*values).len && (*values).len != vk_size) die("vkCmdPushConstants", "pValues and size differ");
    vkCmdPushConstants(vk_commandBuffer, vk_layout, vk_stageFlags, vk_offset, vk_size, vk_pValues);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_fill_buffer(void *command_buffer, void *dst_buffer, uint64_t dst_offset, uint64_t size, uint32_t data) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkBuffer vk_dstBuffer = {0};
    VkDeviceSize vk_dstOffset = {0};
    VkDeviceSize vk_size = {0};
    uint32_t vk_data = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_dstBuffer = HANDLE(VkBuffer, note(call, dst_buffer));
    vk_dstOffset = dst_offset;
    vk_size = size;
    vk_data = data;
    vkCmdFillBuffer(vk_commandBuffer, vk_dstBuffer, vk_dstOffset, vk_size, vk_data);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__cmd_set_cull_mode(void *command_buffer, const uint32_t *cull_mode) {
    Call frame = {0};
    Call *call = &frame;
    VkCommandBuffer vk_commandBuffer = {0};
    VkCullModeFlags vk_cullMode = {0};
    vk_commandBuffer = HANDLE(VkCommandBuffer, note(call, command_buffer));
    vk_cullMode = (VkCullModeFlags)(*cull_mode);
    vkCmdSetCullMode(vk_commandBuffer, vk_cullMode);
    hold_noted(call, command_buffer, 0);
    call_end(call);
}

void volute_vk__create_fence(HandleResult *out, void *device, const FenceCreateInfo *create_info) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    const VkFenceCreateInfo* vk_pCreateInfo = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    {
        VkFenceCreateInfo *one = call_allocate(call, 1, sizeof *one);
        to_FenceCreateInfo(call, one, &(*create_info));
        vk_pCreateInfo = one;
    }
    VkFence made = VK_NULL_HANDLE;
    VkResult result = vkCreateFence(vk_device, vk_pCreateInfo, NULL, &made);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        Object *object = object_new(made, device, destroy_fence);
        object_hold(object, device);
        hold_noted(call, object, 0);
        out->ok.tag = VOLUTE_OK;
        out->ok.value = boxed(object);
    }
    call_end(call);
}

void volute_vk__wait_for_fences(UnitResult *out, void *device, const VoluteSpan *fences, uint32_t wait_all) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    uint32_t vk_fenceCount = {0};
    const VkFence* vk_pFences = {0};
    VkBool32 vk_waitAll = {0};
    uint64_t vk_timeout = {0};
    vk_timeout = UINT64_MAX;
    vk_device = HANDLE(VkDevice, note(call, device));
    if ((*fences).len) vk_pFences = vk_handles(call, &(*fences));
    if (!vk_fenceCount) vk_fenceCount = (*fences).len;
    if ((*fences).len && (*fences).len != vk_fenceCount) die("vkWaitForFences", "pFences and fenceCount differ");
    vk_waitAll = wait_all ? VK_TRUE : VK_FALSE;
    VkResult result = vkWaitForFences(vk_device, vk_fenceCount, vk_pFences, vk_waitAll, vk_timeout);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    call_end(call);
}

void volute_vk__reset_fences(UnitResult *out, void *device, const VoluteSpan *fences) {
    Call frame = {0};
    Call *call = &frame;
    VkDevice vk_device = {0};
    uint32_t vk_fenceCount = {0};
    const VkFence* vk_pFences = {0};
    vk_device = HANDLE(VkDevice, note(call, device));
    if ((*fences).len) vk_pFences = vk_handles(call, &(*fences));
    if (!vk_fenceCount) vk_fenceCount = (*fences).len;
    if ((*fences).len && (*fences).len != vk_fenceCount) die("vkResetFences", "pFences and fenceCount differ");
    VkResult result = vkResetFences(vk_device, vk_fenceCount, vk_pFences);
    out->tag = VOLUTE_OK;
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    }
    for (size_t i = 0; i < fences->len; ++i) object_release_held(object_at(fences, i), 1);
    call_end(call);
}

void volute_vk__get_physical_device_cooperative_matrix_properties_khr(SpanResult *out, void *physical_device) {
    Call frame = {0};
    Call *call = &frame;
    VkPhysicalDevice vk_physicalDevice = {0};
    vk_physicalDevice = HANDLE(VkPhysicalDevice, note(call, physical_device));
    uint32_t count = 0;
    VkCooperativeMatrixPropertiesKHR *made = NULL;
    VkResult result;
    do {
        result = vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR(vk_physicalDevice, &count, NULL);
        if (result < 0) break;
        made = call_allocate(call, count, sizeof *made);
        for (uint32_t i = 0; i < count; ++i) made[i].sType = VK_STRUCTURE_TYPE_COOPERATIVE_MATRIX_PROPERTIES_KHR;
        result = vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR(vk_physicalDevice, &count, made);
    } while (result == VK_INCOMPLETE);
    if (result < 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = result;
    } else {
        out->ok.tag = VOLUTE_OK;
        CooperativeMatrixPropertiesKHR *given = volute_alloc_span(&out->ok.value, count, sizeof *given, "Span(CooperativeMatrixPropertiesKHR)");
        for (uint32_t i = 0; i < count; ++i) from_CooperativeMatrixPropertiesKHR(&given[i], &made[i]);
    }
    call_end(call);
}

void volute_vk__write_memory_f32(UnitResult *out, void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    write_memory(out, device, memory, offset, values->data, values->len * sizeof(float));
}

void volute_vk__read_memory_f32(SpanResult *out, void *device, void *memory, uint64_t offset, size_t count) {
    read_memory(out, device, memory, offset, count, sizeof(float), "Span(f32)");
}

void volute_vk__write_memory_u32(UnitResult *out, void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    write_memory(out, device, memory, offset, values->data, values->len * sizeof(uint32_t));
}

void volute_vk__read_memory_u32(SpanResult *out, void *device, void *memory, uint64_t offset, size_t count) {
    read_memory(out, device, memory, offset, count, sizeof(uint32_t), "Span(u32)");
}

void volute_vk__write_memory_u8(UnitResult *out, void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    write_memory(out, device, memory, offset, values->data, values->len * sizeof(uint8_t));
}

void volute_vk__read_memory_u8(SpanResult *out, void *device, void *memory, uint64_t offset, size_t count) {
    read_memory(out, device, memory, offset, count, sizeof(uint8_t), "Span(u8)");
}

void volute_vk__write_memory_acceleration_structure_instance_khr(UnitResult *out, void *device, void *memory, uint64_t offset, const VoluteSpan *values) {
    Call frame = {0};
    Call *call = &frame;
    VkAccelerationStructureInstanceKHR *written = call_allocate(call, values->len, sizeof *written);
    for (size_t i = 0; i < values->len; ++i) to_AccelerationStructureInstanceKHR(call, &written[i], (const AccelerationStructureInstanceKHR *)values->data + i);
    write_memory(out, device, memory, offset, written, values->len * sizeof *written);
    hold_noted(call, memory, 0);
    call_end(call);
}

