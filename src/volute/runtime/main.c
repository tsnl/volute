/* What a Volute executable starts at. A C program that calls a Volute library
   has a `main` of its own. */

#include "volute_runtime.h"

int main(int argc, char **argv) {
    volute_set_arguments(argc, argv);
    volute_run();
    return volute_report_leaks() == 0 ? 0 : 2;
}
