struct Small { unsigned char bytes[3]; };
struct Pair { long a; long b; };
struct Large { long a; long b; long c; };
struct Mixed { char c; int i; };
struct Triple { int a; int b; int c; };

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

/* Darwin packs stack scalars, but small aggregates keep 8-byte aligned words. */
int reference_packed(int a, int b, int c, int d, int e, int f, int g, int h,
                     signed char i, struct Small j, int k, struct Mixed l,
                     short m, struct Triple n, signed char o);
int reference_spill(int a, int b, int c, int d, int e, int f, int g,
                    struct Pair h, signed char i, struct Small j, struct Mixed k);

int ccx_packed(int a, int b, int c, int d, int e, int f, int g, int h,
               signed char i, struct Small j, int k, struct Mixed l,
               short m, struct Triple n, signed char o)
{
    int seen = reference_packed(a, b, c, d, e, f, g, h, i, j, k, l, m, n, o);
    if (a + b + c + d + e + f + g + h != 36 || i != -17 || j.bytes[0] != 5 ||
        j.bytes[1] != 19 || j.bytes[2] != 25 || k != 1234567 || l.c != 'x' ||
        l.i != -77777 || m != -300 || n.a != 66051 || n.b != -40506 ||
        n.c != 70809 || o != 99)
        return 10;
    return seen;
}

int ccx_spill(int a, int b, int c, int d, int e, int f, int g,
              struct Pair h, signed char i, struct Small j, struct Mixed k)
{
    int seen = reference_spill(a, b, c, d, e, f, g, h, i, j, k);
    if (a + b + c + d + e + f + g != 28 || h.a != 19 || h.b != 23 || i != -5 ||
        j.bytes[0] != 5 || j.bytes[1] != 19 || j.bytes[2] != 25 || k.c != 'x' ||
        k.i != -77777)
        return 12;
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
