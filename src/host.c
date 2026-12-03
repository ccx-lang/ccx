#include "ccx.h"

#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>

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

char *host_read(const char *path)
{
    enum { MAX_SOURCE = 4 * 1024 * 1024 };
    FILE *file = fopen(path, "rb");
    Location loc = {path, 0, 0};
    char *data;
    long length;
    size_t i;
    if (!file)
        fail(loc, "cannot open input", NULL);
    if (fseek(file, 0, SEEK_END) || (length = ftell(file)) < 0 ||
        length > MAX_SOURCE || fseek(file, 0, SEEK_SET))
        fail(loc, "cannot read input size or file exceeds source limit", NULL);
    data = host_resize(NULL, (size_t)length + 1);
    if (fread(data, 1, (size_t)length, file) != (size_t)length || fclose(file))
        fail(loc, "cannot read input", NULL);
    for (i = 0; i < (size_t)length; ++i) {
        if (!data[i])
            fail(loc, "NUL in text input", NULL);
    }
    data[length] = 0;
    return data;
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
