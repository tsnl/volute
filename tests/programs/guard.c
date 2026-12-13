#include "volute_runtime.h"

#include <stdint.h>
#include <stdio.h>

static void test_guard_release(void *value) {
    printf("drop(%d)\n", (int)(intptr_t)value);
    fflush(stdout);
}

VoluteHostRef test_guard(uint32_t id) {
    VoluteHostRef ref = { (void *)(intptr_t)id, test_guard_release };
    return ref;
}

uint32_t test_guard_id(void *value) {
    return (uint32_t)(intptr_t)value;
}
