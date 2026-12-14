#include "volute_runtime.h"

#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <webgpu/webgpu.h>
#include <webgpu/wgpu.h>

enum {
    PIPELINE_FILL = 0,
    PIPELINE_UNARY = 1,
    PIPELINE_BINARY = 2,
    PIPELINE_BINARY_SCALAR = 3,
    PIPELINE_REDUCE_AXIS = 4,
    PIPELINE_SUM_ALL = 5,
    PIPELINE_MATMUL = 6,
    PIPELINE_COUNT = 7,
    SCALAR_PARAMS_LEN = 21,
    MAX_WG_PER_DIM = 65535,
};

static const char *const PIPELINE_ENTRIES[PIPELINE_COUNT] = {
    "fill_kernel",
    "unary_kernel",
    "binary_kernel",
    "binary_scalar_kernel",
    "reduce_axis_kernel",
    "sum_all_kernel",
    "matmul_kernel",
};

typedef struct {
    WGPUInstance instance;
    WGPUAdapter adapter;
    WGPUDevice device;
    WGPUQueue queue;
    WGPUShaderModule shader;
    WGPUComputePipeline pipelines[PIPELINE_COUNT];
    bool has_f16;
    bool has_coop_matrix;
} VoluteWgpuDevice;

typedef struct {
    WGPUDevice device;
    WGPUBuffer buffer;
    uint64_t byte_size;
} VoluteWgpuBuffer;

typedef struct {
    WGPUAdapter adapter;
    bool done;
} AdapterResult;

typedef struct {
    WGPUDevice device;
    bool done;
    bool quiet;
} DeviceResult;

typedef struct {
    WGPUMapAsyncStatus status;
    bool done;
} MapResult;

static void die_wgpu(const char *msg) {
    fprintf(stderr, "volute wgpu-native error: %s\n", msg);
    abort();
}

static uint64_t checked_byte_size(size_t count, size_t elem_size) {
    size_t n = count > 0 ? count : 1;
    if (n > SIZE_MAX / elem_size) die_wgpu("buffer size overflow");
    return (uint64_t)n * (uint64_t)elem_size;
}

static void split_1d_grid(uint32_t total_groups, uint32_t *gx, uint32_t *gy) {
    if (total_groups <= MAX_WG_PER_DIM) {
        *gx = total_groups;
        *gy = 1;
        return;
    }
    *gx = MAX_WG_PER_DIM;
    *gy = (total_groups + MAX_WG_PER_DIM - 1u) / MAX_WG_PER_DIM;
    if (*gy > MAX_WG_PER_DIM) die_wgpu("dispatch exceeds 2D workgroup grid limit");
}

static WGPUBindGroupEntry buffer_entry(uint32_t binding, WGPUBuffer buf) {
    WGPUBindGroupEntry entry = WGPU_BIND_GROUP_ENTRY_INIT;
    entry.binding = binding;
    entry.buffer = buf;
    entry.offset = 0;
    entry.size = WGPU_WHOLE_SIZE;
    return entry;
}

static void on_adapter(WGPURequestAdapterStatus status,
                       WGPUAdapter adapter,
                       WGPUStringView message,
                       void *userdata1,
                       void *userdata2) {
    (void)userdata2;
    AdapterResult *res = (AdapterResult *)userdata1;
    if (status == WGPURequestAdapterStatus_Success) {
        res->adapter = adapter;
    } else if (message.data && message.length) {
        fprintf(stderr, "wgpu adapter error: %.*s\n", (int)message.length, message.data);
    }
    res->done = true;
}

static void on_device(WGPURequestDeviceStatus status,
                      WGPUDevice device,
                      WGPUStringView message,
                      void *userdata1,
                      void *userdata2) {
    (void)userdata2;
    DeviceResult *res = (DeviceResult *)userdata1;
    if (status == WGPURequestDeviceStatus_Success) {
        res->device = device;
    } else if (!res->quiet && message.data && message.length) {
        fprintf(stderr, "wgpu device error: %.*s\n", (int)message.length, message.data);
    }
    res->done = true;
}

