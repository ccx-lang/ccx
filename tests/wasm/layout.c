struct Layout {
    char tag;
    void *pointer;
    long length;
    long long wide;
};

_Static_assert(sizeof(int) == 4, "int");
_Static_assert(sizeof(long) == 4, "long");
_Static_assert(sizeof(void *) == 4, "pointer");
_Static_assert(sizeof(sizeof(void *)) == 4, "size expression");
_Static_assert(sizeof(long long) == 8, "long long");
_Static_assert(_Alignof(struct Layout) == 8, "struct alignment");
_Static_assert(__builtin_offsetof(struct Layout, pointer) == 4, "pointer offset");
_Static_assert(__builtin_offsetof(struct Layout, length) == 8, "long offset");
_Static_assert(__builtin_offsetof(struct Layout, wide) == 16, "long long offset");
_Static_assert(sizeof(struct Layout) == 24, "struct size");

long marker = 0x12345678L;
struct Layout record = {1, &marker, -2L, -3LL};
void *first = &marker;
