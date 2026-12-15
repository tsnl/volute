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

/*
 * Enums
 *
 * An enum is laid out as C lays out a union of structs, one for each case in
 * the order written. Each begins with a uint32_t that says which case it is,
 * 0 for the first, and goes on with the case's fields as a struct has them.
 * A field of no size takes no room. An enum of one case has no such number:
 * it is that case's fields, as a struct of them is.
 *
 * One kind of enum is not laid out so: of two cases, one with no field and
 * one whose only field is an `Arc(T)`, a handle or a `Cont(T)`. It is that
 * pointer, and null for the case with no field.
 *
 * `Option(T)` and `Result(T, E)` are enums. Name one to use it, since C takes
 * two unions written alike for two types:
 *
 *     typedef VOLUTE_RESULT(VoluteSpan, int32_t) NamesOrError;
 */
#define VOLUTE_OPTION(T)                                                       \
    union {                                                                    \
        uint32_t tag;                                                          \
        struct {                                                               \
            uint32_t tag;                                                      \
            T value;                                                           \
        } some;                                                                \
    }

#define VOLUTE_RESULT(T, E)                                                    \
    union {                                                                    \
        uint32_t tag;                                                          \
        struct {                                                               \
            uint32_t tag;                                                      \
            T value;                                                           \
        } ok;                                                                  \
        struct {                                                               \
            uint32_t tag;                                                      \
            E error;                                                           \
        } err;                                                                 \
    }

/* `Result(unit, E)`: the `Ok` of it has no field. */
#define VOLUTE_RESULT_OF_UNIT(E)                                               \
    union {                                                                    \
        uint32_t tag;                                                          \
        struct {                                                               \
            uint32_t tag;                                                      \
            E error;                                                           \
        } err;                                                                 \
    }

enum { VOLUTE_NONE, VOLUTE_SOME };
enum { VOLUTE_OK, VOLUTE_ERR };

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

/* The f64 nearest the number that `decimal` writes, rounded correctly, behind
   `std.text.parse_f64`, which has checked that it writes one. */
double volute_parse_f64(const VoluteSpan *decimal);

/* The bits of an `f32`, and the `f32` of bits, behind `std.math`. */
uint32_t volute_f32_bits(float value);
float volute_f32_of_bits(uint32_t bits);

/* Files, behind `std.fs`: the bytes of the whole of one, a `Result(Span(u8),
   Text)`, and one made the whole of `bytes`, a `Result(unit, Text)`. A text
   says why the host refused. */
typedef VOLUTE_RESULT(VoluteSpan, VoluteSpan) VoluteBytesOrText;
typedef VOLUTE_RESULT_OF_UNIT(VoluteSpan) VoluteUnitOrText;

void volute_runtime__read_file(VoluteBytesOrText *out, const VoluteSpan *path);
void volute_runtime__write_file(VoluteUnitOrText *out, const VoluteSpan *path, const VoluteSpan *bytes);

/* The command line, behind `std.process`, which `main` hands the runtime
   before it runs the program: how many arguments there are, the program's own
   name the first, and each one as UTF-8. On Windows the runtime reads the
   UTF-16 command line instead of what `main` hands it. */
void volute_set_arguments(int argc, char **argv);
size_t volute_runtime__argument_count(void);
void volute_runtime__argument(VoluteSpan *out, size_t index);

/* Generated entrypoints when a module exports `main`. */
void volute_run(void);

#endif
