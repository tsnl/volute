#include "tests/abi/answer_volute.h"
#include "volute_runtime.h"

#include <stdlib.h>
#include <string.h>

typedef VOLUTE_RESULT(VoluteSpan, int32_t) Answer;
typedef VOLUTE_RESULT(VoluteHostRef *, int32_t) HandleResult;
typedef VOLUTE_RESULT(uint64_t, int32_t) Number;
typedef VOLUTE_OPTION(uint64_t) Maybe;

_Static_assert(sizeof(Answer) == sizeof(volute_main_result), "result size");
_Static_assert(_Alignof(Answer) == _Alignof(volute_main_result), "result alignment");
_Static_assert(offsetof(Number, ok.value) == 8 && offsetof(Number, err.error) == 4, "case alignment");

static int released;

static void release(void *pointer) {
    ++*(int *)pointer;
}

typedef struct {
    uint32_t code;
    const VoluteHostRef *handle;
} Wrapped;

typedef VOLUTE_RESULT_UNIT(int32_t) UnitResult;

void inspect(UnitResult *out, const Wrapped *input) {
    if (input->code != 42 || input->handle->value != &released) abort();
    *out = (UnitResult){ VOLUTE_ERR, -7 };
}

void read_handle(HandleResult *out) {
    if (released) {
        out->err.tag = VOLUTE_ERR;
        out->err.error = -1;
    } else {
        out->ok.tag = VOLUTE_OK;
        out->ok.value = volute_alloc_host_ref(&released, release);
    }
}

void echo(Number *out, const Number *input) {
    if (input->tag == VOLUTE_OK && input->ok.value == 4294967297) *out = *input;
    else if (input->tag == VOLUTE_ERR && input->err.error == -42) *out = *input;
    else abort();
}

void lookup(Maybe *out, const Maybe *key) {
    if (key->tag == VOLUTE_NONE) *out = (Maybe){ VOLUTE_SOME, 42 };
    else if (key->tag == VOLUTE_SOME && key->value == 7) *out = (Maybe){ VOLUTE_NONE };
    else abort();
}

int main(void) {
    volute_main_result storage;
    Answer answer;
    volute_main(&storage);
    memcpy(&answer, storage.bytes, sizeof answer);
    if (answer.tag != VOLUTE_OK || answer.ok.value.len != 3 ||
        memcmp(answer.ok.value.data, "ok!", 3) || released != 1) return 1;
    volute_main_result_drop(&storage);
    volute_main(&storage);
    memcpy(&answer, storage.bytes, sizeof answer);
    if (answer.tag != VOLUTE_ERR || answer.err.error != -1 || released != 1) return 1;
    volute_main_result_drop(&storage);
    return volute_report_leaks() != 0;
}
