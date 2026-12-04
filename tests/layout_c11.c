struct Inner { short leaf; };
struct Outer {
    char first;
    struct Inner items[3];
    long last;
    _Static_assert(sizeof(char) == 1, "byte size");
};

_Static_assert(__builtin_offsetof(struct Outer, items[2].leaf) == 6, "nested member offset");
_Static_assert(__builtin_offsetof(struct Outer, last) == 8, "long member offset");
_Static_assert(_Alignof(struct Outer) == 8, "structure alignment");
_Static_assert(_Alignof(char[3]) < _Alignof(short), "array alignment");

static _Noreturn void stop(void)
{
    for (;;) { }
}

int main(void)
{
    int value = 28;
    _Static_assert(sizeof(struct Outer) == 16, "structure size");
    if (value)
        return value + __builtin_offsetof(struct Outer, items[2].leaf) + _Alignof(long);
    stop();
}
