#include <stddef.h>
#include <stdint.h>
#include <limits.h>
#include <iso646.h>
#include <stdnoreturn.h>

#if defined(__CHAR_UNSIGNED__)
#if CHAR_MIN != 0 || CHAR_MAX != 255
#error incorrect unsigned character limits
#endif
#else
#if CHAR_MIN != -128 || CHAR_MAX != 127
#error incorrect signed character limits
#endif
#endif

struct Inner { int16_t leaf; };
struct Outer {
    char first;
    struct Inner items[3];
    long last;
    _Static_assert(CHAR_BIT == 8, "byte size");
};

_Static_assert(offsetof(struct Outer, items[2].leaf) == 6, "nested member offset");
_Static_assert(offsetof(struct Outer, last) == 8, "long member offset");
_Static_assert(_Alignof(struct Outer) == 8, "structure alignment");
_Static_assert(_Alignof(char[3]) < _Alignof(short), "array alignment");

static noreturn void stop(void)
{
    for (;;) { }
}

int main(void)
{
    int value = 28;
    _Static_assert(sizeof(struct Outer) == 16, "structure size");
    if (value and not 0 and (CHAR_BIT not_eq 0))
        return value + offsetof(struct Outer, items[2].leaf) + _Alignof(long);
    stop();
}
