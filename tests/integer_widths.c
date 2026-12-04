#include <stdint.h>

static short signed initial = -32768;
static int unsigned short top = 65535;
static long long signed big = -5LL;

struct Widths {
    int16_t delta;
    uint16_t mask;
    int value;
};

static short signed narrow(int n) { return n; }

int main(void)
{
    struct Widths w = {-3, 65535, 40};
    unsigned long long bits = 0xffffffffffffffffULL;
    if (sizeof(short) != 2 || sizeof(long long) != 8 || sizeof w != 8)
        return 1;
    if (initial != -32768 || top != 65535 || narrow(65535) != -1 || (short)65536)
        return 2;
    if (big + 1U != -4LL || !((-2LL + 1UL) > 0) || (bits >> 63) != 1)
        return 3;
    if (~w.mask != -65536 || w.delta + w.mask != 65532)
        return 4;
    w.delta += 5;
    return w.value + w.delta;
}
