typedef struct { unsigned char bytes[3]; } Tiny;
typedef struct { unsigned long first; int second; } Pair;
typedef struct { unsigned long a, b, c; } Wide;

Tiny tiny(int value);
Pair pair(int a, int b);
Wide wide(Wide records, int a, int b, int c, int d, int e, int f, int g, int h);

#ifndef CALLER_ONLY
Tiny tiny(int value)
{
    return (Tiny){{1, 2, value}};
}

Pair pair(int a, int b)
{
    Pair result = {a, b};
    return result;
}

Wide wide(Wide numbers, int a, int b, int c, int d, int e, int f, int g, int h)
{
    numbers.a += a + b + c + d;
    numbers.b += e + f + g;
    numbers.c += h;
    return h ? numbers : (Wide){0, 0, 0};
}
#endif

#ifndef CALLEE_ONLY
int main(void)
{
    Tiny (*get)(int) = tiny;
    Pair values = pair(41, -5);
    Wide original = {1, 2, 3};
    Wide changed = wide(original, 1, 2, 3, 4, 5, 6, 7, 8);
    if (get(40).bytes[2] != 40 || tiny(99).bytes[0] != 1)
        return 1;
    if (values.first != 41 || values.second != -5 || pair(1, 42).second != 42)
        return 2;
    if (changed.a != 11 || changed.b != 20 || changed.c != 11 || original.c != 3)
        return 3;
    return 42;
}
#endif
