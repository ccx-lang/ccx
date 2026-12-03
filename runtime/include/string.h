#ifndef CCX_STRING_H
#define CCX_STRING_H

#include <stddef.h>

/* The bootstrap runtime provides these byte and string operations. */
void *memcpy(void *dest, const void *src, size_t n);
void *memmove(void *dest, const void *src, size_t n);
void *memset(void *dest, int byte, size_t n);
int memcmp(const void *a, const void *b, size_t n);
void *memchr(const void *s, int byte, size_t n);

size_t strlen(const char *s);
int strcmp(const char *a, const char *b);
int strncmp(const char *a, const char *b, size_t n);
char *strcpy(char *dest, const char *src);
char *strcat(char *dest, const char *src);
char *strchr(const char *s, int byte);
char *strrchr(const char *s, int byte);
size_t strspn(const char *s, const char *accept);

#endif
