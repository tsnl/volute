#include <stdint.h>

// Each returns its value in a register whose upper bits are dirty.
uint32_t host_dirty_bool(void) { return 42u; }
uint32_t host_dirty_false_bool(void) { return 0x12340000u; }
uint32_t host_dirty_i8(void) { return 0x123400FFu; }
uint32_t host_dirty_u8(void) { return 0xABCD0005u; }
uint32_t host_dirty_i16(void) { return 0x1234FFFEu; }
uint32_t host_echo_i8(uint32_t x) { return (int32_t)x == -1 ? 10u : 0u; }
