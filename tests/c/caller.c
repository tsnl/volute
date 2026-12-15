/* A C program that calls a Volute library: it reads the `Result` the entry
   gives as volute_runtime.h lays one out, and lets go of it. */

#include <string.h>

#include "tests/c/quotient_volute.h"
#include "volute_runtime.h"

typedef VOLUTE_RESULT(VoluteSpan, int32_t) Quotient;

/* The entry writes into storage of the size and alignment its result has. */
typedef union {
    volute_main_result storage;
    Quotient value;
} Given;

_Static_assert(sizeof(Quotient) == sizeof(volute_main_result), "the entry gives a Result(Text, i32)");

static int32_t divisor;

int32_t caller_divisor(void) {
    return divisor;
}

static Given quotient_by(int32_t by) {
    Given given;
    divisor = by;
    volute_main(&given.storage);
    return given;
}

static int is_text(const VoluteSpan *span, const char *text) {
    return span->len == strlen(text) && memcmp(span->data, text, span->len) == 0;
}

int main(void) {
    Given whole = quotient_by(2);
    if (whole.value.tag != VOLUTE_OK || !is_text(&whole.value.ok.value, "84 by 2 is 42")) return 1;
    volute_main_result_drop(&whole.storage);

    Given none = quotient_by(0);
    if (none.value.tag != VOLUTE_ERR || none.value.err.error != 84) return 2;
    volute_main_result_drop(&none.storage);

    return volute_report_leaks() == 0 ? 0 : 3;
}
