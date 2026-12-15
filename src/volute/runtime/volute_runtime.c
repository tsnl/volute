#include "volute_runtime.h"

#include <errno.h>
#include <float.h>
#include <inttypes.h>
#include <limits.h>
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#include <locale.h>
#include <windows.h>
#include <shellapi.h>
#else
#include <langinfo.h>
#include <pthread.h>
#endif

_Static_assert(CHAR_BIT == 8 && sizeof(float) == 4 && sizeof(double) == 8 &&
               FLT_RADIX == 2 && FLT_MANT_DIG == 24 && DBL_MANT_DIG == 53,
               "Volute requires 8-bit bytes and IEEE binary32 and binary64");
_Static_assert(sizeof(void *) == 8 && sizeof(size_t) == 8 &&
               sizeof(uintptr_t) == 8 && sizeof(VoluteHostRef) == 16 &&
               sizeof(VoluteSpan) == 24 &&
               sizeof(_Atomic int64_t) == VOLUTE_RC_HEADER_BYTES &&
               sizeof(uint64_t) * 2 == VOLUTE_SPAN_HEADER_BYTES,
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
#if defined(_WIN32)
static SRWLOCK volute_blocks_lock = SRWLOCK_INIT;
static void volute_blocks_acquire(void) { AcquireSRWLockExclusive(&volute_blocks_lock); }
static void volute_blocks_release(void) { ReleaseSRWLockExclusive(&volute_blocks_lock); }
#else
static pthread_mutex_t volute_blocks_lock = PTHREAD_MUTEX_INITIALIZER;
static void volute_blocks_acquire(void) { pthread_mutex_lock(&volute_blocks_lock); }
static void volute_blocks_release(void) { pthread_mutex_unlock(&volute_blocks_lock); }
#endif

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
    block->raw = raw;
    block->data = (void *)aligned;
    block->size = size;
    block->type_name = type_name ? type_name : "unknown";
    volute_blocks_acquire();
    block->next = volute_blocks;
    if (volute_blocks) volute_blocks->prev = block;
    volute_blocks = block;
    volute_blocks_release();
    return (void *)aligned;
}

void volute_free(void *ptr) {
    if (!ptr) return;
    VoluteBlock *block = (VoluteBlock *)((uintptr_t)ptr - sizeof(VoluteBlock));
    void *raw = block->raw;
    volute_blocks_acquire();
    if (block->prev) {
        block->prev->next = block->next;
    } else {
        volute_blocks = block->next;
    }
    if (block->next) block->next->prev = block->prev;
    volute_blocks_release();
    free(raw);
}

void volute_release_host_ref(const VoluteHostRef *ref) {
    if (ref->release) ref->release(ref->value);
}

size_t volute_report_leaks(void) {
    size_t count = 0;
    volute_blocks_acquire();
    for (VoluteBlock *b = volute_blocks; b; b = b->next) {
        fprintf(stderr, "leak: %zu bytes at %p (%s)\n", b->size, b->data, b->type_name);
        ++count;
    }
    volute_blocks_release();
    return count;
}

