/* Integer constant expressions with casts, &&, || and ?: in every constant context. */
struct Pair {
    int key;
    char items[6];
};

enum Mode { MODE_SMALL = 1, MODE_WIDE = (int)sizeof(long) * 2, MODE_PICK = MODE_WIDE > 8 ? -1 : 3 };

enum Value {
    LOGIC_AND = 2 && 3,
    LOGIC_OR = 0 || 0,
    SKIP_AND = 0 && 1 / 0,
    SKIP_OR = 1 || 2147483647 + 1,
    SKIP_ARM = 1 ? 2 : 1 / 0,
    SKIP_SHIFT = 0 ? 1 << 40 : 5,
    NESTED = 1 ? 0 ? 1 : 2 : 3,
    TRUNC_UCHAR = (unsigned char)300,
    TRUNC_SCHAR = (signed char)200,
    TRUNC_SHORT = (short)70000,
    TRUNC_USHORT = (unsigned short)-1,
    BOOL_CAST = (_Bool)256,
    BOOL_WIDE = (_Bool)0x100000000L,
    INT_TRUNC = (int)4294967297L,
    INT_WRAP = (int)4294967295U,
    ENUM_CAST = (enum Mode)7 + 1,
    PROMOTED = -(unsigned char)1,
    CONST_CAST = (const unsigned short)65537,
    OFFSET = __builtin_offsetof(struct Pair, items[(int)sizeof(short) && 1 ? 2 : 1 / 0])
};

typedef unsigned char byte;

_Static_assert(sizeof(int) == 4 && sizeof(long) == 8, "LP64 data layout");
_Static_assert(!(1 && 0) && (0 || 7) == 1, "logical operators yield int 0 or 1");
_Static_assert((1 ? -1 : 0u) > 0, "?: converts its arms to unsigned int");
_Static_assert((0 ? 1L : 0xffffffffu) == 4294967295L, "?: zero-extends unsigned int to long");
_Static_assert((1 ? -1 : 0UL) == 18446744073709551615UL, "?: sign-extends int to unsigned long");
_Static_assert((long)(unsigned)-1 == 4294967295L, "nested casts");
_Static_assert((unsigned long)-1 == 18446744073709551615UL, "cast to unsigned long");
_Static_assert((byte)-1 + 1 == 256, "typedef casts promote to int");
_Static_assert((2 || 1 / 0) == 1 && (0 && 2147483647 * 2) == 0, "skipped operands");
_Static_assert(sizeof(char[(int)sizeof(long)]) == 8, "cast in a nested array bound");
_Static_assert(LOGIC_AND == 1 && LOGIC_OR == 0 && SKIP_AND == 0 && SKIP_OR == 1, "logical enumerators");
_Static_assert(SKIP_ARM == 2 && SKIP_SHIFT == 5 && NESTED == 2, "conditional enumerators");
_Static_assert(TRUNC_UCHAR == 44 && TRUNC_SCHAR == -56 && TRUNC_SHORT == 4464, "narrowing casts");
_Static_assert(TRUNC_USHORT == 65535 && BOOL_CAST == 1 && BOOL_WIDE == 1, "unsigned and _Bool casts");
_Static_assert(INT_TRUNC == 1 && INT_WRAP == -1 && ENUM_CAST == 8, "int and enum casts");
_Static_assert(PROMOTED == -1 && CONST_CAST == 1 && OFFSET == 6, "promotion, qualifiers and offsetof");
_Static_assert(MODE_WIDE == 16 && MODE_PICK == -1, "enumerators from casts");

int bound_cast[(int)sizeof(long)];
char bound_conditional[sizeof(int) == 4 ? 3 : 5];
char bound_logic[(sizeof(long) == 8 && sizeof(int) == 4) + 1];

int global_logic = 4 && 5;
long global_cast = (long)(unsigned)-1;
unsigned char global_uchar = (unsigned char)511;
_Bool global_bool = (_Bool)2;
short global_pick = 0 ? 1 / 0 : (short)-70000;
int global_table[] = {1 || 0, 0 && 1, 1 ? 7 : 8, (char)'z', (int)(1 ? 0u : -1) - 1};

static int table[8] = {0, 1, 2, 3, 4, 5, 6, 7};
static int *pointer_index = &table[1 ? 6 : 1 / 0];
static int *pointer_cast = table + (int)sizeof(short);
static int *pointer_scaled = table + 2 * 3 - 1;
static int *pointer_ordered = &table[4] - 1 + 2;

enum { PLAIN_CHAR = (char)200 };

static int classify(int value)
{
    switch (value) {
    case 0 || 0:
        return 10;
    case 1 ? 2 : 3:
        return 12;
    case (char)259:
        return 13;
    case (sizeof(int) == 4 && 1) ? 4 : 1 / 0:
        return 14;
    case (short)65541:
        return 15;
    case -1 ? -2 : 0:
        return 16;
    case (unsigned char)-7:
        return 17;
    }
    return 0;
}

static int cached(void)
{
    static long wide = (long)(1 ? -1 : 0u);
    static int local_logic = 0 || (int)sizeof(long) == 8;
    return wide == 4294967295L && local_logic == 1;
}

int main(void)
{
    char runtime_char = (char)200;
    if (sizeof bound_cast != 32 || sizeof bound_conditional != 3 || sizeof bound_logic != 2)
        return 1;
    if (global_logic != 1 || global_cast != 4294967295L || global_uchar != 255 || global_bool != 1)
        return 2;
    if (global_pick != -4464)
        return 3;
    if (global_table[0] != 1 || global_table[1] || global_table[2] != 7 || global_table[3] != 'z' ||
        global_table[4] != -1)
        return 4;
    if (*pointer_index != 6 || *pointer_cast != 2 || *pointer_scaled != 5 || *pointer_ordered != 5)
        return 5;
    if (PLAIN_CHAR != runtime_char)
        return 6;
    if (classify(0) != 10 || classify(2) != 12 || classify(3) != 13 || classify(4) != 14)
        return 7;
    if (classify(5) != 15 || classify(-2) != 16 || classify(249) != 17 || classify(1) != 0)
        return 8;
    if (!cached())
        return 9;
    return 42;
}
