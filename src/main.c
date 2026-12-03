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

int main(int argc, char **argv)
{
    const char *target_path = NULL, *target_id = NULL, *out = NULL, *input = NULL;
    const char *format = "obj";
    Location loc = {0};
    Parser p;
    char default_path[sizeof "targets/" + NAME_SIZE + sizeof ".target"];
    char *source;
    int arg, exe;
    unsigned i;

    if (argc == 4 && !strcmp(argv[1], "target") && !strcmp(argv[2], "check")) {
        load_target(argv[3]);
        return 0;
    }
    for (arg = 1; arg < argc; ++arg) {
        const char *option = argv[arg];
        if (!strcmp(option, "--input=ir")) {
            continue;
        } else if (!strncmp(option, "--target=", 9) && !target_id) {
            target_id = option + 9;
        } else if (!strncmp(option, "--target-file=", 14) && !target_path) {
            target_path = option + 14;
        } else if (!strncmp(option, "--emit=", 7)) {
            format = option + 7;
        } else if (!strcmp(option, "-o") && !out && arg + 1 < argc) {
            out = argv[++arg];
        } else if (*option != '-' && !input) {
            input = option;
        } else {
            fail(loc, "unsupported or duplicate argument", option);
        }
    }
    if (!input || !out)
        fail(loc, "usage",
             "ccx --input=ir [--target=ID] [--target-file=FILE] --emit=obj|exe|bin INPUT -o OUTPUT");
    exe = !strcmp(format, "exe");
    if (!exe && strcmp(format, "obj") && strcmp(format, "bin"))
        fail(loc, "unsupported output format", format);
    source = host_read(input);
    parser_init(&p, input, source);
    ir_parse(&module, &p);
    host_resize(source, 0);

    if (target_id && strcmp(module.target, target_id))
        fail((Location){input, 1, 1}, "IR target does not match requested target", target_id);
    if (!target_path) {
        if (!safe_target_name(module.target))
            fail((Location){input, 1, 1}, "invalid target name", module.target);
        strcpy(default_path, "targets/");
        strcat(default_path, module.target);
        strcat(default_path, ".target");
        target_path = default_path;
    }
    load_target(target_path);
    if (strcmp(module.target, target.name))
        fail((Location){target_path, 1, 1}, "target description does not match IR", module.target);
    if (exe && ir_function(&module, "_start") >= 0)
        fail((Location){input, 0, 0}, "symbol reserved by executable startup", "_start");

    compile(&code, &module, &target, exe);
    if (!strcmp(format, "bin"))
        host_write(out, code.bytes, code.size, 0);
    else
        elf_write(out, &target, &module, &code, exe);
    for (i = 0; i < module.count; ++i)
        host_resize(module.functions[i].op, 0);
    return 0;
}
