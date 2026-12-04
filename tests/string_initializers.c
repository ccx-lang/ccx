/* String initializers of character arrays: zero tails, exact fits and long runs. */
struct Record {
    int tag;
    char name[100];
    char code[4];
    signed char small[3];
    unsigned char raw[70];
};

/* Leaves nonzero bytes in the stack area that the next call reuses. */
static int dirty(void)
{
    char noise[12288];
    int i, sum = 0;
    for (i = 0; i < 12288; ++i)
        noise[i] = (char)(0x5a + i);
    for (i = 0; i < 12288; i += 97)
        sum += noise[i];
    return sum;
}

static int same(const char *bytes, const char *expected, int length, int size)
{
    int i;
    for (i = 0; i < size; ++i)
        if (bytes[i] != (i < length ? expected[i] : 0))
            return 0;
    return 1;
}

static int zero(const char *bytes, int size)
{
    return same(bytes, "", 0, size);
}

static int locals(void)
{
    char empty[4096] = "";
    char padded[8] = "abc";
    char exact[3] = "abc";
    char unsized[] = "hello";
    char braced[100] = {"braced"};
    char short_tail[70] = "0123456789";
    char long_text[200] =
        "The quick brown fox jumps over the lazy dog, "
        "then naps beside the riverbank until sunset.";
    char long_exact[69] =
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-+*/=!?";
    char long_unsized[] =
        "unsized arrays keep the terminating null byte of a long string literal";
    char mid_tail[74] =
        "the copy loop handles this string, and a short tail of zeros remains";
    signed char sbytes[5] = "\x80\xff";
    unsigned char ubytes[5] = "\x80\xff";
    const char fixed[128] = "const";
    volatile char flag[66] = "v";
    if (!zero(empty, 4096))
        return 10;
    if (!same(padded, "abc", 3, 8) || !same(exact, "abc", 3, 3))
        return 11;
    if (sizeof unsized != 6 || !same(unsized, "hello", 6, 6) || !same(braced, "braced", 6, 100))
        return 12;
    if (!same(short_tail, "0123456789", 10, 70))
        return 13;
    if (!same(long_text, "The quick brown fox jumps over the lazy dog, then naps beside the riverbank until sunset.",
              89, 200))
        return 14;
    if (!same(long_exact, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-+*/=!?", 69, 69))
        return 15;
    if (sizeof long_unsized != 71 ||
        !same(long_unsized, "unsized arrays keep the terminating null byte of a long string literal", 71, 71))
        return 16;
    if (!same(mid_tail, "the copy loop handles this string, and a short tail of zeros remains", 68, 74))
        return 17;
    if (sbytes[0] != -128 || sbytes[1] != -1 || sbytes[2] || sbytes[4])
        return 18;
    if (ubytes[0] != 128 || ubytes[1] != 255 || ubytes[2] || ubytes[4])
        return 19;
    if (!same(fixed, "const", 5, 128) || flag[0] != 'v' || flag[1] || flag[65])
        return 20;
    return 0;
}

static int aggregates(void)
{
    struct Record record = {
        7, "name", "abcd", "xy", "raw bytes reach the copy loop threshold when a null is counted."
    };
    char rows[3][80] = {"one", {"two"}};
    if (record.tag != 7 || !same(record.name, "name", 4, 100) || !same(record.code, "abcd", 4, 4))
        return 30;
    if (record.small[0] != 'x' || record.small[1] != 'y' || record.small[2])
        return 31;
    if (!same((const char *)record.raw,
              "raw bytes reach the copy loop threshold when a null is counted.", 63, 70))
        return 32;
    if (!same(rows[0], "one", 3, 80) || !same(rows[1], "two", 3, 80) || !zero(rows[2], 80))
        return 33;
    return 0;
}

/* Block-scope static arrays take the static initializer path and keep their value. */
static int statics(int pass)
{
    static char cleared[4096] = "";
    static char named[16] = "abc";
    static char exact[3] = "xyz";
    if (pass == 0) {
        if (!zero(cleared, 4096) || !same(named, "abc", 3, 16) || !same(exact, "xyz", 3, 3))
            return 40;
        cleared[4095] = 'e';
        named[3] = 'd';
        return 0;
    }
    return cleared[4095] == 'e' && same(named, "abcd", 4, 16) ? 0 : 41;
}

int main(void)
{
    int status;
    if (dirty() == 0)
        return 1;
    status = locals();
    if (status)
        return status;
    if (dirty() == 0)
        return 2;
    status = aggregates();
    if (status)
        return status;
    status = statics(0);
    if (status)
        return status;
    status = statics(1);
    return status ? status : 42;
}
