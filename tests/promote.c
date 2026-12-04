/* Pass an extra command-line argument to exercise the longer benchmark run. */
unsigned loop_accumulate(unsigned n, unsigned seed)
{
    unsigned i = 0, value = seed;
    while (i < n) {
        value = value * 33U + i;
        value = value ^ (value >> 7);
        value = value + (value & 7U);
        ++i;
    }
    return value;
}

int choose_local(int flag)
{
    int value;
    if (flag)
        value = 23;
    else
        value = 19;
    return value;
}

static void bump(int *value)
{
    ++*value;
}

int escaped_local(int input)
{
    int value = input;
    bump(&value);
    return value;
}

int volatile_local(int input)
{
    volatile int value = input;
    return value;
}

static int swap_loop(int i)
{
    int left = 9, right = 33;
    while (i > 0) {
        int saved = left;
        left = right;
        right = saved;
        --i;
    }
    return left == 33 && right == 9;
}

int main(int argc, char **argv)
{
    unsigned size = argc == 1 ? 8U : 8000000U;
    unsigned expected = argc == 1 ? 2155526886U : 1344371264U;
    if (loop_accumulate(size, 19U) != expected)
        return 1;
    if (choose_local(1) + choose_local(0) != 42)
        return 2;
    if (escaped_local(41) != 42 || volatile_local(42) != 42)
        return 3;
    if (!swap_loop(3))
        return 4;
    return 42;
}
