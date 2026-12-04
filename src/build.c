#include "ccx.h"

#include <string.h>

enum { MAX_INCLUDES = 64 };

typedef struct {
    const char *target, *output;
    const char *sources[MAX_FUNCS], *includes[MAX_INCLUDES];
    unsigned source_count, include_count;
} Manifest;

static int horizontal_space(char ch)
{
    return ch == ' ' || ch == '\t' || ch == '\r';
}

static void read_manifest(Manifest *m, char *text, const char *path)
{
    Location loc = {path, 1, 1};
    while (*text) {
        char *key = text, *value, *end = strchr(text, '\n');
        if (end) {
            *end = 0;
            text = end + 1;
        } else {
            end = text + strlen(text);
            text = end;
        }
        while (horizontal_space(*key))
            ++key;
        if (*key && *key != '#') {
            value = key;
            while (*value && !horizontal_space(*value))
                ++value;
            if (!*value)
                fail(loc, "missing manifest directive value", key);
            *value++ = 0;
            while (horizontal_space(*value))
                ++value;
            while (end > value && horizontal_space(end[-1]))
                *--end = 0;
            if (!*value)
                fail(loc, "missing manifest directive value", key);
            if (!strcmp(key, "target")) {
                if (m->target)
                    fail(loc, "duplicate manifest target", NULL);
                m->target = value;
            } else if (!strcmp(key, "output")) {
                if (m->output)
                    fail(loc, "duplicate manifest output", NULL);
                m->output = value;
            } else if (!strcmp(key, "source")) {
                if (m->source_count == MAX_FUNCS)
                    fail(loc, "too many manifest sources", NULL);
                m->sources[m->source_count++] = value;
            } else if (!strcmp(key, "include")) {
                if (m->include_count == MAX_INCLUDES)
                    fail(loc, "too many manifest include directories", NULL);
                m->includes[m->include_count++] = value;
            } else {
                fail(loc, "unknown manifest directive", key);
            }
        }
        ++loc.line;
    }
    if (!m->source_count)
        fail((Location){path, 0, 0}, "manifest requires at least one source", NULL);
}

void build_compiler(const char *manifest, const char *output, const char *target_path,
                    Target *t, Module *m, Code *code)
{
    Manifest config = {0};
    ElfImage objects[MAX_FUNCS];
    Parser p;
    char *text = host_read(manifest), *description;
    unsigned i;

    read_manifest(&config, text, manifest);
    if (!output)
        output = config.output;
    if (!output || !*output)
        fail((Location){manifest, 0, 0}, "manifest requires an output path", NULL);

    if (!target_path)
        target_path = config.target;
    if (!target_path || !*target_path)
        fail((Location){manifest, 0, 0}, "manifest requires a target description", NULL);
    description = host_read(target_path);
    parser_init(&p, target_path, description);
    target_parse(t, &p);
    host_resize(description, 0);
    for (i = 0; i < config.source_count; ++i) {
        CSource source = {0};
        ElfImage *object = &objects[i];
        object->path = config.sources[i];
        c_preprocess(&source, object->path, config.includes, config.include_count, t);
        c_parser_init(&p, object->path, &source);
        c_parse(m, t, &p);
        ir_validate(m);
        compile(code, m, t, 0, 1);
        object->bytes = elf_image(t, m, code, 0, &object->size);
        code_reset(code);
        ir_free_module(m);
        c_source_free(&source);
    }

    elf_link_images(t, m, code, objects, config.source_count);
    elf_write(output, t, m, code, 1);
    code_reset(code);
    ir_free_module(m);
    for (i = 0; i < config.source_count; ++i)
        host_resize(objects[i].bytes, 0);
    host_resize(text, 0);
}
