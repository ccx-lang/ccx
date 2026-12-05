struct Word { int value; };
struct Triple { unsigned char a, b, c; };
struct Pair { long long a, b; };

extern int reference_data[3];
extern int unused_reference(void);
extern int reference_six(int, long long, signed char, unsigned short, int, int);
extern signed char reference_small(void);
extern struct Triple reference_triple(struct Triple, int);
extern struct Pair reference_pair(struct Pair, int, int, int, int);

static int *const second_reference = &reference_data[1];
static int (*indirect_six)(int, long long, signed char, unsigned short, int, int) = reference_six;
int ccx_uninitialized;
int ccx_initialized = 5;

int ccx_six(int a, long long b, signed char c, unsigned short d, int e, int f)
{
    return a + 2 * b + 3 * c + d + 5 * e + 7 * f;
}

struct Word ccx_word(struct Word first, int x, int y, int z, struct Word last)
{
    struct Word result = {first.value + x + y + z + last.value};
    return result;
}

struct Triple ccx_triple(struct Triple input, int step)
{
    input.a += step;
    return input;
}

struct Pair ccx_pair(struct Pair input, int a, int b, int c, int d)
{
    input.a += a + b;
    input.b += c + d;
    return input;
}

int ccx_calls_reference(void)
{
    volatile unsigned char pages[12000];
    struct Pair pair = {31, 41};
    struct Triple triple = {3, 4, 5};
    pages[0] = 12;
    pages[8192] = 23;
    struct Pair next = reference_pair(pair, 2, 3, 4, 5);
    struct Triple small = reference_triple(triple, 3);
    int sum = indirect_six(1, 3, -2, 9, 4, 5);
    if (next.a != 36 || next.b != 50 || pair.a != 31 || pair.b != 41 ||
        small.a != 6 || small.b != 4 || small.c != 5 || triple.a != 3 ||
        sum != 65 || reference_small() != -123)
        return 0;
    ccx_uninitialized = pages[0] + pages[8192] + *second_reference;
    return ccx_uninitialized;
}
