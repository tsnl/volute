#include "volute_runtime.h"

int main(void) {
    volute_run();
    return volute_report_leaks() == 0 ? 0 : 2;
}
