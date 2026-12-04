#include "ccx.h"
#include <string.h>

long __ccx_syscall6(long a, long b, long c, long d, long e, long f, long number);

#ifdef __CCX_LINUX_X86_64
#define SYS_UNLINKAT 263
#else
#define SYS_UNLINKAT 35
#endif

static int check_allocation(void)
{
    unsigned char *bytes = host_resize(NULL, 16);
    if ((uintptr_t)bytes & 15)
        return 0;
    memset(bytes, 42, 16);
    bytes = host_resize(bytes, 8192);
    if (bytes[15] != 42)
        return 0;
    bytes[8191] = 99;
    bytes = host_resize(bytes, 8);
    if (bytes[7] != 42)
        return 0;
    return host_resize(bytes, 0) == NULL;
}

static int check_ir(void)
{
    const char *text = "ir 1\ntarget riscv64-linux-lp64\n"
                       "global @count data 4, 4 = {42};\n"
                       "func @main() -> i32 {\nentry:\n"
                       "%p = addr @count\n%v = load i32 %p\n"
                       "br done(%v)\ndone(%n: i32):\nret %n\n}\n";
    Module *module = host_resize(NULL, sizeof *module);
    Parser parser;
    int valid;
    memset(module, 0, sizeof *module);
    parser_init(&parser, "ir-bootstrap", text);
    ir_parse(module, &parser);
    ir_validate(module);
    valid = ir_function(module, "main") == 0 && ir_global(module, "count") == 0 &&
            ir_block(&module->functions[0], "done") == 1;
    ir_free_module(module);
    host_resize(module, 0);
    return valid;
}

static int check_stack_storage(void)
{
    unsigned char buffer[8192] = {0};
    buffer[4096] = 42;
    return !buffer[0] && buffer[4096] == 42 && !buffer[8191];
}

int main(int argc, char **argv)
{
    const char *contents = "#define BASE 40\n#define ADD(x, y) x + y\n"
                           "#ifdef BASE\nint answer = ADD(BASE, 2);\n#endif\n";
    CSource source = {0};
    char *path, *text;
    unsigned char *binary;
    Parser parser;
    size_t size;
    int valid;

    if (!check_allocation() || !check_ir() || !check_stack_storage() || argc < 1)
        return 1;
    path = host_resize(NULL, strlen(argv[0]) + sizeof ".runtime-input");
    strcpy(path, argv[0]);
    strcat(path, ".runtime-input");
    if (host_read_optional(path))
        return 2;
    host_write(path, contents, strlen(contents), 1);
    binary = host_read_binary(path, &size);
    text = host_read(path);
    valid = size == strlen(contents) && !memcmp(binary, contents, size) && !strcmp(text, contents);
    host_resize(binary, 0);
    host_resize(text, 0);
    c_preprocess(&source, path, NULL, 0, NULL);
    if (__ccx_syscall6(-100, (long)path, 0, 0, 0, 0, SYS_UNLINKAT))
        return 3;

    c_parser_init(&parser, path, &source);
    if (!valid || parser.loc.line != 4 || !take(&parser, "int") ||
        !take(&parser, "answer") || !take(&parser, "=") ||
        number(&parser) != 40 || !take(&parser, "+") ||
        number(&parser) != 2 || !take(&parser, ";") || parser.text[0])
        return 4;
    c_source_free(&source);
    host_resize(path, 0);
    return 42;
}
