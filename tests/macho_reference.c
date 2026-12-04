struct Small { unsigned char bytes[3]; };
struct Pair { long a; long b; };
struct Large { long a; long b; long c; };
struct Mixed { char c; int i; };
struct Triple { int a; int b; int c; };

int ccx_stack(int a, int b, int c, int d, int e, int f, int g, int h,
              signed char i, unsigned short j, int k, struct Small l, long m);
int ccx_packed(int a, int b, int c, int d, int e, int f, int g, int h,
               signed char i, struct Small j, int k, struct Mixed l,
               short m, struct Triple n, signed char o);
int ccx_spill(int a, int b, int c, int d, int e, int f, int g,
              struct Pair h, signed char i, struct Small j, struct Mixed k);
struct Pair ccx_pair(struct Pair pair);
struct Large ccx_large(struct Large value);

int reference_stack(int a, int b, int c, int d, int e, int f, int g, int h,
                    signed char i, unsigned short j, int k, struct Small l, long m)
{
    if (a != 1 || b != 2 || c != 3 || d != 4 || e != 5 || f != 6 || g != 7 || h != 8)
        return 2;
    if (i != -17 || j != 65000 || k != 2147483600 || l.bytes[0] != 5 ||
        l.bytes[1] != 19 || l.bytes[2] != 25 || m != 0x12345678000L)
        return 3;
    return 42;
}

int reference_packed(int a, int b, int c, int d, int e, int f, int g, int h,
                     signed char i, struct Small j, int k, struct Mixed l,
                     short m, struct Triple n, signed char o)
{
    if (a + b + c + d + e + f + g + h != 36 || i != -17 || j.bytes[0] != 5 ||
        j.bytes[1] != 19 || j.bytes[2] != 25 || k != 1234567 || l.c != 'x' ||
        l.i != -77777 || m != -300 || n.a != 66051 || n.b != -40506 ||
        n.c != 70809 || o != 99)
        return 11;
    return 42;
}

int reference_spill(int a, int b, int c, int d, int e, int f, int g,
                    struct Pair h, signed char i, struct Small j, struct Mixed k)
{
    if (a + b + c + d + e + f + g != 28 || h.a != 19 || h.b != 23 || i != -5 ||
        j.bytes[0] != 5 || j.bytes[1] != 19 || j.bytes[2] != 25 || k.c != 'x' ||
        k.i != -77777)
        return 13;
    return 42;
}

int main(void)
{
    struct Pair pair = ccx_pair((struct Pair){19, 23});
    struct Large large = ccx_large((struct Large){6, 19, 17});
    struct Small value = {{5, 19, 25}};
    struct Mixed mixed = {'x', -77777};
    struct Triple triple = {66051, -40506, 70809};
    struct Pair spilled = {19, 23};
    int packed = ccx_packed(1, 2, 3, 4, 5, 6, 7, 8, -17, value, 1234567, mixed, -300, triple, 99);
    int spill = ccx_spill(1, 2, 3, 4, 5, 6, 7, spilled, -5, value, mixed);
    if (pair.a != 19 || pair.b != 42 || large.a != 6 || large.b != 19 || large.c != 42)
        return 4;
    if (packed != 42)
        return packed;
    if (spill != 42)
        return spill;
    return ccx_stack(1, 2, 3, 4, 5, 6, 7, 8, -17, 65000, 2147483600, value, 0x12345678000L);
}
