#ifndef CCX_STDDEF_H
#define CCX_STDDEF_H

/* Types used by the LP64 bootstrap runtime. */
typedef unsigned long size_t;
typedef long ptrdiff_t;
typedef int wchar_t;

#define NULL 0

#define offsetof(type, member) __builtin_offsetof(type, member)

#endif
