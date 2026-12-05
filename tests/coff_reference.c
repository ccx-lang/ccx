#ifdef _WIN32
#define ABI
#define ENTRY entry
#else
#define ABI __attribute__((ms_abi))
#define ENTRY main
#endif

struct Word { int value; };
struct Triple { unsigned char a, b, c; };
struct Pair { long long a, b; };

int reference_data[3] = {1, 7, 12};
extern int ccx_uninitialized, ccx_initialized;
extern ABI int ccx_six(int, long long, signed char, unsigned short, int, int);
extern ABI struct Word ccx_word(struct Word, int, int, int, struct Word);
extern ABI struct Triple ccx_triple(struct Triple, int);
extern ABI struct Pair ccx_pair(struct Pair, int, int, int, int);
extern ABI int ccx_calls_reference(void);

ABI int reference_six(int a, long long b, signed char c, unsigned short d, int e, int f)
{
    return a + 2 * b + 3 * c + d + 5 * e + 7 * f;
}

ABI signed char reference_small(void)
{
    return -123;
}

ABI struct Triple reference_triple(struct Triple input, int step)
{
    input.a += step;
    return input;
}

ABI struct Pair reference_pair(struct Pair input, int a, int b, int c, int d)
{
    input.a += a + b;
    input.b += c + d;
    return input;
}

int ENTRY(void)
{
    struct Word word = ccx_word((struct Word){4}, 3, 2, 1, (struct Word){5});
    struct Triple triple = {3, 4, 5};
    struct Triple next = ccx_triple(triple, 4);
    struct Pair pair = {14, 25};
    struct Pair result = ccx_pair(pair, 1, 2, 3, 4);
    if (word.value != 15 || next.a != 7 || next.b != 4 || next.c != 5 || triple.a != 3 ||
        result.a != 17 || result.b != 32 || pair.a != 14 || pair.b != 25 ||
        ccx_six(1, 3, -2, 9, 4, 5) != 65 || ccx_initialized != 5 || ccx_uninitialized != 0 ||
        ccx_calls_reference() != 42)
        return 1;
    return ccx_uninitialized;
}
