#include "ccx.h"

#include <string.h>

static Target target;
static Module module;
static Code code;

static void load_target(const char *path)
{
    Parser p;
    char *source = host_read(path);
    parser_init(&p, path, source);
    target_parse(&target, &p);
    host_resize(source, 0);
}

static int safe_target_name(const char *id)
{
    const char *allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_";
    return *id && strspn(id, allowed) == strlen(id);
}

static void choose_target(const char *id, const char *path)
{
    char default_path[sizeof "targets/" + NAME_SIZE + sizeof ".target"];
    if (!path) {
        if (!id || !safe_target_name(id) || strlen(id) >= NAME_SIZE)
            fail((Location){0}, "expected a valid target ID or --target-file", id);
        strcpy(default_path, "targets/");
        strcat(default_path, id);
        strcat(default_path, ".target");
        path = default_path;
    }
    load_target(path);
    if (id && strcmp(id, target.name))
        fail((Location){path, 1, 1}, "target description does not match requested target", id);
}

int main(int argc, char **argv)
{
    const char *target_path = NULL, *target_id = NULL, *out = NULL, *input;
    const char *inputs[MAX_FUNCS], *mode = NULL;
    const char *includes[64];
    const char *format = "obj";
    Location loc = {0};
    Parser p;
    CSource c_source = {0};
    char *source;
    int arg, exe, emit_ir;
    unsigned count = 0, include_count = 0;

    if (argc >= 2 && !strcmp(argv[1], "build")) {
        const char *usage = "ccx build MANIFEST [--target-file=FILE] [--emit=obj|host-c] [-o OUTPUT]";
        BuildFormat build_format = BUILD_EXECUTABLE;
        if (argc < 3)
            fail(loc, "usage", usage);
        for (arg = 3; arg < argc; ++arg) {
            if (!target_path && !strncmp(argv[arg], "--target-file=", 14) && argv[arg][14])
                target_path = argv[arg] + 14;
            else if (build_format == BUILD_EXECUTABLE && !strcmp(argv[arg], "--emit=host-c"))
                build_format = BUILD_HOST_C;
            else if (build_format == BUILD_EXECUTABLE && !strcmp(argv[arg], "--emit=obj"))
                build_format = BUILD_OBJECT;
            else if (!out && !strcmp(argv[arg], "-o") && arg + 1 < argc)
                out = argv[++arg];
            else
                fail(loc, "usage", usage);
        }
        build_compiler(argv[2], out, target_path, &target, &module, &code, build_format);
        return 0;
    }
    if (argc == 4 && !strcmp(argv[1], "target") && !strcmp(argv[2], "check")) {
        load_target(argv[3]);
        return 0;
    }
    for (arg = 1; arg < argc; ++arg) {
        const char *option = argv[arg];
        if (!strncmp(option, "--input=", 8) && !mode) {
            mode = option + 8;
        } else if (!strncmp(option, "--target=", 9) && !target_id) {
            target_id = option + 9;
        } else if (!strncmp(option, "--target-file=", 14) && !target_path) {
            target_path = option + 14;
        } else if (!strncmp(option, "--emit=", 7)) {
            format = option + 7;
        } else if (!strncmp(option, "-I", 2)) {
            const char *directory = option + 2;
            if (!*directory && arg + 1 < argc)
                directory = argv[++arg];
            if (!*directory || include_count == sizeof includes / sizeof includes[0])
                fail(loc, "missing include directory or too many -I options", NULL);
            includes[include_count++] = directory;
        } else if (!strcmp(option, "-o") && !out && arg + 1 < argc) {
            out = argv[++arg];
        } else if (*option != '-' && count < MAX_FUNCS) {
            inputs[count++] = option;
        } else {
            fail(loc, "unsupported or duplicate argument", option);
        }
    }
    if (!count || !out)
        fail(loc, "usage",
             "ccx --input=c|ir|obj [--target=ID] [--target-file=FILE] --emit=ir|obj|exe|bin INPUT... -o OUTPUT");
    exe = !strcmp(format, "exe");
    emit_ir = !strcmp(format, "ir");
    if (!exe && !emit_ir && strcmp(format, "obj") && strcmp(format, "bin"))
        fail(loc, "unsupported output format", format);
    input = inputs[0];
    if (!mode) {
        size_t len = strlen(input);
        mode = "ir";
        if (len >= 2 && !strcmp(input + len - 2, ".o"))
            mode = "obj";
        else if (len >= 2 && !strcmp(input + len - 2, ".c"))
            mode = "c";
    }
    if (include_count && strcmp(mode, "c"))
        fail(loc, "-I is only supported for C input", NULL);
    if (!strcmp(mode, "obj")) {
        if (!exe)
            fail(loc, "object linking requires --emit=exe", NULL);
        choose_target(target_id, target_path);
        elf_link(&target, &module, &code, inputs, count);
        elf_write(out, &target, &module, &code, 1);
        ir_free_module(&module);
        code_reset(&code);
        return 0;
    }
    if ((strcmp(mode, "ir") && strcmp(mode, "c")) || count != 1)
        fail(loc, "compilation takes exactly one C or IR file", mode);
    if (!strcmp(mode, "c")) {
        choose_target(!target_id && !target_path ? "riscv64-linux-lp64" : target_id, target_path);
        c_preprocess(&c_source, input, includes, include_count, &target);
        c_parser_init(&p, input, &c_source);
        c_parse(&module, &target, &p);
    } else {
        source = host_read(input);
        parser_init(&p, input, source);
        ir_parse(&module, &p);
        host_resize(source, 0);
        if (target_id && strcmp(module.target, target_id))
            fail((Location){input, 1, 1}, "IR target does not match requested target", target_id);
        choose_target(module.target, target_path);
        if (module.layout && module.layout != target_layout(&target))
            fail((Location){input, 1, 1}, "IR data layout does not match target", module.target);
        module.layout = target_layout(&target);
    }
    ir_validate(&module);

    if (exe && (ir_function(&module, "_start") >= 0 || ir_global(&module, "_start") >= 0))
        fail((Location){input, 0, 0}, "symbol reserved by executable startup", "_start");

    if (emit_ir) {
        ir_write(out, &module);
    } else {
        compile(&code, &module, &target, exe, !strcmp(format, "obj"));
        if (!strcmp(format, "bin"))
            host_write(out, code.bytes, code.size, 0);
        else
            elf_write(out, &target, &module, &code, exe);
    }
    ir_free_module(&module);
    code_reset(&code);
    c_source_free(&c_source);
    return 0;
}
