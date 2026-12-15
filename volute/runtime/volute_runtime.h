#ifndef VOLUTE_RUNTIME_H
#define VOLUTE_RUNTIME_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum {
    VOLUTE_RC_HEADER_BYTES = 8,
    VOLUTE_SPAN_HEADER_BYTES = 16,
};

#ifndef VOLUTE_HOST_REF_DEFINED
#define VOLUTE_HOST_REF_DEFINED
typedef struct {
    void *value;
    void (*release)(void *);
} VoluteHostRef;
#endif

typedef struct {
    const uint8_t *data;
    size_t len;
    void *box;
} VoluteSpan;

/* Shared tracked aligned heap allocator (defined in volute_runtime.c). */
void *volute_alloc(size_t size, size_t align, const char *type_name);
void volute_free(void *ptr);
void volute_release_host_ref(const VoluteHostRef *ref);
size_t volute_report_leaks(void);

/* A span of `count` elements of `size` bytes each, aligned to 16 at most, for
   a host function to fill and return; the address of its first element, or
   NULL for an empty span. */
void *volute_alloc_span(VoluteSpan *out, size_t count, size_t size, const char *type_name);

/* A handle as Volute holds one, for a host function to put in a struct or a
   span that it returns: `release(value)` is called when its last holder dies. */
void *volute_host_ref(void *value, void (*release)(void *));

/* Core host I/O and text helpers (defined in volute_runtime.c). */
void volute_runtime__print_utf8(const VoluteSpan *span);
void volute_runtime__read_input(VoluteSpan *out);
bool volute_text_eq(const VoluteSpan *a, const VoluteSpan *b);
bool volute_text_lt(const VoluteSpan *a, const VoluteSpan *b);
void volute_text_join(VoluteSpan *out, const VoluteSpan *parts, size_t count);
void volute_format_i64(VoluteSpan *out, int64_t value);
void volute_format_u64(VoluteSpan *out, uint64_t value);
void volute_format_f32(VoluteSpan *out, float value);
void volute_format_f64(VoluteSpan *out, double value);

/* Generated entrypoints when a module exports `main`. */
void volute_run(void);

#endif
