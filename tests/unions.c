#include <stddef.h>

union Word {
    unsigned number;
    unsigned char bytes[4];
};

union Pack {
    long words[3];
    union Word word;
};

static union Word persistent = {0x01020304};

_Static_assert(offsetof(union Pack, words) == 0, "first union member");
_Static_assert(offsetof(union Pack, word) == 0, "overlapping union member");
_Static_assert(sizeof(union Pack) == 24, "maximum union member size");
_Static_assert(_Alignof(union Pack) == 8, "maximum union member alignment");

static union Word make_word(unsigned value)
{
    union Word word = {value};
    return word;
}

static union Pack make_pack(long value)
{
    union Pack pack = {{7, value, 19}};
    return pack;
}

int main(void)
{
    union Word word = make_word(0x11223344);
    union Pack pack = make_pack(42);
    union Word saved = word;
    if (persistent.bytes[0] != 4 || saved.bytes[0] != 0x44 || saved.bytes[3] != 0x11)
        return 1;
    word.bytes[0] = 0xaa;
    if (word.number != 0x112233aa || saved.number != 0x11223344)
        return 2;
    return pack.words[1];
}
