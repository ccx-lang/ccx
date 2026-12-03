int main(void)
{
    unsigned char byte = 0xff;
    unsigned words[2] = {1, 0};
    unsigned i = 0;
    unsigned long shift = 31;
    unsigned long wide = 1UL << 63;
    int signed_word = -128;
    long signed_long = -4294967296L;

    words[i++] <<= shift;
    if (i != 1 || words[1] != 0 || sizeof(1U << shift) != sizeof(unsigned))
        return 1;
    if ((words[0] >> shift) != 1 || (wide >> 63) != 1)
        return 2;
    signed_word >>= 2;
    if (signed_word != -32 || (signed_long >> 32) != -1)
        return 3;
    if (~byte != -256 || ~wide != 0x7fffffffffffffffUL)
        return 4;
    wide |= 3UL;
    wide ^= 2UL;
    wide &= 7UL;
    if (wide != 1)
        return 5;
    if ((1 | 2 ^ 3 & 4 == 4) != 3 || (1 << 2 + 1) != 8 || (7 ^ 3) != 4)
        return 6;
    signed_word *= 2;
    signed_word /= 4;
    signed_word %= 3;
    if (signed_word != -1)
        return 7;
    return 42;
}
