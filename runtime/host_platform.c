#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

/* Keep system types, constants and platform headers on the C side. */
void *host_platform_open(const char *path, const char *mode, int *missing)
{
    FILE *file = fopen(path, mode);
    if (missing)
        *missing = !file && (errno == ENOENT || errno == ENOTDIR);
    return file;
}

long host_platform_input_length(void *stream)
{
    FILE *file = stream;
    long length;
    if (fseek(file, 0, SEEK_END) || (length = ftell(file)) < 0 || fseek(file, 0, SEEK_SET))
        return -1;
    return length;
}

size_t host_platform_read(void *stream, void *bytes, size_t size)
{
    return fread(bytes, 1, size, stream);
}

int host_platform_close(void *stream)
{
    return fclose(stream);
}

int host_platform_write_and_close(void *stream, const void *bytes, size_t size)
{
    size_t written = fwrite(bytes, 1, size, stream);
    return fclose(stream) || written != size;
}

void *host_platform_open_temporary(char *path)
{
    int fd = mkstemp(path);
    FILE *file;
    if (fd < 0)
        return NULL;
    file = fdopen(fd, "wb");
    if (!file) {
        close(fd);
        unlink(path);
    }
    return file;
}

int host_platform_make_executable(const char *path)
{
    return chmod(path, 0755);
}

void host_platform_make_cache_directory(const char *path)
{
    mkdir(path, 0700);
}

const char *host_platform_executable_path(char *buffer, unsigned capacity)
{
#ifdef __APPLE__
    uint32_t length = capacity;
    return _NSGetExecutablePath(buffer, &length) == 0 ? buffer : NULL;
#else
    (void)buffer;
    (void)capacity;
    return "/proc/self/exe";
#endif
}

unsigned long host_platform_monotonic_ns(void)
{
    struct timespec clock;
    if (clock_gettime(CLOCK_MONOTONIC, &clock))
        return 0;
    return (unsigned long)clock.tv_sec * 1000000000UL + (unsigned long)clock.tv_nsec;
}

void host_platform_stderr(const char *text, size_t length)
{
    fwrite(text, 1, length, stderr);
}
