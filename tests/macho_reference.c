struct Small { unsigned char bytes[3]; };
struct Pair { long a; long b; };
struct Large { long a; long b; long c; };

int ccx_stack(int a, int b, int c, int d, int e, int f, int g, int h,
              signed char i, unsigned short j, int k, struct Small l, long m);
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

int main(void)
{
    struct Pair pair = ccx_pair((struct Pair){19, 23});
    struct Large large = ccx_large((struct Large){6, 19, 17});
    struct Small value = {{5, 19, 25}};
    if (pair.a != 19 || pair.b != 42 || large.a != 6 || large.b != 19 || large.c != 42)
        return 4;
    return ccx_stack(1, 2, 3, 4, 5, 6, 7, 8, -17, 65000, 2147483600, value, 0x12345678000L);
}