static void on_uncaptured_error(WGPUDevice const *device,
                                WGPUErrorType type,
                                WGPUStringView message,
                                void *userdata1,
                                void *userdata2) {
    (void)device;
    (void)userdata1;
    (void)userdata2;
    fprintf(stderr, "wgpu uncaptured error (%u): %.*s\n",
            (unsigned)type, (int)message.length, message.data ? message.data : "");
    abort();
}

static void on_buffer_map(WGPUMapAsyncStatus status,
                          WGPUStringView message,
                          void *userdata1,
                          void *userdata2) {
    (void)userdata2;
    MapResult *res = (MapResult *)userdata1;
    res->status = status;
    res->done = true;
    if (status != WGPUMapAsyncStatus_Success && message.data && message.length) {
        fprintf(stderr, "wgpu map error: %.*s\n", (int)message.length, message.data);
    }
}

static WGPUDevice request_device_with_features(WGPUInstance instance,
                                               WGPUAdapter adapter,
                                               const WGPUFeatureName *features,
                                               size_t feature_count,
                                               bool quiet) {
    WGPUDeviceDescriptor desc = WGPU_DEVICE_DESCRIPTOR_INIT;
    desc.requiredFeatureCount = feature_count;
    desc.requiredFeatures = feature_count ? features : NULL;
    desc.uncapturedErrorCallbackInfo.callback = on_uncaptured_error;
    DeviceResult res = { NULL, false, quiet };
    WGPURequestDeviceCallbackInfo cb = WGPU_REQUEST_DEVICE_CALLBACK_INFO_INIT;
    cb.mode = WGPUCallbackMode_AllowSpontaneous;
    cb.callback = on_device;
    cb.userdata1 = &res;
    wgpuAdapterRequestDevice(adapter, &desc, cb);
    while (!res.done) {
        wgpuInstanceProcessEvents(instance);
    }
    return res.device;
}

static void release_device(void *ptr) {
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)ptr;
    if (!dev) return;
    if (dev->device) wgpuDevicePoll(dev->device, WGPU_TRUE, NULL);
    for (int i = 0; i < PIPELINE_COUNT; i++) {
        if (dev->pipelines[i]) wgpuComputePipelineRelease(dev->pipelines[i]);
    }
    if (dev->shader) wgpuShaderModuleRelease(dev->shader);
    if (dev->queue) wgpuQueueRelease(dev->queue);
    if (dev->device) wgpuDeviceRelease(dev->device);
    if (dev->adapter) wgpuAdapterRelease(dev->adapter);
    if (dev->instance) wgpuInstanceRelease(dev->instance);
    free(dev);
}

static void release_buffer(void *ptr) {
    VoluteWgpuBuffer *buf = (VoluteWgpuBuffer *)ptr;
    if (!buf) return;
    if (buf->buffer) wgpuBufferRelease(buf->buffer);
    if (buf->device) wgpuDeviceRelease(buf->device);
    free(buf);
}

static WGPUBuffer create_params_buffer(VoluteWgpuDevice *dev,
                                       const int32_t *params,
                                       size_t count) {
    uint64_t byte_size = checked_byte_size(count, sizeof(int32_t));
    WGPUBufferDescriptor desc = WGPU_BUFFER_DESCRIPTOR_INIT;
    desc.size = byte_size;
    desc.usage = WGPUBufferUsage_Storage | WGPUBufferUsage_CopyDst;
    WGPUBuffer buf = wgpuDeviceCreateBuffer(dev->device, &desc);
    if (!buf) die_wgpu("failed to create params buffer");
    if (count > 0) {
        wgpuQueueWriteBuffer(dev->queue, buf, 0, params, (size_t)byte_size);
    }
    return buf;
}

