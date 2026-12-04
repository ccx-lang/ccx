#define A 6
#define PRODUCT(x, y) ((x) * (y))

#if !defined A || defined(MISSING) || UNKNOWN_NAME
#error incorrect identifier handling
#endif

#if PRODUCT(A + 1, 6) != 42 || ((2 << 3) & 7) || (8 | 3 ^ 1) != 10
#error incorrect operator precedence
#endif

#if (-4 >> 1) != -2 || '\n' != 10 || (-1 == 18446744073709551615ULL) == 0
#error incorrect 64-bit evaluation
#endif

#if 0xffffffff < 0 || !((1 ? -1 : 0u) > 0) || ((1ULL << 63) >> 63) != 1
#error incorrect signedness
#endif

#if 0
#if 1 / 0
#error skipped branch
#endif
#elif (1 || 1 / 0) && (!(0 && 1 / 0)) && (1 ? 42 : 1 / 0) == 42
#define RESULT 42
#else
#error incorrect lazy evaluation
#endif

int main(void) { return RESULT; }
