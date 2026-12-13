#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef unsigned long long U64;

struct Sample {
    U64 checksum, nanoseconds;
};

extern U64 benchmark_sum(const U64 *data, U64 count);
extern U64 benchmark_serial(U64 value, U64 count);
extern U64 benchmark_call(U64 value, U64 count);
#ifdef BENCHMARK_MANAGED
extern int benchmark_managed(U64 count, struct Sample *samples);
#endif

U64 benchmark_step(U64 value, U64 index)
{
    return (value ^ (value >> 13)) * 0x9E3779B185EBCA87ULL + index;
}

static clockid_t timing_clock = CLOCK_UPTIME_RAW;

U64 benchmark_now(void)
{
    return clock_gettime_nsec_np(timing_clock);
}

static int run(const U64 *data, U64 count, U64 expected_sum, U64 expected_serial, int report)
{
    const char *names[] = {"pointer", "serial", "call", "heap_index", "span_index", "heap_foreach"};
    const U64 expected[] = {expected_sum, expected_serial, expected_serial, expected_sum, expected_sum, expected_sum};
    struct Sample samples[sizeof names / sizeof names[0]];

    U64 start = benchmark_now();
    U64 sum = benchmark_sum(data, count);
    samples[0] = (struct Sample){sum, benchmark_now() - start};
    start = benchmark_now();
    U64 serial = benchmark_serial(42, count);
    samples[1] = (struct Sample){serial, benchmark_now() - start};
    start = benchmark_now();
    U64 call = benchmark_call(42, count);
    samples[2] = (struct Sample){call, benchmark_now() - start};

    unsigned measured = 3;
#ifdef BENCHMARK_MANAGED
    if (!benchmark_managed(count, &samples[measured])) {
        fputs("managed allocation failed\n", stderr);
        return 0;
    }
    measured = sizeof samples / sizeof samples[0];
#endif
    for (unsigned i = 0; i < measured; ++i) {
        if (samples[i].checksum != expected[i]) {
            fprintf(stderr, "%s returned %llu, expected %llu\n", names[i], samples[i].checksum, expected[i]);
            return 0;
        }
        if (report)
            printf("%s\t%llu\t%llu\n", names[i], samples[i].checksum, samples[i].nanoseconds);
    }
    return 1;
}

int main(int argc, char **argv)
{
    char *end;
    if (argc == 3 && !strcmp(argv[2], "--thread-cpu"))
        timing_clock = CLOCK_THREAD_CPUTIME_ID;
    else if (argc != 2)
        return 1;
    if (argv[1][0] < '0' || argv[1][0] > '9')
        return 1;
    errno = 0;
    U64 count = strtoull(argv[1], &end, 10);
    if (errno || *end || count > SIZE_MAX / sizeof(U64))
        return 1;
    U64 *data = malloc((count ? count : 1) * sizeof *data);
    if (!data) {
        perror("malloc");
        return 1;
    }
    U64 expected_sum = 0, expected_serial = 42;
    for (U64 i = 0; i < count; ++i) {
        data[i] = i;
        expected_sum += i;
        expected_serial = benchmark_step(expected_serial, i);
    }

    int passed = run(data, count, expected_sum, expected_serial, 0) &&
                 run(data, count, expected_sum, expected_serial, 1);
    free(data);
    return passed ? 0 : 1;
}
