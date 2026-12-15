/* The host of the program that hands enums to C and takes them back: each is
   the union of structs that volute_runtime.h says it is. */

#include <string.h>

#include "volute_runtime.h"

typedef VOLUTE_OPTION(int32_t) OptionI32;
typedef VOLUTE_OPTION(uint64_t) OptionU64;
typedef VOLUTE_OPTION(VoluteSpan) OptionText;
typedef VOLUTE_RESULT(int32_t, VoluteSpan) I32OrText;
typedef VOLUTE_RESULT(VoluteSpan, int32_t) SpanOrI32;
typedef VOLUTE_RESULT(void *, int32_t) HandleOrI32;
typedef VOLUTE_RESULT_OF_UNIT(int32_t) UnitOrI32;

/* `Shape = enum { Circle { radius: f32 }, Rect { width: f64, height: f64 }, Empty };` */
typedef union {
    uint32_t tag;
    struct {
        uint32_t tag;
        float radius;
    } circle;
    struct {
        uint32_t tag;
        double width;
        double height;
    } rect;
} Shape;

enum { SHAPE_CIRCLE, SHAPE_RECT, SHAPE_EMPTY };

/* `Reading = enum { Taken { at: u64, level: u8 } };`: one case, and so no tag. */
typedef struct {
    uint64_t at;
    uint8_t level;
} Reading;

_Static_assert(sizeof(OptionI32) == 8 && sizeof(OptionU64) == 16 && sizeof(OptionText) == 32,
               "an Option is its tag and then its value, as a struct has them");
_Static_assert(sizeof(I32OrText) == 32 && sizeof(HandleOrI32) == 16 && sizeof(UnitOrI32) == 8,
               "a Result is as long as its longer case");
_Static_assert(sizeof(Shape) == 24, "an enum is as long as its longest case");

/* A text that is never freed: its box is null. */
static VoluteSpan text(const char *chars) {
    VoluteSpan span = { (const uint8_t *)chars, strlen(chars), NULL };
    return span;
}

void abi_half(OptionI32 *out, uint32_t n) {
    out->tag = VOLUTE_NONE;
    if (n % 2 == 0) {
        out->some.tag = VOLUTE_SOME;
        out->some.value = (int32_t)n / 2;
    }
}

void abi_wide(OptionU64 *out, uint64_t n) {
    out->some.tag = VOLUTE_SOME;
    out->some.value = n << 40;
}

void abi_named(OptionText *out, uint32_t id) {
    out->tag = VOLUTE_NONE;
    if (id == 1) {
        out->some.tag = VOLUTE_SOME;
        out->some.value = text("one");
    }
}

void abi_divided(I32OrText *out, uint32_t a, uint32_t b) {
    if (b == 0) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = text("divided by zero");
    } else {
        out->ok.tag = VOLUTE_OK;
        out->ok.value = (int32_t)a / (int32_t)b;
    }
}

void abi_counted(SpanOrI32 *out, uint32_t count) {
    if (count > 4) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = (int32_t)count;
        return;
    }
    out->ok.tag = VOLUTE_OK;
    int32_t *numbers = volute_alloc_span(&out->ok.value, count, sizeof *numbers, "Span(i32)");
    for (uint32_t i = 0; i < count; ++i) numbers[i] = (int32_t)(i * i);
}

static int32_t slots[8];

static void no_release(void *slot) {
    (void)slot;
}

void abi_opened(HandleOrI32 *out, uint32_t id) {
    if (id >= 8) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = -1;
        return;
    }
    slots[id] = (int32_t)id * 11;
    out->ok.tag = VOLUTE_OK;
    out->ok.value = volute_host_ref(&slots[id], no_release);
}

uint32_t abi_read(void *slot) {
    return (uint32_t)*(int32_t *)slot;
}

void abi_checked(UnitOrI32 *out, uint32_t n) {
    out->tag = VOLUTE_OK;
    if (n > 9) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = (int32_t)n;
    }
}

double abi_area(const Shape *shape) {
    switch (shape->tag) {
    case SHAPE_CIRCLE: return 3.0 * shape->circle.radius * shape->circle.radius;
    case SHAPE_RECT: return shape->rect.width * shape->rect.height;
    default: return 0.0;
    }
}

void abi_grown(Shape *out, const Shape *shape) {
    *out = *shape;
    if (shape->tag == SHAPE_CIRCLE) {
        out->rect.tag = SHAPE_RECT;
        out->rect.width = shape->circle.radius;
        out->rect.height = 2.0;
    } else if (shape->tag == SHAPE_EMPTY) {
        out->circle.tag = SHAPE_CIRCLE;
        out->circle.radius = 1.0f;
    }
}

void abi_doubled(Reading *out, const Reading *reading) {
    out->at = reading->at * 2;
    out->level = (uint8_t)(reading->level * 2);
}

uint32_t abi_sum(const OptionI32 *maybe, const I32OrText *result) {
    int32_t sum = maybe->tag == VOLUTE_SOME ? maybe->some.value : 100;
    return (uint32_t)(sum + (result->tag == VOLUTE_OK ? result->ok.value : (int32_t)result->err.error.len));
}