static void submit_dispatch(VoluteWgpuDevice *dev,
                            uint32_t pipeline_id,
                            const int32_t *params,
                            size_t params_count,
                            const WGPUBindGroupEntry *extra_entries,
                            size_t extra_count,
                            uint32_t gx,
                            uint32_t gy,
                            uint32_t gz) {
    if (pipeline_id >= PIPELINE_COUNT) die_wgpu("invalid pipeline id");
    if (extra_count > 3) die_wgpu("too many bind group entries");
    WGPUBuffer pbuf = create_params_buffer(dev, params, params_count);

    WGPUBindGroupEntry entries[4];
    entries[0] = buffer_entry(0, pbuf);
    for (size_t i = 0; i < extra_count; i++) {
        entries[i + 1] = extra_entries[i];
    }

    WGPUComputePipeline pipeline = dev->pipelines[pipeline_id];
    WGPUBindGroupLayout layout = wgpuComputePipelineGetBindGroupLayout(pipeline, 0);
    if (!layout) die_wgpu("failed to get bind group layout");
    WGPUBindGroupDescriptor bg_desc = WGPU_BIND_GROUP_DESCRIPTOR_INIT;
    bg_desc.layout = layout;
    bg_desc.entryCount = 1 + extra_count;
    bg_desc.entries = entries;
    WGPUBindGroup bg = wgpuDeviceCreateBindGroup(dev->device, &bg_desc);
    if (!bg) die_wgpu("failed to create bind group");

    WGPUCommandEncoderDescriptor enc_desc = WGPU_COMMAND_ENCODER_DESCRIPTOR_INIT;
    WGPUCommandEncoder encoder = wgpuDeviceCreateCommandEncoder(dev->device, &enc_desc);
    if (!encoder) die_wgpu("failed to create command encoder");
    WGPUComputePassDescriptor pass_desc = WGPU_COMPUTE_PASS_DESCRIPTOR_INIT;
    WGPUComputePassEncoder pass = wgpuCommandEncoderBeginComputePass(encoder, &pass_desc);
    if (!pass) die_wgpu("failed to begin compute pass");
    wgpuComputePassEncoderSetPipeline(pass, pipeline);
    wgpuComputePassEncoderSetBindGroup(pass, 0, bg, 0, NULL);
    wgpuComputePassEncoderDispatchWorkgroups(pass, gx, gy, gz);
    wgpuComputePassEncoderEnd(pass);
    wgpuComputePassEncoderRelease(pass);

    WGPUCommandBufferDescriptor cmd_desc = WGPU_COMMAND_BUFFER_DESCRIPTOR_INIT;
    WGPUCommandBuffer cmd = wgpuCommandEncoderFinish(encoder, &cmd_desc);
    if (!cmd) die_wgpu("failed to finish command buffer");
    wgpuQueueSubmit(dev->queue, 1, &cmd);

    wgpuCommandBufferRelease(cmd);
    wgpuCommandEncoderRelease(encoder);
    wgpuBindGroupRelease(bg);
    wgpuBindGroupLayoutRelease(layout);
    wgpuBufferRelease(pbuf);
}

/*
 * Public FFI entrypoints
 */

