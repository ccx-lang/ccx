#include <setjmp.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* Import the CCX types without redefining the SDK's 64-bit integer types. */
#define int64_t ccx_int64_t
#define uint64_t ccx_uint64_t
#include "ccx-abi.h"
#undef uint64_t
#undef int64_t

/* Keep the fixture's type names when the host view qualifies file-scope names. */
#ifdef CCX_FUZZ_NAMESPACED_ABI
#define CCX_TYPES_NAME(name) __ccx_c_name_ccx_dmodule_dccx_dtypes_d##name
typedef CCX_TYPES_NAME(Target) Target;
typedef CCX_TYPES_NAME(Module) Module;
typedef CCX_TYPES_NAME(Code) Code;
typedef CCX_TYPES_NAME(Parser) Parser;
typedef CCX_TYPES_NAME(uint64_ut) ccx_uint64_t;
typedef __ccx_c_name_ccx_dmodule_dccx_dlocation_dLocation Location;
#define OPT_NONE CCX_TYPES_NAME(OPT_uNONE)
#define OPT_BASIC CCX_TYPES_NAME(OPT_uBASIC)
#endif

/* Include fortified string macros after the projected function declarations. */
#include <string.h>

typedef union Allocation Allocation;
union Allocation {
    max_align_t alignment;
    struct {
        Allocation *next;
        Allocation *prev;
    } list;
};

static Allocation *allocations;
static Allocation *fixture_allocations;
static jmp_buf reject;
static const uint8_t *input;
static size_t input_size;
static Target target, candidate;
static Module module;
static Code code;
static char rv64_relocations[4096];
static const char rv64_target_path[] = "targets/riscv64-linux-lp64.target";
static const char rv64_relocation_path[] = "targets/riscv64-linux-lp64.target.reloc";

_Noreturn void fail(Location loc, const char *message, const char *detail)
{
    (void)loc;
    (void)message;
    (void)detail;
    longjmp(reject, 1);
}

void host_failure_status(int status)
{
    /* fail() reports rejected fuzz inputs through longjmp. */
    (void)status;
}

void host_diagnostic(Location loc, const char *message, const char *detail)
{
    (void)loc;
    (void)message;
    (void)detail;
}

int host_has_fast_memcpy(void)
{
    return 1;
}

void host_test_directory(char *path)
{
    (void)path;
    abort();
}

int host_start_test(char **arguments, const char *const *environment, unsigned start_timeout_ms, unsigned timeout_ms,
                    const char *outcome_path, const char *output_path, const char *error_path)
{
    (void)arguments;
    (void)environment;
    (void)start_timeout_ms;
    (void)timeout_ms;
    (void)outcome_path;
    (void)output_path;
    (void)error_path;
    abort();
}

void host_cancel_test(int handle)
{
    (void)handle;
}

int host_wait_test(int *status, ccx_uint64_t *started)
{
    (void)status;
    (void)started;
    abort();
}

unsigned host_cpu_count(void)
{
    abort();
}

void host_test_message(const char *text, size_t size)
{
    (void)text;
    (void)size;
    abort();
}

void *host_resize(void *old, size_t size)
{
    Allocation *node = old ? (Allocation *)old - 1 : NULL;
    Allocation *prev = node ? node->list.prev : NULL;
    Allocation *next = node ? node->list.next : allocations;
    if (size > SIZE_MAX - sizeof *node)
        abort();
    if (size) {
        node = realloc(node, sizeof *node + size);
        if (!node)
            abort();
        node->list.prev = prev;
        node->list.next = next;
    } else if (node) {
        free(node);
        node = next;
    } else {
        return NULL;
    }
    if (prev)
        prev->list.next = node;
    else
        allocations = node;
    if (next)
        next->list.prev = size ? node : prev;
    return size ? node + 1 : NULL;
}

unsigned char *host_read_binary(const char *path, size_t *size)
{
    unsigned char *copy;
    if (strcmp(path, "input.c") && strcmp(path, "input.o"))
        fail((Location){0}, "fuzz input contains no auxiliary files", path);
    copy = host_resize(NULL, input_size + 1);
    memcpy(copy, input, input_size);
    copy[input_size] = 0;
    *size = input_size;
    return copy;
}

char *host_read(const char *path)
{
    size_t size;
    char *copy = (char *)host_read_binary(path, &size);
    if (memchr(copy, 0, size))
        fail((Location){0}, "NUL in text input", NULL);
    return copy;
}

char *host_read_optional(const char *path)
{
    if (!strcmp(path, rv64_relocation_path)) {
        char *copy = host_resize(NULL, strlen(rv64_relocations) + 1);
        return strcpy(copy, rv64_relocations);
    }
    return strcmp(path, "input.c") ? NULL : host_read(path);
}

unsigned char *host_read_cache(const char *path, size_t *size)
{
    (void)path;
    (void)size;
    return NULL;
}

