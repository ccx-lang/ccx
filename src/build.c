#include "ccx.h"

#include <string.h>

enum { MAX_INCLUDES = 64, MAX_IMPORTS = 64, MAX_CONFIG_DEPTH = 32 };

typedef struct {
    const char *target, *output, *entry;
    const char *sources[MAX_FUNCS], *includes[MAX_INCLUDES];
    SourceModule *modules;
    unsigned source_count, include_count, module_count;
} Manifest;

static int horizontal_space(char ch)
{
    return ch == ' ' || ch == '\t' || ch == '\r';
}

static SourceModule *find_module(const Manifest *m, const char *id)
{
    unsigned i;
    for (i = 0; i < m->module_count; ++i)
        if (!strcmp(m->modules[i].name, id))
            return &m->modules[i];
    return NULL;
}

static int module_component_first(char ch)
{
    return ch == '_' || (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z');
}

static void read_module_name(Parser *p, char out[NAME_SIZE])
{
    size_t length = 0;
    for (;;) {
        char component[NAME_SIZE];
        size_t size;
        name(p, component);
        size = strlen(component);
        if (size + length >= NAME_SIZE)
            fail(p->loc, "module name exceeds length limit", component);
        strcpy(out + length, component);
        length += size;
        if (!take(p, "."))
            break;
        if (length + 1 >= NAME_SIZE)
            fail(p->loc, "module name exceeds length limit", out);
        out[length++] = '.';
        out[length] = 0;
    }
}

static void add_module(Manifest *m, char *value, Location loc)
{
    char *path = value;
    size_t length;
    SourceModule *unit;
    int first = 1;
    while (*path && !horizontal_space(*path)) {
        char ch = *path++;
        if (first ? !module_component_first(ch) :
                    !(module_component_first(ch) || (ch >= '0' && ch <= '9') || ch == '.'))
            fail(loc, "invalid manifest module name", value);
        first = ch == '.';
    }
    length = (size_t)(path - value);
    if (!length || first || length >= NAME_SIZE || !*path)
        fail(loc, "module directive requires a module name and source path", value);
    *path++ = 0;
    while (horizontal_space(*path))
        ++path;
    if (!*path)
        fail(loc, "missing module source path", value);
    if (!strncmp(value, "target.", 7))
        fail(loc, "module name reserved for target declarations", value);
    if (find_module(m, value))
        fail(loc, "duplicate module in manifest", value);
    if (m->module_count == MAX_FUNCS)
        fail(loc, "too many manifest modules", NULL);
    m->modules = host_resize(m->modules, (m->module_count + 1) * sizeof *m->modules);
    unit = &m->modules[m->module_count++];
    memset(unit, 0, sizeof *unit);
    strcpy(unit->name, value);
    unit->path = path;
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
            } else if (!strcmp(key, "entry")) {
                if (m->entry)
                    fail(loc, "duplicate manifest entry module", NULL);
                m->entry = value;
            } else if (!strcmp(key, "module")) {
                add_module(m, value, loc);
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
    if (!m->source_count && !m->module_count)
        fail((Location){path, 0, 0}, "manifest requires at least one source", NULL);
}

static int config_expression(Parser *p, const Target *target, unsigned depth);

static int config_predicate(Parser *p, const Target *target, unsigned depth)
{
    char key[NAME_SIZE];
    const char *property;
    Location loc = p->loc;
    int match, negate;
    if (depth == MAX_CONFIG_DEPTH)
        fail(loc, "module configuration nesting limit reached", NULL);
    if (take(p, "!"))
        return !config_predicate(p, target, depth + 1);
    if (take(p, "(")) {
        match = config_expression(p, target, depth + 1);
        expect(p, ")");
        return match;
    }
    expect(p, "target");
    expect(p, ".");
    name(p, key);
    if (!strcmp(key, "os"))
        property = target->os;
    else if (!strcmp(key, "arch"))
        property = target->arch;
    else if (!strcmp(key, "abi"))
        property = target->abi;
    else
        fail(loc, "unknown target configuration key", key);
    if (!*property)
        fail(loc, "target configuration key is unset", key);
    negate = take(p, "!=");
    if (!negate)
        expect(p, "==");
    if (strcmp(p->text, "\""))
        fail(p->loc, "configuration requires a string value", NULL);
    match = strlen(property) == p->token_size - 2 &&
            !memcmp(p->token_start + 1, property, p->token_size - 2);
    next(p);
    return match != negate;
}

static int config_and(Parser *p, const Target *target, unsigned depth)
{
    int value = config_predicate(p, target, depth);
    while (take(p, "&&")) {
        int operand = config_predicate(p, target, depth);
        value = value && operand;
    }
    return value;
}

static int config_expression(Parser *p, const Target *target, unsigned depth)
{
    int value = config_and(p, target, depth);
    while (take(p, "||")) {
        int operand = config_and(p, target, depth);
        value = value || operand;
    }
    return value;
}

static int import_config(Parser *p, const Target *target)
{
    Location loc = p->loc;
    const char *start = p->token_start - (loc.column - 1);
    int enabled;
    for (; start != p->token_start; ++start)
        if (!horizontal_space(*start))
            fail(loc, "module configuration must begin a line", NULL);
    expect(p, "#");
    if (!take(p, "config"))
        fail(p->loc, "unknown module directive, use import for module dependencies", p->text);
    expect(p, "[");
    enabled = config_expression(p, target, 0);
    if (p->loc.line != loc.line)
        fail(loc, "configuration must occupy one line", NULL);
    expect(p, "]");
    if (p->loc.line == loc.line)
        fail(loc, "configuration must occupy its own line", NULL);
    return enabled;
}

static void read_module(const Manifest *m, const Target *target, SourceModule *unit,
                        SourceModule *builtins)
{
    CSource source = {0};
    Parser *p = &unit->body;
    char id[NAME_SIZE];
    unit->text = host_read(unit->path);
    source.text = unit->text;
    c_parser_init(p, unit->path, &source);
    expect(p, "module");
    read_module_name(p, id);
    if (strcmp(unit->name, id))
        fail(p->loc, "module declaration does not match manifest", id);
    expect(p, ";");
    while (!strcmp(p->text, "import") || !strcmp(p->text, "#")) {
        SourceImport import;
        unsigned i;
        int enabled = strcmp(p->text, "#") || import_config(p, target);
        import.loc = p->loc;
        expect(p, "import");
        read_module_name(p, id);
        expect(p, "as");
        name(p, import.alias);
        expect(p, ";");
        if (!enabled)
            continue;
        import.module = find_module(m, id);
        if (!import.module && !strcmp(id, builtins[0].name))
            import.module = &builtins[0];
        if (!import.module && !strcmp(id, builtins[1].name) && !strcmp(target->os, "linux"))
            import.module = &builtins[1];
        if (!import.module)
            fail(import.loc, "unknown imported module", id);
        for (i = 0; i < unit->import_count; ++i)
            if (!strcmp(unit->imports[i].alias, import.alias))
                fail(import.loc, "duplicate import alias", import.alias);
        if (unit->import_count == MAX_IMPORTS)
            fail(import.loc, "too many module imports", unit->name);
        unit->imports = host_resize(unit->imports, (unit->import_count + 1) * sizeof *unit->imports);
        unit->imports[unit->import_count++] = import;
    }
}

typedef struct {
    const Manifest *manifest;
    const Target *target;
    SourceModule builtins[2];
    SourceModule *order[MAX_FUNCS];
    unsigned count;
} ModuleBuild;

static void visit_module(ModuleBuild *build, SourceModule *unit, Location loc)
{
    unsigned i;
    if (unit->visit == 2 || unit->kind != MODULE_SOURCE)
        return;
    if (unit->visit == 1)
        fail(loc, "module import cycle reaches", unit->name);
    unit->visit = 1;
    read_module(build->manifest, build->target, unit, build->builtins);
    for (i = 0; i < unit->import_count; ++i) {
        const SourceImport *import = &unit->imports[i];
        visit_module(build, import->module, import->loc);
    }
    unit->visit = 2;
    build->order[build->count++] = unit;
}

typedef struct {
    char *data;
    size_t size, capacity;
} HostText;

static void host_text(HostText *text, const char *bytes, size_t size)
{
    if (size > SIZE_MAX - text->size)
        fail((Location){0}, "host C output exceeds size limit", NULL);
    if (text->size + size > text->capacity) {
        size_t capacity = text->capacity <= SIZE_MAX / 2 ? 2 * text->capacity : text->capacity;
        if (capacity < text->size + size)
            capacity = text->size + size;
        text->data = host_resize(text->data, capacity);
        text->capacity = capacity;
    }
    memcpy(text->data + text->size, bytes, size);
    text->size += size;
}

static void host_decimal(HostText *text, unsigned value)
{
    char digits[16];
    unsigned size = 0;
    do {
        digits[size++] = (char)('0' + value % 10);
        value /= 10;
    } while (value);
    while (size)
        host_text(text, digits + --size, 1);
}

static void host_quoted(HostText *text, const char *path, Location loc)
{
    host_text(text, "\"", 1);
    for (; *path; ++path) {
        if (*path == '\n' || *path == '\r')
            fail(loc, "invalid path for host C output", NULL);
        if (*path == '\\' || *path == '"')
            host_text(text, "\\", 1);
        host_text(text, path, 1);
    }
    host_text(text, "\"\n", 2);
}

static const char *host_reference(HostText *text, const Target *target, const SourceModule *unit,
                                  const Parser *first, const char *start)
{
    Parser look = *first;
    const char *name, *end, *cursor;
    ModuleKind kind;
    unsigned i, index = 0;
    int value;
    for (i = 0; i < unit->import_count && strcmp(unit->imports[i].alias, first->text); ++i)
        continue;
    if (i == unit->import_count)
        return start;
    next(&look);
    if (!take(&look, "::"))
        return start;
    end = look.token_start + look.token_size;
    kind = unit->imports[i].module->kind;
    host_text(text, start, (size_t)(first->token_start - start));
    if (kind == MODULE_SOURCE) {
        for (cursor = first->token_start; cursor < look.token_start; ++cursor)
            host_text(text, *cursor == '\n' ? "\n" : " ", 1);
        host_text(text, look.token_start, look.token_size);
        return end;
    }
    while ((name = target_module_constant(target, kind, index++, &value))) {
        if (!strcmp(name, look.text)) {
            host_text(text, value < 0 ? "(-" : "(", value < 0 ? 2 : 1);
            host_decimal(text, value < 0 ? (unsigned)(-(int64_t)value) : (unsigned)value);
            host_text(text, ")", 1);
            for (cursor = first->token_start; cursor < end; ++cursor)
                if (*cursor == '\n')
                    host_text(text, "\n", 1);
            return end;
        }
    }
    fail(first->loc, "expected imported target constant in host C", look.text);
}

static void host_view(HostText *text, const SourceModule *unit, const Target *target,
                      const char *include)
{
    Parser first = unit->body;
    const char *start = first.token_start;
    unsigned line = first.loc.line, padding, braces = 0;
    if (include) {
        host_text(text, "#include ", sizeof "#include " - 1);
        host_quoted(text, include, first.loc);
    }
    for (padding = include ? 3 : 2; padding < line; ++padding)
        host_text(text, "\n", 1);
    host_text(text, "#line ", sizeof "#line " - 1);
    host_decimal(text, line);
    host_text(text, " ", 1);
    host_quoted(text, unit->path, first.loc);
    while (first.text[0]) {
        if (first.token_start < start) {
            next(&first);
            continue;
        }
        if (!strcmp(first.text, "::"))
            fail(first.loc, "host C output requires C linkage declarations in the module", NULL);
        if (!braces && !strcmp(first.text, "export")) {
            host_text(text, start, (size_t)(first.token_start - start));
            host_text(text, "      ", 6);
            start = first.token_start + first.token_size;
        } else if (take(&first, "extern")) {
            if (first.token_size == 3 && first.token_start[0] == '"' && first.token_start[1] == 'C') {
                host_text(text, start, (size_t)(first.token_start - start));
                host_text(text, "   ", 3);
                start = first.token_start + first.token_size;
            }
        } else {
            if (!strcmp(first.text, "{"))
                ++braces;
            else if (!strcmp(first.text, "}"))
                --braces;
            start = host_reference(text, target, unit, &first, start);
        }
        next(&first);
    }
    host_text(text, start, (size_t)(first.token_start - start));
    host_text(text, "\n", 1);
}

static void write_host_views(const ModuleBuild *build, const SourceModule *entry, const char *output)
{
    HostText text = {0};
    char *header = NULL;
    const char *include = NULL;
    unsigned i;
    if (build->count > 1) {
        HostText declarations = {0};
        const char suffix[] = ".deps.h";
        const char *slash;
        if (!entry)
            fail((Location){0}, "host C output requires an entry module for imported interfaces", NULL);
        for (i = 0; i < build->count; ++i) {
            const SourceModule *unit = build->order[i];
            if (unit == entry)
                continue;
            if (unit->defines_symbols)
                fail(unit->body.loc, "host C imports require declaration interfaces", unit->name);
            host_view(&declarations, unit, build->target, NULL);
        }
        header = host_resize(NULL, strlen(output) + sizeof suffix);
        strcpy(header, output);
        strcat(header, suffix);
        host_write(header, declarations.data, declarations.size, 0);
        host_resize(declarations.data, 0);
        slash = strrchr(header, '/');
        include = slash ? slash + 1 : header;
    }
    host_view(&text, build->order[build->count - 1], build->target, include);
    host_write(output, text.data, text.size, 0);
    host_resize(text.data, 0);
    host_resize(header, 0);
}

static void compile_modules(const Manifest *m, const Target *t, Module *ir, Code *code,
                            ElfImage *object, const char *host_output)
{
    SourceModule *entry = NULL;
    ModuleBuild build = {0};
    unsigned i;
    build.manifest = m;
    build.target = t;
    strcpy(build.builtins[0].name, "target.layout");
    build.builtins[0].kind = MODULE_TARGET_LAYOUT;
    strcpy(build.builtins[1].name, "target.linux");
    build.builtins[1].kind = MODULE_TARGET_LINUX;
    if (m->entry) {
        entry = find_module(m, m->entry);
        if (!entry)
            fail((Location){0}, "unknown entry module", m->entry);
        visit_module(&build, entry, (Location){entry->path, 1, 1});
    } else {
        SourceModule *sorted[MAX_FUNCS];
        for (i = 0; i < m->module_count; ++i) {
            SourceModule *unit = &m->modules[i];
            unsigned at = i;
            while (at && strcmp(sorted[at - 1]->name, unit->name) > 0) {
                sorted[at] = sorted[at - 1];
                --at;
            }
            sorted[at] = unit;
        }
        for (i = 0; i < m->module_count; ++i)
            visit_module(&build, sorted[i], (Location){sorted[i]->path, 1, 1});
    }
    c_parse_modules(ir, t, build.order, build.count, entry);
    ir_validate(ir);
    if (host_output) {
        write_host_views(&build, entry, host_output);
    } else {
        compile(code, ir, t, 0, 1);
        object->path = build.order[0]->path;
        object->bytes = elf_image(t, ir, code, 0, &object->size);
        code_reset(code);
    }
    ir_free_module(ir);
    for (i = 0; i < m->module_count; ++i) {
        host_resize(m->modules[i].text, 0);
        host_resize(m->modules[i].imports, 0);
    }
}

void build_compiler(const char *manifest, const char *output, const char *target_path,
                    Target *t, Module *m, Code *code, BuildFormat format)
{
    Manifest config = {0};
    ElfImage objects[MAX_FUNCS + 1];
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
    if (format != BUILD_EXECUTABLE) {
        ElfImage object;
        if (!config.module_count || config.source_count)
            fail((Location){manifest, 1, 1}, "object and host C output require a module-only manifest", NULL);
        compile_modules(&config, t, m, code, &object, format == BUILD_HOST_C ? output : NULL);
        if (format == BUILD_OBJECT) {
            host_write(output, object.bytes, object.size, 0);
            host_resize(object.bytes, 0);
        }
        host_resize(config.modules, 0);
        host_resize(text, 0);
        return;
    }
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

    if (config.module_count)
        compile_modules(&config, t, m, code, &objects[i++], NULL);
    else if (config.entry)
        fail((Location){manifest, 1, 1}, "entry requires a module source", config.entry);
    elf_link_images(t, m, code, objects, i);
    elf_write(output, t, m, code, 1);
    code_reset(code);
    ir_free_module(m);
    while (i)
        host_resize(objects[--i].bytes, 0);
    host_resize(config.modules, 0);
    host_resize(text, 0);
}