VoluteHostRef volute_wgpu__device_create(const VoluteSpan *wgsl_span) {
    const char *src_data = (const char *)wgsl_span->data;
    size_t src_len = (size_t)wgsl_span->len;

    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)calloc(1, sizeof(VoluteWgpuDevice));
    if (!dev) die_wgpu("out of memory");

    WGPUInstanceDescriptor inst_desc = WGPU_INSTANCE_DESCRIPTOR_INIT;
    dev->instance = wgpuCreateInstance(&inst_desc);
    if (!dev->instance) die_wgpu("wgpuCreateInstance failed");

    WGPURequestAdapterOptions adapter_opts = WGPU_REQUEST_ADAPTER_OPTIONS_INIT;
    adapter_opts.powerPreference = WGPUPowerPreference_HighPerformance;
    AdapterResult ares = { NULL, false };
    WGPURequestAdapterCallbackInfo acb = WGPU_REQUEST_ADAPTER_CALLBACK_INFO_INIT;
    acb.mode = WGPUCallbackMode_AllowSpontaneous;
    acb.callback = on_adapter;
    acb.userdata1 = &ares;
    wgpuInstanceRequestAdapter(dev->instance, &adapter_opts, acb);
    while (!ares.done) {
        wgpuInstanceProcessEvents(dev->instance);
    }
    if (!ares.adapter) die_wgpu("no WebGPU adapter found");
    dev->adapter = ares.adapter;

    WGPUFeatureName features[3];
    size_t base_feature_count = 0;
    bool wanted_f16 = false;
    if (wgpuAdapterHasFeature(dev->adapter, WGPUFeatureName_ShaderF16)) {
        wanted_f16 = true;
        features[base_feature_count++] = WGPUFeatureName_ShaderF16;
    }
    if (wgpuAdapterHasFeature(dev->adapter, WGPUFeatureName_Subgroups)) {
        features[base_feature_count++] = WGPUFeatureName_Subgroups;
    }

    WGPUDevice device = NULL;
    if (wgpuAdapterHasFeature(dev->adapter, (WGPUFeatureName)WGPUNativeFeature_CooperativeMatrix)) {
        features[base_feature_count] = (WGPUFeatureName)WGPUNativeFeature_CooperativeMatrix;
        device = request_device_with_features(
            dev->instance, dev->adapter, features, base_feature_count + 1, true
        );
        if (device) {
            dev->has_f16 = wanted_f16;
            dev->has_coop_matrix = true;
        }
    }
    if (!device && base_feature_count > 0) {
        device = request_device_with_features(
            dev->instance, dev->adapter, features, base_feature_count, true
        );
        if (device) {
            dev->has_f16 = wanted_f16;
        }
    }
    if (!device) {
        device = request_device_with_features(dev->instance, dev->adapter, NULL, 0, false);
    }
    if (!device) die_wgpu("wgpuAdapterRequestDevice failed");
    dev->device = device;
    dev->queue = wgpuDeviceGetQueue(dev->device);
    if (!dev->queue) die_wgpu("wgpuDeviceGetQueue failed");

    WGPUShaderSourceWGSL wgsl = WGPU_SHADER_SOURCE_WGSL_INIT;
    wgsl.code.data = src_data;
    wgsl.code.length = src_len;
    WGPUShaderModuleDescriptor sm_desc = WGPU_SHADER_MODULE_DESCRIPTOR_INIT;
    sm_desc.nextInChain = &wgsl.chain;
    dev->shader = wgpuDeviceCreateShaderModule(dev->device, &sm_desc);
    if (!dev->shader) die_wgpu("failed to compile WGSL shader module");

    for (int i = 0; i < PIPELINE_COUNT; i++) {
        WGPUComputePipelineDescriptor pdesc = WGPU_COMPUTE_PIPELINE_DESCRIPTOR_INIT;
        pdesc.compute.module = dev->shader;
        pdesc.compute.entryPoint.data = PIPELINE_ENTRIES[i];
        pdesc.compute.entryPoint.length = WGPU_STRLEN;
        dev->pipelines[i] = wgpuDeviceCreateComputePipeline(dev->device, &pdesc);
        if (!dev->pipelines[i]) die_wgpu("failed to create compute pipeline");
    }

    return (VoluteHostRef){ .value = dev, .release = release_device };
}

bool volute_wgpu__device_same(void *a, void *b) {
    return a == b;
}

bool volute_wgpu__device_has_f16(void *dev_ptr) {
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
    return dev->has_f16;
}

bool volute_wgpu__device_has_coop_matrix(void *dev_ptr) {
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
    return dev->has_coop_matrix;
}

