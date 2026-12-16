/* The host of the programs that hand `f16` and `bf16` to C and take them back,
   as `_Float16` and `__bf16`, and that convert numbers only the host knows. */

#include <stdint.h>

/* `Sample = struct { level: f16, weight: bf16, mark: i8 };` */
typedef struct {
    _Float16 level;
    __bf16 weight;
    int8_t mark;
} Sample;

_Static_assert(sizeof(Sample) == 6, "a Sample is laid out as Volute lays it out");

_Float16 host_half(_Float16 x) { return x / (_Float16)2.0f; }

__bf16 host_twice(__bf16 x) { return (__bf16)((float)x * 2.0f); }

float host_widened(_Float16 h, __bf16 b) { return (float)h + (float)b; }

__bf16 host_mixed(int32_t count, _Float16 h, double d, __bf16 b) {
    return (__bf16)((float)count * (float)h + (float)d + (float)b);
}

/* Ten of them, so that some go on the stack. */
_Float16 host_sum_of_ten(_Float16 a, _Float16 b, _Float16 c, _Float16 d, _Float16 e,
                         _Float16 f, _Float16 g, _Float16 h, _Float16 i, _Float16 j) {
    return (_Float16)((float)a + (float)b + (float)c + (float)d + (float)e + (float)f +
                      (float)g + (float)h + (float)i + (float)j);
}

__bf16 host_last_of_ten(__bf16 a, __bf16 b, __bf16 c, __bf16 d, __bf16 e, __bf16 f,
                        __bf16 g, __bf16 h, __bf16 i, __bf16 j) {
    (void)a, (void)b, (void)c, (void)d, (void)e, (void)f, (void)g, (void)h, (void)i;
    return j;
}

void host_scaled(Sample *out, const Sample *sample) {
    out->level = (_Float16)((float)sample->level * 4.0f);
    out->weight = (__bf16)((float)sample->weight * 4.0f);
    out->mark = (int8_t)(sample->mark + 1);
}

/* Numbers that only the running program knows, so that neither Volute nor LLVM
   converts them while compiling. */

static const double f64s[] = {
    1 + 0x1p-8 + 0x1p-30,
    1 + 0x1p-11 + 0x1p-30,
    1 + 0x1p-8 + 0x1p-40,
    1 + 0x1p-11 + 0x1p-40,
    0x1p-25 + 0x1p-60,
    0x1p-134 + 0x1p-160,
    -0.0,
    65519.0,
    65520.0,
    __builtin_nan("0xFFFFFFFFFFFFF"),
    -__builtin_nan("0xFFFFFFFFFFFFF"),
};

static const float f32s[] = {
    1 + 0x1p-8f + 0x1p-23f,
    0x1p-25f + 0x1p-48f,
    0x1p-134f + 0x1p-149f,
    __builtin_nanf("0x3FFFFF"),
};

static const int64_t i64s[] = {
    (INT64_C(1) << 54) + (INT64_C(1) << 30) + 1,
    (1 << 24) + (1 << 16) + 1,
    2049,
    65520,
};

double host_f64(int32_t index) { return f64s[index]; }

float host_f32(int32_t index) { return f32s[index]; }

int64_t host_i64(int32_t index) { return i64s[index]; }
