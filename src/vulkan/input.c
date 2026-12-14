#include "volute_runtime.h"

#include <stdio.h>
#include <stdlib.h>

/* The registry is a file redirected to stdin by the build. */
void read_registry(VoluteSpan *out) {
    if (fseek(stdin, 0, SEEK_END)) abort();
    long size = ftell(stdin);
    if (size < 0 || fseek(stdin, 0, SEEK_SET)) abort();
    void *bytes = volute_alloc_span(out, (size_t)size, 1, "Text");
    if (fread(bytes, 1, (size_t)size, stdin) != (size_t)size) abort();
}
