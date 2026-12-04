#include "ccx.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(condition) do { \
    if (!(condition)) { \
        fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #condition); \
        exit(2); \
    } \
} while (0)

static Target target;
static Module module;
static Code code;

static void lexer(void)
{
    Parser p;
    CSource c = {0};
    SourceLine lines[] = {{"included.h", 8}, {"main.c", 20}};
    char input[] = "/* x */ a->b += 2\nD::get != 0";
    parser_init(&p, "lexer", "# comment\n-9223372036854775808 9223372036854775807\n"
                             "0Xabcd 123 abc.def -> -9");
    CHECK(p.loc.line == 2 && p.loc.column == 1);
    CHECK(number(&p) == INT64_MIN);
    CHECK(number(&p) == INT64_MAX);
    CHECK(number(&p) == 0xabcd);
    CHECK(number(&p) == 123);
    CHECK(take(&p, "abc.def"));
    CHECK(take(&p, "->"));
    CHECK(number(&p) == -9);
    CHECK(!p.text[0]);

    c.text = input;
    c.lines = lines;
    c.line_count = 2;
    c_parser_init(&p, "main.c", &c);
    CHECK(!strcmp(p.loc.path, "included.h") && p.loc.line == 8);
    CHECK(take(&p, "a"));
    CHECK(take(&p, "->"));
    CHECK(take(&p, "b"));
    CHECK(take(&p, "+="));
    CHECK(number(&p) == 2);
    CHECK(!strcmp(p.loc.path, "main.c") && p.loc.line == 20);
    CHECK(take(&p, "D"));
    CHECK(take(&p, "::"));
    CHECK(take(&p, "get"));
    CHECK(take(&p, "!="));
    CHECK(number(&p) == 0);
}

static void encoding(void)
{
    const char *path = "targets/riscv64-linux-lp64.target";
    char *source = host_read(path);
    const Rule *rule;
    int64_t args[MAX_OPERANDS] = {10, 10, 1};
    Parser p;
    parser_init(&p, path, source);
    target_parse(&target, &p);
    host_resize(source, 0);
    CHECK(target_layout(&target) == 0x040808);
    rule = target_rule(&target, "add.wrap.i32.imm");
    CHECK(rule && target_word(&target, rule, args, p.loc) == UINT32_C(0x0015051b));
    args[2] = -2048;
    CHECK(target_fits(&target, rule, args));
    args[2] = -2049;
    CHECK(!target_fits(&target, rule, args));
    args[2] = 2047;
    CHECK(target_fits(&target, rule, args));
    args[2] = 2048;
    CHECK(!target_fits(&target, rule, args));
    CHECK(!target_rule(&target, "unknown"));
    rule = target_rule(&target, "jump");
    args[0] = -2;
    CHECK(target_fits(&target, rule, args));
    args[0] = 3;
    CHECK(!target_fits(&target, rule, args));
    args[0] = 2;
    CHECK(target_word(&target, rule, args, p.loc) == UINT32_C(0x0020006f));
}

static void data_layout(void)
{
    const unsigned char init[] = {42};
    Location loc = {"data", 1, 1};
    size_t i;
    CHECK(code_data(&code, DATA, loc, init, 1, 1) == 0);
    CHECK(code_data(&code, DATA, loc, init, 1, 8) == 8);
    CHECK(code.data[DATA].size == 9 && code.data[DATA].alignment == 8);
    CHECK(code.data[DATA].bytes[0] == 42 && code.data[DATA].bytes[8] == 42);
    for (i = 1; i < 8; ++i)
        CHECK(!code.data[DATA].bytes[i]);
    CHECK(code_data(&code, BSS, loc, NULL, 1, 1) == 0);
    CHECK(code_data(&code, BSS, loc, NULL, 17, 16) == 16);
    CHECK(code.data[BSS].size == 33 && code.data[BSS].bytes == NULL);
    host_resize(code.data[DATA].bytes, 0);
}

static void ir_model(void)
{
    static const char input[] =
        "ir 1\ntarget riscv64-linux-lp64\n"
        "global @counter data 4, 4 = {42};\n"
        "func @main() -> i32 {\nentry:\n  %p = addr @counter\n"
        "  %v = load i32 %p\n  br done(%v)\ndone(%answer: i32):\n  ret %answer\n}\n";
    Parser p;
    parser_init(&p, "ir", input);
    ir_parse(&module, &p);
    ir_validate(&module);
    CHECK(ir_function(&module, "main") == 0);
    CHECK(ir_global(&module, "counter") == 0);
    CHECK(ir_block(&module.functions[0], "done") == 1);
    CHECK(module.functions[0].block[1].argc == 1);
    CHECK(module.functions[0].def[ir_value(&module.functions[0], "p")].type == PTR);
    CHECK(module.globals[0].initial[0] == 42 && module.globals[0].initial[3] == 0);
    ir_free_module(&module);
}

static void sha256(void)
{
    const unsigned char expected[DIGEST_SIZE] = {
        0xba, 0x78, 0x16, 0xbf, 0x8f, 0x01, 0xcf, 0xea, 0x41, 0x41, 0x40, 0xde, 0x5d, 0xae, 0x22, 0x23,
        0xb0, 0x03, 0x61, 0xa3, 0x96, 0x17, 0x7a, 0x9c, 0xb4, 0x10, 0xff, 0x61, 0xf2, 0x00, 0x15, 0xad
    };
    unsigned char bytes[DIGEST_SIZE];
    Digest digest;
    digest_init(&digest);
    digest_update(&digest, "a", 1);
    digest_update(&digest, "bc", 2);
    digest_finish(&digest, bytes);
    CHECK(!memcmp(bytes, expected, sizeof bytes));
}

int main(int argc, char **argv)
{
    static const struct {
        const char *name;
        void (*run)(void);
    } cases[] = {
        {"lexer", lexer}, {"encoding", encoding}, {"data", data_layout}, {"ir", ir_model}, {"sha256", sha256}
    };
    unsigned i, ran = 0;
    for (i = 0; i < sizeof cases / sizeof cases[0]; ++i) {
        if (argc == 1 || (argc == 2 && !strcmp(argv[1], cases[i].name))) {
            cases[i].run();
            printf("PASS %s\n", cases[i].name);
            ran++;
        }
    }
    return ran ? 0 : 3;
}
