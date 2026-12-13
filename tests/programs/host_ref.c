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
