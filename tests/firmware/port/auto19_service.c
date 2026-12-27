/* Test-only main extension. No driver, command, discovery or physical identity source.
 * The isolated model may supply five words once, before the first instruction
 * here. With the linked defaults the generated main reaches its original idle loop. */
#ifndef SIANT_TEST_AUTO19
#error "CPU-only test"
#endif
#include <stdint.h>

extern uint32_t hal_prepare(void);
extern _Noreturn void hal_service(void);
extern volatile uint32_t requested_node, bound_node;

/* Fixture slot first, then a complete synthetic slot-to-node roster. */
volatile uint32_t fixture_input[5] = {
    UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX
};

enum outcome {
    MISSING = 1, BAD_SLOT, BAD_ID, DUPLICATE, WRONG_SLOT, UNSET_ACCEPTED, BIND_FAILED, STARTING
};
volatile uint32_t fixture_outcome;

__attribute__((noinline, noclone))
void fixture_start(void)
{
    const uint32_t slot = fixture_input[0];
    if (slot == UINT32_MAX) {
        fixture_outcome = MISSING;
        return;
    }
    if (slot >= 4) {
        fixture_outcome = BAD_SLOT;
        return;
    }
    uint32_t seen = 0, mismatch = 0, selected = UINT32_MAX;
    for (uint32_t i = 0; i < 4; ++i) {
        const uint32_t id = fixture_input[i+1];
        if (id >= 4) {
            fixture_outcome = BAD_ID;
            return;
        }
        if (seen & (1u << id)) {
            fixture_outcome = DUPLICATE;
            return;
        }
        seen |= 1u << id;
        mismatch |= id ^ i;
        if (slot == i)
            selected = id;
    }
    if (mismatch || selected != slot) {
        fixture_outcome = WRONG_SLOT;
        return;
    }

    /* Same negative bind as the vector test. No model return injection. */
    if (requested_node != UINT32_MAX || bound_node != UINT32_MAX ||
        hal_prepare() != 1u || bound_node != UINT32_MAX) {
        fixture_outcome = UNSET_ACCEPTED;
        return;
    }
    requested_node = selected;
    if (hal_prepare() != 0 || bound_node != selected) {
        fixture_outcome = BIND_FAILED;
        return;
    }
    fixture_outcome = STARTING;
    hal_service();
}
