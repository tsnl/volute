#include "volute_runtime.h"

#include <float.h>
#include <inttypes.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(CHAR_BIT == 8 && sizeof(float) == 4 && sizeof(double) == 8 &&
               FLT_RADIX == 2 && FLT_MANT_DIG == 24 && DBL_MANT_DIG == 53,
               "Volute requires 8-bit bytes and IEEE binary32 and binary64");
_Static_assert(sizeof(void *) == 8 && sizeof(size_t) == 8 &&
               sizeof(uintptr_t) == 8 && sizeof(VoluteHostRef) == 16 &&
               sizeof(VoluteSpan) == 24,
               "Volute requires 64-bit pointers and matching C/LLVM ABI layouts");
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error Volute data uses little-endian byte order
#endif

typedef struct VoluteBlock {
    struct VoluteBlock *prev;
    struct VoluteBlock *next;
    void *raw;
    void *data;
    size_t size;
    const char *type_name;
} VoluteBlock;

static VoluteBlock *volute_blocks = NULL;

void *volute_alloc(size_t size, size_t align, const char *type_name) {
    if (align != 0 && (align & (align - 1)) != 0) abort();
    size_t eff = align < _Alignof(VoluteBlock) ? _Alignof(VoluteBlock) : align;
    size_t header = sizeof(VoluteBlock) + (eff - 1);
    if (size > SIZE_MAX - header) abort();
    void *raw = malloc(header + size);
    if (!raw) abort();
    uintptr_t aligned = ((uintptr_t)raw + sizeof(VoluteBlock) + (eff - 1)) & ~(uintptr_t)(eff - 1);
    VoluteBlock *block = (VoluteBlock *)(aligned - sizeof(VoluteBlock));
    block->prev = NULL;
    block->next = volute_blocks;
    block->raw = raw;
    block->data = (void *)aligned;
    block->size = size;
    block->type_name = type_name ? type_name : "unknown";
    if (volute_blocks) volute_blocks->prev = block;
    volute_blocks = block;
    return (void *)aligned;
}

void volute_free(void *ptr) {
    if (!ptr) return;
    VoluteBlock *block = (VoluteBlock *)((uintptr_t)ptr - sizeof(VoluteBlock));
    if (block->prev) {
        block->prev->next = block->next;
    } else {
        volute_blocks = block->next;
    }
    if (block->next) block->next->prev = block->prev;
    free(block->raw);
}

void volute_release_host_ref(const VoluteHostRef *ref) {
    if (ref->release) ref->release(ref->value);
}

size_t volute_report_leaks(void) {
    size_t count = 0;
    for (VoluteBlock *b = volute_blocks; b; b = b->next) {
        fprintf(stderr, "leak: %zu bytes at %p (%s)\n", b->size, b->data, b->type_name);
        ++count;
    }
    return count;
}

void *volute_alloc_span(VoluteSpan *out, size_t count, size_t size, const char *type_name) {
    if (count == 0 || size == 0) {
        out->data = NULL;
        out->len = count;
        out->box = NULL;
        return NULL;
    }
    if (count > (SIZE_MAX - 16) / size) abort();
    uint8_t *base = volute_alloc(16 + count * size, 16, type_name);
    uint64_t *meta = (uint64_t *)base;
    meta[0] = (uint64_t)count;
    meta[1] = 1;
    uint8_t *box = base + 16;
    out->data = box;
    out->len = count;
    out->box = box;
    return box;
}

void *volute_host_ref(void *value, void (*release)(void *)) {
    uint64_t *count = volute_alloc(sizeof *count + sizeof(VoluteHostRef), sizeof *count, "host_ref");
    VoluteHostRef *ref = (VoluteHostRef *)(count + 1);
    *count = 1;
    ref->value = value;
    ref->release = release;
    return ref;
}

static void volute_write_text_span(VoluteSpan *out, const char *src, size_t len) {
    uint8_t *buf = volute_alloc_span(out, len, 1, "Span(u8)");
    if (buf) memcpy(buf, src, len);
}

uint32_t volute_text_eq(const VoluteSpan *a, const VoluteSpan *b) {
    if (a->len != b->len) return 0;
    if (a->len == 0) return 1;
    return memcmp(a->data, b->data, a->len) == 0 ? 1u : 0u;
}

void volute_text_join(VoluteSpan *out, const VoluteSpan *parts, size_t count) {
    size_t total = 0;
    for (size_t i = 0; i < count; ++i) {
        if (parts[i].len > SIZE_MAX - total) abort();
        total += parts[i].len;
    }
    uint8_t *buf = volute_alloc_span(out, total, 1, "Span(u8)");
    if (!buf) return;
    for (size_t i = 0; i < count; ++i) {
        if (parts[i].len) memcpy(buf, parts[i].data, parts[i].len);
        buf += parts[i].len;
    }
}

void volute_format_i64(VoluteSpan *out, int64_t value) {
    char buf[32];
    int n = snprintf(buf, sizeof buf, "%" PRId64, value);
    if (n < 0 || (size_t)n >= sizeof buf) abort();
    volute_write_text_span(out, buf, (size_t)n);
}

void volute_format_u64(VoluteSpan *out, uint64_t value) {
    char buf[32];
    int n = snprintf(buf, sizeof buf, "%" PRIu64, value);
    if (n < 0 || (size_t)n >= sizeof buf) abort();
    volute_write_text_span(out, buf, (size_t)n);
}

static void volute_format_float(VoluteSpan *out, double value, int precision) {
    if (isnan(value)) {
        volute_write_text_span(out, "NaN", 3);
        return;
    }
    if (isinf(value)) {
        if (value < 0) {
            volute_write_text_span(out, "-Infinity", 9);
        } else {
            volute_write_text_span(out, "Infinity", 8);
        }
        return;
    }
    if (value == 0.0) {
        volute_write_text_span(out, "0", 1);
        return;
    }
    char buf[64];
    int n = snprintf(buf, sizeof buf, "%.*g", precision, value);
    if (n < 0 || (size_t)n >= sizeof buf) abort();
    volute_write_text_span(out, buf, (size_t)n);
}

void volute_format_f32(VoluteSpan *out, float value) {
    volute_format_float(out, (double)value, 7);
}

void volute_format_f64(VoluteSpan *out, double value) {
    volute_format_float(out, value, 15);
}

void volute_runtime__print_utf8(const VoluteSpan *span) {
    if (!span->len) return;
    fwrite(span->data, 1, span->len, stdout);
    fflush(stdout);
}

/* All of standard input. */
void volute_runtime__read_input(VoluteSpan *out) {
    size_t capacity = 1 << 16;
    size_t length = 0;
    char *read = malloc(capacity);
    while (read) {
        length += fread(read + length, 1, capacity - length, stdin);
        if (length < capacity) break;
        capacity *= 2;
        read = realloc(read, capacity);
    }
    if (!read) abort();
    volute_write_text_span(out, read, length);
    free(read);
}

#ifndef VOLUTE_NO_MAIN
int main(void) {
    volute_run();
    return volute_report_leaks() == 0 ? 0 : 2;
}
#endif