void *volute_alloc_span(VoluteSpan *out, size_t count, size_t size, const char *type_name) {
    if (count == 0 || size == 0) {
        out->data = NULL;
        out->len = count;
        out->box = NULL;
        return NULL;
    }
    if (count > (SIZE_MAX - VOLUTE_SPAN_HEADER_BYTES) / size) abort();
    uint8_t *base = volute_alloc(
        VOLUTE_SPAN_HEADER_BYTES + count * size, VOLUTE_SPAN_HEADER_BYTES, type_name
    );
    uint64_t *len_slot = (uint64_t *)base;
    *len_slot = (uint64_t)count;
    _Atomic int64_t *rc_slot = (_Atomic int64_t *)(base + VOLUTE_RC_HEADER_BYTES);
    atomic_init(rc_slot, 1);
    uint8_t *box = base + VOLUTE_SPAN_HEADER_BYTES;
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

bool volute_text_eq(const VoluteSpan *a, const VoluteSpan *b) {
    if (a->len != b->len) return false;
    if (a->len == 0) return true;
    return memcmp(a->data, b->data, a->len) == 0;
}

bool volute_text_lt(const VoluteSpan *a, const VoluteSpan *b) {
    size_t n = a->len < b->len ? a->len : b->len;
    if (n > 0) {
        int cmp = memcmp(a->data, b->data, n);
        if (cmp != 0) return cmp < 0;
    }
    return a->len < b->len;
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

/* The point that snprintf writes and strtod reads, where a number in Volute's
   text has a `.`: the locale's, which a C host may have set. But on Windows,
   `localeconv` is not safe on two threads at once. */
static const char *volute_locale_point(void) {
#if defined(_WIN32)
    return localeconv()->decimal_point;
#else
    return nl_langinfo(RADIXCHAR);
#endif
}

static size_t volute_locale_point_as_dot(char *buf, size_t len) {
    const char *point = volute_locale_point();
    char *at = strstr(buf, point);
    if (!at) return len;
    size_t point_len = strlen(point);
    *at = '.';
    memmove(at + 1, at + point_len, strlen(at + point_len) + 1);
    return len - point_len + 1;
}

static char *volute_dot_as_locale_point(const VoluteSpan *decimal) {
    const char *point = volute_locale_point();
    size_t point_len = strlen(point);
    char *written = calloc(decimal->len + point_len + 1, 1);
    if (!written) abort();
    char *at = written;
    for (size_t i = 0; i < decimal->len; ++i) {
        if (decimal->data[i] == '.') {
            memcpy(at, point, point_len);
            at += point_len;
        } else {
            *at++ = (char)decimal->data[i];
        }
    }
    return written;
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
    volute_write_text_span(out, buf, volute_locale_point_as_dot(buf, (size_t)n));
}

void volute_format_f32(VoluteSpan *out, float value) {
    volute_format_float(out, (double)value, 7);
}

void volute_format_f64(VoluteSpan *out, double value) {
    volute_format_float(out, value, 15);
}

/* On Windows, gdtoa's strtod, which MinGW links into the program, so that no
   version of the system's C library rounds otherwise. */
double volute_parse_f64(const VoluteSpan *decimal) {
    char *localized = volute_dot_as_locale_point(decimal);
#if defined(_WIN32)
    double value = __mingw_strtod(localized, NULL);
#else
    double value = strtod(localized, NULL);
#endif
    free(localized);
    return value;
}

uint32_t volute_f32_bits(float value) {
    uint32_t bits;
    memcpy(&bits, &value, sizeof bits);
    return bits;
}

float volute_f32_of_bits(uint32_t bits) {
    float value;
    memcpy(&value, &bits, sizeof value);
    return value;
}

void volute_runtime__print_utf8(const VoluteSpan *span) {
    if (!span->len) return;
    fwrite(span->data, 1, span->len, stdout);
    fflush(stdout);
}

/* What is left of `file`, for `free` to release. */
static char *volute_read_rest(FILE *file, size_t *length) {
    size_t capacity = 1 << 16;
    char *read = malloc(capacity);
    *length = 0;
    while (read) {
        *length += fread(read + *length, 1, capacity - *length, file);
        if (*length < capacity) break;
        capacity *= 2;
        read = realloc(read, capacity);
    }
    if (!read) abort();
    return read;
}

/* All of standard input. */
void volute_runtime__read_input(VoluteSpan *out) {
    size_t length;
    char *read = volute_read_rest(stdin, &length);
    volute_write_text_span(out, read, length);
    free(read);
}

/*
 * Files
 */

/* The file that `path` names in UTF-8, or NULL with `errno` saying why not. */
static FILE *volute_open(const VoluteSpan *path, bool is_written) {
    if (path->len && memchr(path->data, 0, path->len)) {
        errno = EINVAL;
        return NULL;
    }
#if defined(_WIN32)
    int length = (int)path->len;
    int count = MultiByteToWideChar(CP_UTF8, 0, (const char *)path->data, length, NULL, 0);
    wchar_t *name = calloc((size_t)count + 1, sizeof *name);
    if (!name) abort();
    MultiByteToWideChar(CP_UTF8, 0, (const char *)path->data, length, name, count);
    FILE *file = _wfopen(name, is_written ? L"wb" : L"rb");
#else
    char *name = calloc(path->len + 1, 1);
    if (!name) abort();
    if (path->len) memcpy(name, path->data, path->len);
    FILE *file = fopen(name, is_written ? "wb" : "rb");
#endif
    int why = errno;
    free(name);
    errno = why;
    return file;
}

static void volute_write_errno(VoluteSpan *out) {
    const char *why = strerror(errno);
    volute_write_text_span(out, why, strlen(why));
}

void volute_runtime__read_file(VoluteBytesOrText *out, const VoluteSpan *path) {
    FILE *file = volute_open(path, false);
    size_t length = 0;
    char *read = file ? volute_read_rest(file, &length) : NULL;
    if (file && !ferror(file)) {
        out->ok.tag = VOLUTE_OK;
        volute_write_text_span(&out->ok.value, read, length);
    } else {
        out->err.tag = VOLUTE_ERR;
        volute_write_errno(&out->err.error);
    }
    free(read);
    if (file) fclose(file);
}

void volute_runtime__write_file(VoluteUnitOrText *out, const VoluteSpan *path, const VoluteSpan *bytes) {
    FILE *file = volute_open(path, true);
    bool is_written = file && fwrite(bytes->data, 1, bytes->len, file) == bytes->len;
    /* A disk that is full may say so only when the file is closed. */
    if (file && fclose(file) != 0) is_written = false;
    out->tag = VOLUTE_OK;
    if (is_written) return;
    out->err.tag = VOLUTE_ERR;
    volute_write_errno(&out->err.error);
}

/*
 * The command line
 */

static int volute_argument_count;

size_t volute_runtime__argument_count(void) {
    return (size_t)volute_argument_count;
}

#if defined(_WIN32)
static wchar_t **volute_arguments;

/* What `main` is handed is in the ANSI code page, which may not have every
   character of an argument. */
void volute_set_arguments(int argc, char **argv) {
    (void)argc;
    (void)argv;
    volute_arguments = CommandLineToArgvW(GetCommandLineW(), &volute_argument_count);
    if (!volute_arguments) abort();
}

void volute_runtime__argument(VoluteSpan *out, size_t index) {
    const wchar_t *argument = volute_arguments[index];
    int units = (int)wcslen(argument);
    int length = WideCharToMultiByte(CP_UTF8, 0, argument, units, NULL, 0, NULL, NULL);
    char *bytes = volute_alloc_span(out, (size_t)length, 1, "Span(u8)");
    if (bytes) WideCharToMultiByte(CP_UTF8, 0, argument, units, bytes, length, NULL, NULL);
}
#else
static char **volute_arguments;

void volute_set_arguments(int argc, char **argv) {
    volute_argument_count = argc;
    volute_arguments = argv;
}

void volute_runtime__argument(VoluteSpan *out, size_t index) {
    const char *argument = volute_arguments[index];
    volute_write_text_span(out, argument, strlen(argument));
}
#endif