VoluteHostRef volute_wgpu__buffer_alloc(void *dev_ptr, uintptr_t count) {
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
    VoluteWgpuBuffer *buf = (VoluteWgpuBuffer *)calloc(1, sizeof(VoluteWgpuBuffer));
    if (!buf) die_wgpu("out of memory");
    buf->byte_size = checked_byte_size((size_t)count, sizeof(float));
    WGPUBufferDescriptor desc = WGPU_BUFFER_DESCRIPTOR_INIT;
    desc.size = buf->byte_size;
    desc.usage = WGPUBufferUsage_Storage | WGPUBufferUsage_CopySrc | WGPUBufferUsage_CopyDst;
    buf->buffer = wgpuDeviceCreateBuffer(dev->device, &desc);
    if (!buf->buffer) die_wgpu("failed to create storage buffer");
    wgpuDeviceAddRef(dev->device);
    buf->device = dev->device;
    return (VoluteHostRef){ .value = buf, .release = release_buffer };
}

VoluteHostRef volute_wgpu__buffer_upload(void *dev_ptr, const void *data_ptr, uintptr_t count) {
    VoluteHostRef ref = volute_wgpu__buffer_alloc(dev_ptr, count);
    if (count > 0) {
        VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
        VoluteWgpuBuffer *buf = (VoluteWgpuBuffer *)ref.value;
        uint64_t byte_size = checked_byte_size((size_t)count, sizeof(float));
        wgpuQueueWriteBuffer(dev->queue, buf->buffer, 0, data_ptr, (size_t)byte_size);
    }
    return ref;
}

void volute_wgpu__buffer_readback(void *dev_ptr, void *buf_ptr, void *dst_ptr, uintptr_t count) {
    if (count == 0) return;
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
    VoluteWgpuBuffer *src = (VoluteWgpuBuffer *)buf_ptr;
    uint64_t byte_size = checked_byte_size((size_t)count, sizeof(float));
    if (byte_size > src->byte_size) die_wgpu("readback exceeds buffer size");

    WGPUBufferDescriptor st_desc = WGPU_BUFFER_DESCRIPTOR_INIT;
    st_desc.size = byte_size;
    st_desc.usage = WGPUBufferUsage_CopyDst | WGPUBufferUsage_MapRead;
    WGPUBuffer staging = wgpuDeviceCreateBuffer(dev->device, &st_desc);
    if (!staging) die_wgpu("failed to create staging buffer");

    WGPUCommandEncoderDescriptor enc_desc = WGPU_COMMAND_ENCODER_DESCRIPTOR_INIT;
    WGPUCommandEncoder encoder = wgpuDeviceCreateCommandEncoder(dev->device, &enc_desc);
    if (!encoder) die_wgpu("failed to create readback command encoder");
    wgpuCommandEncoderCopyBufferToBuffer(encoder, src->buffer, 0, staging, 0, byte_size);
    WGPUCommandBufferDescriptor cmd_desc = WGPU_COMMAND_BUFFER_DESCRIPTOR_INIT;
    WGPUCommandBuffer cmd = wgpuCommandEncoderFinish(encoder, &cmd_desc);
    if (!cmd) die_wgpu("failed to finish readback command buffer");
    wgpuQueueSubmit(dev->queue, 1, &cmd);
    wgpuCommandBufferRelease(cmd);
    wgpuCommandEncoderRelease(encoder);

    MapResult mres = { WGPUMapAsyncStatus_Error, false };
    WGPUBufferMapCallbackInfo mcb = WGPU_BUFFER_MAP_CALLBACK_INFO_INIT;
    mcb.mode = WGPUCallbackMode_AllowSpontaneous;
    mcb.callback = on_buffer_map;
    mcb.userdata1 = &mres;
    wgpuBufferMapAsync(staging, WGPUMapMode_Read, 0, (size_t)byte_size, mcb);
    while (!mres.done) {
        wgpuDevicePoll(dev->device, WGPU_TRUE, NULL);
    }
    if (mres.status != WGPUMapAsyncStatus_Success) die_wgpu("buffer map failed");

    const void *mapped = wgpuBufferGetConstMappedRange(staging, 0, (size_t)byte_size);
    if (!mapped) die_wgpu("wgpuBufferGetConstMappedRange returned NULL");
    memcpy(dst_ptr, mapped, (size_t)byte_size);
    wgpuBufferUnmap(staging);
    wgpuBufferRelease(staging);
}

