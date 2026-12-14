#include <stdint.h>

#include "volute_runtime.h"

static int32_t slots[32];

static void noop_release(void *p) { (void)p; }

VoluteHostRef host_open(uint32_t id) {
    slots[id] = (int32_t)id;
    VoluteHostRef r = { &slots[id], noop_release };
    return r;
}

VoluteHostRef host_maybe_open(uint32_t id) {
    if (id == 0) {
        VoluteHostRef r = { NULL, NULL };
        return r;
    }
    return host_open(id);
}

uint32_t host_read(void *p) { return (uint32_t)(*(int32_t *)p); }

uint32_t host_probe(void *p) { return p ? (uint32_t)(*(int32_t *)p) : 5u; }

/* A handle in what a host gives is one that `volute_host_ref` made. */
typedef struct {
    int32_t code;
    void *handle;
} HostFound;

void host_find(HostFound *out, uint32_t id) {
    out->code = (int32_t)id * 2;
    out->handle = id ? volute_host_ref(host_open(id).value, noop_release) : NULL;
}

void host_open_all(VoluteSpan *out, uint32_t count) {
    void **handles = volute_alloc_span(out, count, sizeof *handles, "Span(Handle)");
    for (uint32_t i = 0; i < count; ++i) handles[i] = volute_host_ref(host_open(i + 1).value, noop_release);
}

/* A handle in what a host takes is the address of its VoluteHostRef. */
typedef struct {
    const VoluteHostRef *handle;
    int32_t bonus;
} HostTagged;

uint32_t host_read_tagged(const HostTagged *tagged) {
    return (uint32_t)(*(int32_t *)tagged->handle->value + tagged->bonus);
}
