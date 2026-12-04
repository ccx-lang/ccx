struct Small { unsigned char bytes[3]; };
struct Pair { long a; long b; };
struct Large { long a; long b; long c; };

int reference_stack(int a, int b, int c, int d, int e, int f, int g, int h,
                    signed char i, unsigned short j, int k, struct Small l, long m);

int ccx_stack(int a, int b, int c, int d, int e, int f, int g, int h,
              signed char i, unsigned short j, int k, struct Small l, long m)
{
    int (*reference)(int, int, int, int, int, int, int, int, signed char,
                     unsigned short, int, struct Small, long) = reference_stack;
    int seen = reference(a, b, c, d, e, f, g, h, i, j, k, l, m);
    if (a + b + c + d + e + f + g + h != 36 || i != -17 || j != 65000 ||
        k != 2147483600 || l.bytes[0] != 5 || l.bytes[1] != 19 || l.bytes[2] != 25 ||
        m != 0x12345678000L)
        return 1;
    return seen;
}

struct Pair ccx_pair(struct Pair pair)
{
    pair.b += pair.a;
    return pair;
}

struct Large ccx_large(struct Large value)
{
    value.c += value.a + value.b;
    return value;
}
