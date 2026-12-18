#define _POSIX_C_SOURCE 200809L
#include <stdlib.h>
#include <string.h>
#include <time.h>

void *benchmark_realloc(void *memory, unsigned long long size)
{
    return realloc(memory, size);
}

int benchmark_thread_clock(void *value)
{
    struct timespec elapsed;
    if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &elapsed))
        return -1;
    /* The projected C driver expects a pair of native long fields. */
    long fields[] = {(long)elapsed.tv_sec, elapsed.tv_nsec};
    memcpy(value, fields, sizeof fields);
    return 0;
}