unsigned char *host_read_bounded(const char *path, size_t *size, size_t limit, int cache)
{
    if (cache)
        return host_read_cache(path, size);
    if (input_size > limit)
        fail((Location){0}, "file exceeds input limit", path);
    return host_read_binary(path, size);
}

unsigned char *host_executable_bytes(const char *program, size_t *size)
{
    return host_read_cache(program, size);
}

unsigned host_path_key(const char *path, char *key, unsigned capacity)
{
    /* Fuzz inputs use an in-memory filesystem and never request sidecars. */
    (void)path;
    (void)key;
    (void)capacity;
    abort();
}

void host_cache_directory(const char *path)
{
    (void)path;
}

void host_publish_cache(const char *path, const void *bytes, size_t size)
{
    (void)path;
    (void)bytes;
    (void)size;
}

ccx_uint64_t host_monotonic_ns(void)
{
    return 0;
}

void host_write(const char *path, const void *bytes, size_t size, int executable)
{
    (void)bytes;
    (void)size;
    (void)executable;
    if (strcmp(path, "output"))
        abort();
}

static void read_fixture(const char *path, char *source, size_t capacity)
{
    FILE *file = fopen(path, "rb");
    size_t size;
    if (!file)
        abort();
    size = fread(source, 1, capacity - 1, file);
    if (ferror(file) || !feof(file) || fclose(file))
        abort();
    source[size] = 0;
}

int LLVMFuzzerInitialize(int *argc, char ***argv)
{
    static char source[16384];
    Parser p;
    (void)argc;
    (void)argv;
    read_fixture(rv64_target_path, source, sizeof source);
    read_fixture(rv64_relocation_path, rv64_relocations, sizeof rv64_relocations);
    if (setjmp(reject))
        abort();
    parser_init(&p, rv64_target_path, source);
    target_parse(&target, &p);
    fixture_allocations = allocations;
    return 0;
}

extern void *ccx_runtime_memmove(void *dest, const void *src, unsigned long n);
extern int ccx_runtime_memcmp(const void *left, const void *right, unsigned long n);

static void exercise_bytes(void)
{
    unsigned char actual[64] = {0}, expected[64] = {0};
    size_t size = input_size < sizeof actual ? input_size : sizeof actual;
    size_t from, to, length;
    int shifted, equivalent;
    if (!size)
        return;
    memcpy(actual, input, size);
    memcpy(expected, input, size);
    from = input[0] % sizeof actual;
    to = input[size - 1] % sizeof actual;
    length = sizeof actual - (from > to ? from : to);
    memmove(expected + to, expected + from, length);
    if (ccx_runtime_memmove(actual + to, actual + from, length) != actual + to)
        abort();
    if (memcmp(expected, actual, sizeof actual) ||
        ccx_runtime_memcmp(expected, actual, sizeof actual))
        abort();
    shifted = ccx_runtime_memcmp(actual, input, size);
    equivalent = memcmp(expected, input, size);
    if ((shifted < 0) != (equivalent < 0) || (shifted > 0) != (equivalent > 0))
        abort();
}

static void exercise(unsigned char kind)
{
    Parser p;
    if (kind == 'B') {
        exercise_bytes();
        return;
    }
    if (kind == 'T') {
        const char *text = host_read("input.c");
        memset(&candidate, 0, sizeof candidate);
        parser_init(&p, "input.target", text);
        target_parse(&candidate, &p);
        return;
    }
    /* Only the used byte and fixup prefixes are read. */
    code.size = code.entry_size = code.fix_count = code.data_fix_count = code.text_alignment = 0;
    memset(code.data, 0, sizeof code.data);
    memset(&module, 0, sizeof module);
    if (kind == 'E') {
        const char *const paths[] = {"input.o"};
        elf_link(&target, &module, &code, paths, 1);
        elf_write("output", &target, &module, &code, 1);
        return;
    }
    if (kind == 'M') {
        /* One module that imports target modules only, as single-file compilation accepts. */
        module_parse_single("input.ccx", host_read("input.c"), &target, &module, NULL, NULL, 0, NULL);
    } else {
        const char *text = host_read("input.c");
        parser_init(&p, "input.ir", text);
        ir_parse(&module, &p);
        if (strcmp(module.target, target.name))
            return;
    }
    ir_prepare(&module, &target, kind == 'O' ? OPT_BASIC : OPT_NONE);
    compile(&code, &module, &target, 0, 1);
    elf_write("output", &target, &module, &code, 0);
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
    if (!size || size > 16384)
        return 0;
    if (data[0] != 'T' && data[0] != 'E' && data[0] != 'M' && data[0] != 'I' && data[0] != 'O' && data[0] != 'B')
        return 0;
    input = data + 1;
    input_size = size - 1;
    if (!setjmp(reject))
        exercise(data[0]);
    while (allocations != fixture_allocations)
        host_resize(allocations + 1, 0);
    return 0;
}
