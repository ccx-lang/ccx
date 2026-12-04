#define _POSIX_C_SOURCE 200809L

#include "ccx.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

_Noreturn void fail(Location loc, const char *message, const char *detail)
{
    if (loc.path && loc.line)
        fprintf(stderr, "%s:%u:%u: ", loc.path, loc.line, loc.column);
    else if (loc.path)
        fprintf(stderr, "%s: ", loc.path);
    else
        fprintf(stderr, "ccx: ");
    fprintf(stderr, "%s%s%s\n", message, detail ? ": " : "", detail ? detail : "");
    exit(1);
}

void *host_resize(void *old, size_t size)
{
    void *ptr;
    if (!size) {
        free(old);
        return NULL;
    }
    ptr = realloc(old, size);
    if (!ptr)
        fail((Location){0}, "out of memory", NULL);
    return ptr;
}

enum { READ_REQUIRED, READ_IF_PRESENT, READ_CACHE };

static unsigned char *read_binary(const char *path, size_t *size, int optional)
{
    enum { MAX_INPUT = 16 * 1024 * 1024 };
    FILE *file = fopen(path, "rb");
    Location loc = {path, 0, 0};
    unsigned char *data;
    long length;
    if (!file && (optional == READ_CACHE || (optional && (errno == ENOENT || errno == ENOTDIR))))
        return NULL;
    if (!file)
        fail(loc, "cannot open input", NULL);
    if (fseek(file, 0, SEEK_END) || (length = ftell(file)) < 0 ||
        length > MAX_INPUT || fseek(file, 0, SEEK_SET)) {
        fclose(file);
        if (optional == READ_CACHE)
            return NULL;
        fail(loc, "cannot read input size or file exceeds input limit", NULL);
    }
    data = host_resize(NULL, (size_t)length + 1);
    size_t amount = fread(data, 1, (size_t)length, file);
    if (fclose(file) || amount != (size_t)length) {
        free(data);
        if (optional == READ_CACHE)
            return NULL;
        fail(loc, "cannot read input", NULL);
    }
    data[length] = 0;
    *size = (size_t)length;
    return data;
}

unsigned char *host_read_binary(const char *path, size_t *size)
{
    return read_binary(path, size, READ_REQUIRED);
}

static char *read_text(const char *path, int optional)
{
    size_t i, length;
    unsigned char *data = read_binary(path, &length, optional);
    if (!data)
        return NULL;
    for (i = 0; i < length; ++i) {
        if (!data[i])
            fail((Location){path, 0, 0}, "NUL in text input", NULL);
    }
    return (char *)data;
}

char *host_read(const char *path)
{
    return read_text(path, READ_REQUIRED);
}

char *host_read_optional(const char *path)
{
    return read_text(path, READ_IF_PRESENT);
}

void host_write(const char *path, const void *bytes, size_t size, int executable)
{
    FILE *file = fopen(path, "wb");
    Location loc = {path, 0, 0};
    if (!file)
        fail(loc, "cannot open output", NULL);
    if (fwrite(bytes, 1, size, file) != size || fclose(file))
        fail(loc, "cannot write output", NULL);
    if (executable && chmod(path, 0755))
        fail(loc, "cannot set executable permissions", NULL);
}

unsigned char *host_read_cache(const char *path, size_t *size)
{
    return read_binary(path, size, READ_CACHE);
}

unsigned char *host_executable_bytes(const char *program, size_t *size)
{
#ifdef __APPLE__
    char path[4096];
    uint32_t capacity = sizeof path;
    unsigned char *data = _NSGetExecutablePath(path, &capacity) == 0 ? read_binary(path, size, READ_CACHE) : NULL;
#else
    unsigned char *data = read_binary("/proc/self/exe", size, READ_CACHE);
#endif
    return data ? data : read_binary(program, size, READ_CACHE);
}

void host_cache_directory(const char *path)
{
    mkdir(path, 0700);
}

void host_publish_cache(const char *path, const void *bytes, size_t size)
{
    size_t length = strlen(path);
    char *temporary = host_resize(NULL, length + sizeof ".tmp.XXXXXX");
    memcpy(temporary, path, length);
    strcpy(temporary + length, ".tmp.XXXXXX");
    int fd = mkstemp(temporary);
    if (fd >= 0) {
        FILE *file = fdopen(fd, "wb");
        if (file) {
            size_t written = fwrite(bytes, 1, size, file);
            if (fclose(file) || written != size || rename(temporary, path))
                unlink(temporary);
        } else {
            close(fd);
            unlink(temporary);
        }
    }
    free(temporary);
}

uint64_t host_monotonic_ns(void)
{
    struct timespec clock;
    if (clock_gettime(CLOCK_MONOTONIC, &clock))
        return 0;
    return (uint64_t)clock.tv_sec * 1000000000UL + (uint64_t)clock.tv_nsec;
}
