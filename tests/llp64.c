struct Values {
    long cells[16];
    long long wide;
};

_Static_assert(sizeof(long) == 4 && _Alignof(long) == 4, "long layout");
_Static_assert(sizeof(long long) == 8 && _Alignof(long long) == 8, "long long layout");
_Static_assert(sizeof(void *) == 8 && sizeof(sizeof(long)) == 8, "pointer and size layout");
_Static_assert(sizeof(0xffffffffL) == 4 && sizeof(2147483648L) == 8, "long literal selection");
_Static_assert(sizeof(0x100000000) == 8 && sizeof(4294967296UL) == 8, "wide literal selection");
_Static_assert((long long)4294967295UL == 4294967295LL, "unsigned long constant extension");
_Static_assert((long)0x100000002ULL == 2L, "long constant truncation");
_Static_assert(sizeof((long)1 + (unsigned int)2) == 4, "long arithmetic width");
_Static_assert((long long)-2 < 1UL, "signed long long can represent unsigned long");

static unsigned long increment(unsigned long value)
{
    return value + 1UL;
}

static int mixed_less(long left, unsigned int right)
{
    return left < right;
}

int main(void)
{
    struct Values input = {{41, -7, 19}, 4294967296LL};
    struct Values copy = input;
    long *current = &copy.cells[2];
    unsigned long long address = (unsigned long long)current;

    if ((long *)address != current || current - copy.cells != 2 || current[-1] != -7)
        return 1;
    if (copy.wide != 4294967296LL || mixed_less(-1L, 1U))
        return 2;
    if (increment(4294967295UL) != 0 || (long long)(unsigned long)(-1L) != 4294967295LL)
        return 3;
    return current[-2] + 1;
}