void volute_wgpu__dispatch_fill(void *dev_ptr, uint32_t count, float value, void *out_ptr) {
    if (count == 0) return;
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
    VoluteWgpuBuffer *out = (VoluteWgpuBuffer *)out_ptr;
    int32_t params[2];
    params[0] = (int32_t)count;
    memcpy(&params[1], &value, sizeof(float));

    uint32_t gx = 0;
    uint32_t gy = 0;
    split_1d_grid((count - 1u) / 64u + 1u, &gx, &gy);
    WGPUBindGroupEntry extra[1] = { buffer_entry(3, out->buffer) };
    submit_dispatch(dev, PIPELINE_FILL, params, 2, extra, 1, gx, gy, 1);
}

void volute_wgpu__dispatch2(void *dev_ptr,
                            uint32_t pipeline_id,
                            const void *params_ptr,
                            uintptr_t params_len,
                            void *in_a_ptr,
                            void *out_ptr,
                            uint32_t gx,
                            uint32_t gy,
                            uint32_t gz) {
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
    VoluteWgpuBuffer *in_a = (VoluteWgpuBuffer *)in_a_ptr;
    VoluteWgpuBuffer *out = (VoluteWgpuBuffer *)out_ptr;

    WGPUBindGroupEntry extra[2] = {
        buffer_entry(1, in_a->buffer),
        buffer_entry(3, out->buffer),
    };
    submit_dispatch(dev, pipeline_id, (const int32_t *)params_ptr, (size_t)params_len,
                    extra, 2, gx, gy, gz);
}

void volute_wgpu__dispatch_scalar(void *dev_ptr,
                                  const void *params_ptr,
                                  uintptr_t params_len,
                                  float scalar,
                                  void *in_a_ptr,
                                  void *out_ptr,
                                  uint32_t groups) {
    if (params_len != SCALAR_PARAMS_LEN) die_wgpu("invalid scalar params length");
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
    VoluteWgpuBuffer *in_a = (VoluteWgpuBuffer *)in_a_ptr;
    VoluteWgpuBuffer *out = (VoluteWgpuBuffer *)out_ptr;

    int32_t params[SCALAR_PARAMS_LEN];
    memcpy(params, (const int32_t *)params_ptr, sizeof(params));
    memcpy(&params[4], &scalar, sizeof(float));

    uint32_t gx = 0;
    uint32_t gy = 0;
    split_1d_grid(groups, &gx, &gy);
    WGPUBindGroupEntry extra[2] = {
        buffer_entry(1, in_a->buffer),
        buffer_entry(3, out->buffer),
    };
    submit_dispatch(dev, PIPELINE_BINARY_SCALAR, params, SCALAR_PARAMS_LEN, extra, 2, gx, gy, 1);
}

void volute_wgpu__dispatch3(void *dev_ptr,
                            uint32_t pipeline_id,
                            const void *params_ptr,
                            uintptr_t params_len,
                            void *in_a_ptr,
                            void *in_b_ptr,
                            void *out_ptr,
                            uint32_t gx,
                            uint32_t gy,
                            uint32_t gz) {
    VoluteWgpuDevice *dev = (VoluteWgpuDevice *)dev_ptr;
    VoluteWgpuBuffer *in_a = (VoluteWgpuBuffer *)in_a_ptr;
    VoluteWgpuBuffer *in_b = (VoluteWgpuBuffer *)in_b_ptr;
    VoluteWgpuBuffer *out = (VoluteWgpuBuffer *)out_ptr;

    WGPUBindGroupEntry extra[3] = {
        buffer_entry(1, in_a->buffer),
        buffer_entry(2, in_b->buffer),
        buffer_entry(3, out->buffer),
    };
    submit_dispatch(dev, pipeline_id, (const int32_t *)params_ptr, (size_t)params_len,
                    extra, 3, gx, gy, gz);
}
