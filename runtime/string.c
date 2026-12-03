#include <stdint.h>
#include <string.h>

void *memcpy(void *dest, const void *src, size_t n)
{
    unsigned char *d = dest;
    const unsigned char *s = src;
    for (size_t i = 0; i < n; ++i)
        d[i] = s[i];
    return dest;
}

void *memmove(void *dest, const void *src, size_t n)
{
    unsigned char *d = dest;
    const unsigned char *s = src;
    if ((uintptr_t)d <= (uintptr_t)s) {
        for (size_t i = 0; i < n; ++i)
            d[i] = s[i];
    } else {
        while (n) {
            --n;
            d[n] = s[n];
        }
    }
    return dest;
}

void *memset(void *dest, int byte, size_t n)
{
    unsigned char *d = dest;
    for (size_t i = 0; i < n; ++i)
        d[i] = byte;
    return dest;
}

int memcmp(const void *left, const void *right, size_t n)
{
    const unsigned char *a = left, *b = right;
    for (size_t i = 0; i < n; ++i)
        if (a[i] != b[i])
            return a[i] - b[i];
    return 0;
}

void *memchr(const void *src, int byte, size_t n)
{
    const unsigned char *s = src;
    unsigned char wanted = byte;
    for (size_t i = 0; i < n; ++i)
        if (s[i] == wanted)
            return (void *)(s + i);
    return NULL;
}

size_t strlen(const char *s)
{
    const char *end = s;
    while (*end)
        ++end;
    return end - s;
}

int strcmp(const char *left, const char *right)
{
    const unsigned char *a = (const unsigned char *)left;
    const unsigned char *b = (const unsigned char *)right;
    while (*a && *a == *b) {
        ++a;
        ++b;
    }
    return *a - *b;
}

int strncmp(const char *left, const char *right, size_t n)
{
    const unsigned char *a = (const unsigned char *)left;
    const unsigned char *b = (const unsigned char *)right;
    for (size_t i = 0; i < n; ++i)
        if (!a[i] || a[i] != b[i])
            return a[i] - b[i];
    return 0;
}

char *strcpy(char *dest, const char *src)
{
    char *d = dest;
    while ((*d++ = *src++))
        ;
    return dest;
}

char *strcat(char *dest, const char *src)
{
    strcpy(dest + strlen(dest), src);
    return dest;
}

char *strchr(const char *s, int byte)
{
    char wanted = byte;
    for (;;) {
        if (*s == wanted)
            return (char *)s;
        if (!*s)
            return NULL;
        ++s;
    }
}

char *strrchr(const char *s, int byte)
{
    char wanted = byte;
    const char *last = NULL;
    do {
        if (*s == wanted)
            last = s;
    } while (*s++);
    return (char *)last;
}

size_t strspn(const char *s, const char *accept)
{
    size_t i = 0;
    while (s[i] && strchr(accept, s[i]))
        ++i;
    return i;
}
