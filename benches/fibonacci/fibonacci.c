#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>

#if BENCH_MODE == 1
static uint64_t fib_iter(uint64_t n) {
    uint64_t a = 0, b = 1;
    for (uint64_t i = 0; i < n; i++) {
        uint64_t next = a + b;
        a = b;
        b = next;
    }
    return a;
}
#elif BENCH_MODE == 2
typedef struct {
    uint64_t a;
    uint64_t b;
} Pair;

static Pair fib_fast_pair(uint64_t k) {
    if (k == 0) {
        return (Pair){0, 1};
    }
    Pair p = fib_fast_pair(k >> 1);
    uint64_t c = p.a * ((p.b << 1) - p.a);
    uint64_t d = p.a * p.a + p.b * p.b;
    if ((k & 1) == 0) {
        return (Pair){c, d};
    }
    return (Pair){d, c + d};
}

static uint64_t fib_fast(uint64_t n) {
    return fib_fast_pair(n).a;
}
#elif BENCH_MODE == 3
static uint64_t fib_fast_iter(uint64_t n) {
    uint64_t a = 0, b = 1;
    for (uint64_t bit = 1ULL << 63; bit != 0; bit >>= 1) {
        uint64_t c = a * ((b << 1) - a);
        uint64_t d = a * a + b * b;
        if ((n & bit) == 0) {
            a = c;
            b = d;
        } else {
            a = d;
            b = c + d;
        }
    }
    return a;
}
#elif BENCH_MODE == 4
static int32_t fib_naive(int32_t n) {
    if (n <= 1) {
        return n;
    }
    return fib_naive(n - 1) + fib_naive(n - 2);
}
#endif

int main(void) {
#if BENCH_MODE == 1
    uint64_t acc = 0;
    for (uint64_t i = 20000000; i > 0; i--) {
        acc = acc * 31 + fib_iter(60 + (i & 63));
    }
    printf("%" PRIu64 "\n", acc);
#elif BENCH_MODE == 2
    uint64_t acc = 0;
    for (uint64_t i = 10000000; i > 0; i--) {
        acc ^= fib_fast(1000000000ULL + i);
    }
    printf("%" PRIu64 "\n", acc);
#elif BENCH_MODE == 3
    uint64_t acc = 0;
    for (uint64_t i = 10000000; i > 0; i--) {
        acc ^= fib_fast_iter(1000000000ULL + i);
    }
    printf("%" PRIu64 "\n", acc);
#elif BENCH_MODE == 4
    printf("%" PRId32 "\n", fib_naive(42));
#endif
    return 0;
}
