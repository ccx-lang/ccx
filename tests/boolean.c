#include <stdbool.h>

static bool global_true = 128;
static _Bool global_false;

struct State {
    bool flags[2];
    unsigned char guard;
};

static bool truth(unsigned long v) { return v; }
static bool pointer_truth(const void *p) { return p; }

int main(void)
{
    struct State state = {{false, 256}, 42};
    _Bool b = 0x100000000UL;
    const void *pointer = &state;

    if (!b || !global_true || global_false || sizeof b != 1 || sizeof state != 3)
        return 1;
    b = (bool)0;
    if (b || state.flags[0] || state.flags[1] != true || state.guard != 42)
        return 2;
    if (!truth(0x100000000UL) || truth(0) || !pointer_truth(pointer) || pointer_truth(0))
        return 3;
    state.flags[0] = pointer;
    state.flags[1] += 3;
    return state.flags[0] && state.flags[1] && !(_Bool)(const void *)0 ? state.guard : 4;
}
