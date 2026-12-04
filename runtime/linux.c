#include "ccx.h"

#include <string.h>

/* Linux syscall numbers used by the minimal runtime. */
#ifdef __CCX_LINUX_X86_64
enum {
    SYS_FCHMOD = 91, SYS_OPENAT = 257, SYS_CLOSE = 3, SYS_LSEEK = 8,
    SYS_READ = 0, SYS_WRITE = 1, SYS_EXIT = 60, SYS_MUNMAP = 11, SYS_MMAP = 9
};
#else
enum {
    SYS_FCHMOD = 52, SYS_OPENAT = 56, SYS_CLOSE = 57, SYS_LSEEK = 62,
    SYS_READ = 63, SYS_WRITE = 64, SYS_EXIT = 93, SYS_MUNMAP = 215, SYS_MMAP = 222
};
#endif

enum {
    AT_CURRENT_DIRECTORY = -100, ERROR_NOT_FOUND = 2, ERROR_INTERRUPTED = 4,
    ERROR_NOT_DIRECTORY = 20, OPEN_WRITE = 1, OPEN_CREATE = 64, OPEN_TRUNCATE = 512,
    SEEK_START = 0, SEEK_END = 2, PROT_READ_WRITE = 3, MAP_PRIVATE_ANONYMOUS = 34,
    MAX_INPUT_SIZE = 16 * 1024 * 1024
};

/* The linker emits the implementation from the target package. */
long __ccx_syscall6(long a, long b, long c, long d, long e, long f, long number);

typedef struct {
    size_t size;
    unsigned long padding;
} Allocation;

static long syscall3(long number, long a, long b, long c)
{
    return __ccx_syscall6(a, b, c, 0, 0, 0, number);
}

static int write_all(long fd, const void *bytes, size_t size)
{
    const unsigned char *cursor = bytes;
    while (size) {
        long amount = syscall3(SYS_WRITE, fd, (long)cursor, (long)size);
        if (amount == -ERROR_INTERRUPTED)
            continue;
        if (amount <= 0)
            return 0;
        cursor += amount;
        size -= (size_t)amount;
    }
    return 1;
}

static void diagnostic(const char *text)
{
    write_all(2, text, strlen(text));
}

static void diagnostic_number(unsigned v)
{
    char digits[16];
    char *begin = digits + sizeof digits;
    char *end = begin;
    do {
        *--begin = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    write_all(2, begin, (size_t)(end - begin));
}

_Noreturn void fail(Location loc, const char *message, const char *detail)
{
    if (loc.path) {
        diagnostic(loc.path);
        if (loc.line) {
            diagnostic(":");
            diagnostic_number(loc.line);
            diagnostic(":");
            diagnostic_number(loc.column);
        }
        diagnostic(": ");
    } else {
        diagnostic("ccx: ");
    }
    diagnostic(message);
    if (detail) {
        diagnostic(": ");
        diagnostic(detail);
    }
    diagnostic("\n");
    for (;;)
        syscall3(SYS_EXIT, 1, 0, 0);
}

static void release(Allocation *allocation)
{
    if (syscall3(SYS_MUNMAP, (long)allocation, (long)(sizeof *allocation + allocation->size), 0) < 0)
        fail((Location){0}, "cannot release memory", NULL);
}

void *host_resize(void *old, size_t size)
{
    Allocation *previous = old ? (Allocation *)old - 1 : NULL;
    Allocation *next;
    long mapping;
    if (!size) {
        if (previous)
            release(previous);
        return NULL;
    }
    if (previous && previous->size == size)
        return old;
    if (size > SIZE_MAX - sizeof *next)
        fail((Location){0}, "out of memory", NULL);
    mapping = __ccx_syscall6(0, (long)(size + sizeof *next), PROT_READ_WRITE,
                             MAP_PRIVATE_ANONYMOUS, -1, 0, SYS_MMAP);
    if (mapping < 0 && mapping >= -4095)
        fail((Location){0}, "out of memory", NULL);
    next = (Allocation *)mapping;
    next->size = size;
    if (previous) {
        memcpy(next + 1, old, previous->size < size ? previous->size : size);
        release(previous);
    }
    return next + 1;
}

static long open_file(const char *path, long flags, long mode)
{
    long fd;
    do {
        fd = __ccx_syscall6(AT_CURRENT_DIRECTORY, (long)path, flags, mode, 0, 0, SYS_OPENAT);
    } while (fd == -ERROR_INTERRUPTED);
    return fd;
}

static unsigned char *read_binary(const char *path, size_t *size, int optional)
{
    Location loc = {path, 0, 0};
    long fd = open_file(path, 0, 0);
    long length;
    unsigned char *data;
    size_t offset = 0;
    if (optional && (fd == -ERROR_NOT_FOUND || fd == -ERROR_NOT_DIRECTORY))
        return NULL;
    if (fd < 0)
        fail(loc, "cannot open input", NULL);
    length = syscall3(SYS_LSEEK, fd, 0, SEEK_END);
    if (length < 0 || length > MAX_INPUT_SIZE || syscall3(SYS_LSEEK, fd, 0, SEEK_START) < 0)
        fail(loc, "cannot read input size or file exceeds input limit", NULL);
    data = host_resize(NULL, (size_t)length + 1);
    while (offset < (size_t)length) {
        long amount = syscall3(SYS_READ, fd, (long)(data + offset), length - (long)offset);
        if (amount == -ERROR_INTERRUPTED)
            continue;
        if (amount <= 0)
            fail(loc, "cannot read input", NULL);
        offset += (size_t)amount;
    }
    if (syscall3(SYS_CLOSE, fd, 0, 0) < 0)
        fail(loc, "cannot read input", NULL);
    data[length] = 0;
    *size = (size_t)length;
    return data;
}

unsigned char *host_read_binary(const char *path, size_t *size)
{
    return read_binary(path, size, 0);
}

static char *read_text(const char *path, int optional)
{
    size_t size;
    unsigned char *data = read_binary(path, &size, optional);
    if (data && memchr(data, 0, size))
        fail((Location){path, 0, 0}, "NUL in text input", NULL);
    return (char *)data;
}

char *host_read(const char *path)
{
    return read_text(path, 0);
}

char *host_read_optional(const char *path)
{
    return read_text(path, 1);
}

void host_write(const char *path, const void *bytes, size_t size, int executable)
{
    Location loc = {path, 0, 0};
    long fd = open_file(path, OPEN_WRITE | OPEN_CREATE | OPEN_TRUNCATE, 0666);
    if (fd < 0)
        fail(loc, "cannot open output", NULL);
    if (!write_all(fd, bytes, size))
        fail(loc, "cannot write output", NULL);
    if (executable && syscall3(SYS_FCHMOD, fd, 0755, 0) < 0)
        fail(loc, "cannot set executable permissions", NULL);
    if (syscall3(SYS_CLOSE, fd, 0, 0) < 0)
        fail(loc, "cannot write output", NULL);
}
