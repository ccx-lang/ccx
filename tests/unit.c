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
    const char *call, *end;
    char *paired;
    const unsigned char forward[] = {0x97, 0x20, 0x10, 0x00, 0xe7, 0x80, 0x00, 0x80};
    const unsigned char backward[] = {0x97, 0xf0, 0xef, 0xff, 0xe7, 0x80, 0x00, 0x80};
    int64_t args[MAX_OPERANDS] = {10, 10, 1};
    Parser p;
    parser_init(&p, path, source);
    target_parse(&target, &p);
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
    call = strstr(source, "\nrule call ");
    CHECK(call);
    end = strchr(call + 1, '\n');
    CHECK(end);
    paired = host_resize(NULL, strlen(source) + 64);
    sprintf(paired, "%.*s\nrule call { auipc (1, $0); jalr (1, 1, $1); }%s", (int)(call - source), source, end);
    memset(&target, 0, sizeof target);
    parser_init(&p, path, paired);
    target_parse(&target, &p);
    code_patch_call(&code, &target, p.loc, 0, 0x101800);
    code_patch_call(&code, &target, p.loc, 0x101800, 0);
    CHECK(!memcmp(code.bytes, forward, sizeof forward));
    CHECK(!memcmp(code.bytes + 0x101800, backward, sizeof backward));
    host_resize(paired, 0);
    host_resize(source, 0);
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

static int has_operation(Kind kind, const char *name, size_t length)
{
    for (unsigned i = 0; i < module.count; ++i) {
        const Function *function = &module.functions[i];
        for (unsigned j = 0; j < function->operations; ++j) {
            const Operation *op = &function->op[j];
            if (op->kind == kind && strlen(op->name) == length && !strncmp(op->name, name, length))
                return 1;
        }
    }
    return 0;
}

static void ir_coverage(void)
{
    const char *fixture = "tests/ir_operations.ir";
    const char *const targets[] = {"targets/riscv64-linux-lp64.target", "targets/aarch64-linux-lp64.target",
                                  "targets/x86-64-linux-lp64.target"};
    const char *const casts[] = {"sext", "zext", "trunc", "ptrtoint", "inttoptr", "narrow.i8s",
                                 "narrow.i8u", "narrow.i16s", "narrow.i16u"};
    Parser p;
    char *source = host_read(fixture);
    unsigned seen = 0;
    parser_init(&p, fixture, source);
    ir_parse(&module, &p);
    ir_validate(&module);
    for (unsigned i = 0; i < module.count; ++i)
        for (unsigned j = 0; j < module.functions[i].operations; ++j)
            seen |= 1u << module.functions[i].op[j].kind;
    CHECK(seen == (1u << (PTRDIFF + 1)) - 1u);
    for (unsigned i = 0; i < sizeof casts / sizeof casts[0]; ++i)
        CHECK(has_operation(CAST, casts[i], strlen(casts[i])));
    for (unsigned i = 0; i < sizeof targets / sizeof targets[0]; ++i) {
        char *description = host_read(targets[i]);
        memset(&target, 0, sizeof target);
        parser_init(&p, targets[i], description);
        target_parse(&target, &p);
        for (unsigned j = 0; j < target.rule_count; ++j) {
            const char *name = target.rules[j].name;
            size_t length = strlen(name);
            if (length > 8 && (!strcmp(name + length - 8, ".i32.reg") || !strcmp(name + length - 8, ".i64.reg")) &&
                !has_operation(BINARY, name, length - 4)) {
                fprintf(stderr, "%s: missing binary IR test: %.*s\n", targets[i], (int)length - 4, name);
                exit(2);
            }
        }
        host_resize(description, 0);
    }
    ir_free_module(&module);
    host_resize(source, 0);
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
        {"lexer", lexer}, {"encoding", encoding}, {"data", data_layout}, {"ir", ir_model},
        {"ir-coverage", ir_coverage}, {"sha256", sha256}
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
