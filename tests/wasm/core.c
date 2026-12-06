static long step(long total, long value)
{
    return total + value;
}

long sum(long count)
{
    long total = 0;
    if (count < 0)
        return -1;
    while (count) {
        total = step(total, count);
        --count;
    }
    return total;
}

long long wide(long long value)
{
    return (value >> 3) ^ (-9223372036854775807LL - 1LL);
}

unsigned long truncate_pointer(unsigned long long bits)
{
    void *value = (void *)bits;
    return (unsigned long)value;
}

unsigned long long widen_pointer(void *value)
{
    return (unsigned long long)value;
}

int offsets(void *value)
{
    return (char *)value - ((char *)value + 7);
}
