#include <stdlib.h>
#include <windows.h>

void *benchmark_realloc(void *memory, unsigned long long size)
{
    return realloc(memory, size);
}

long write(int fd, const void *data, unsigned long size)
{
    DWORD written;
    if (fd != 1 || !WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), data, size, &written, NULL))
        return -1;
    return (long)written;
}

struct ThreadClock {
    long seconds;
    long nanos;
};

static unsigned long long ticks(FILETIME time)
{
    return ((unsigned long long)time.dwHighDateTime << 32) | time.dwLowDateTime;
}

int benchmark_thread_clock(void *value)
{
    FILETIME created, exited, kernel, user;
    if (!GetThreadTimes(GetCurrentThread(), &created, &exited, &kernel, &user))
        return -1;
    unsigned long long elapsed = ticks(kernel) + ticks(user);
    struct ThreadClock *clock = value;
    clock->seconds = (long)(elapsed / 10000000);
    clock->nanos = (long)(elapsed % 10000000) * 100;
    return 0;
}

int benchmark_extra_integer(const char *name, unsigned long long size, unsigned long long *result)
{
    (void)name;
    (void)size;
    (void)result;
    return 0;
}
