#include "ccx.h"

#include <string.h>

enum { MAX_MACROS = 256, MAX_DEPTH = 64, MAX_EXPANSION = 4 * 1024 * 1024 };

typedef struct {
    char name[NAME_SIZE];
    char *body, *parameters;
    unsigned count;
    int function_like, expanding;
} Macro;

typedef struct {
    char *text;
    size_t size, capacity;
} Buffer;

typedef struct Input {
    const char *cursor;
    struct Input *next;
} Input;

typedef struct {
    Buffer raw, expanded;
} Argument;

typedef struct {
    CSource *out;
    const char *const *directories;
    unsigned directory_count;
    Buffer text;
    unsigned line_capacity;
    unsigned macros;
    Macro macro[MAX_MACROS];
} Preprocessor;

typedef struct {
    int parent, matched, saw_else;
} Conditional;

static int letter(char ch)
{
    return ch == '_' || (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z');
}

static int digit(char ch)
{
    return ch >= '0' && ch <= '9';
}

static const char *space(const char *s)
{
    while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\f' || *s == '\v')
        s++;
    return s;
}

static const char *word(const char *s)
{
    while (letter(*s) || digit(*s))
        s++;
    return s;
}

static const char *quoted(const char *s)
{
    char quote = *s++;
    while (*s && *s != quote) {
        if (*s == '\\' && s[1])
            s++;
        s++;
    }
    return *s ? s + 1 : s;
}

static void line_text(const char **input, char *line, unsigned *physical)
{
    const char *s = *input;
    while (*s && *s != '\n') {
        if (*s == '\\' && (s[1] == '\n' || (s[1] == '\r' && s[2] == '\n'))) {
            s += s[1] == '\n' ? 2 : 3;
            (*physical)++;
        } else {
            *line++ = *s++;
        }
    }
    if (*s == '\n') {
        s++;
        (*physical)++;
    }
    *line = 0;
    *input = s;
}

static void strip_comments(char *s, int *comment)
{
    while (*s) {
        if (*comment) {
            if (*s == '*' && s[1] == '/') {
                s[0] = s[1] = ' ';
                s += 2;
                *comment = 0;
            } else {
                *s++ = ' ';
            }
        } else if (*s == '"' || *s == '\'') {
            s += quoted(s) - s;
        } else if (*s == '/' && s[1] == '/') {
            *s = 0;
        } else if (*s == '/' && s[1] == '*') {
            s[0] = s[1] = ' ';
            s += 2;
            *comment = 1;
        } else {
            s++;
        }
    }
}

static void emit(Buffer *buffer, const char *data, size_t n, Location loc)
{
    if (!n)
        return;
    if (n > MAX_EXPANSION - buffer->size)
        fail(loc, "preprocessed source exceeds size limit", NULL);
    if (n > buffer->capacity - buffer->size) {
        size_t capacity = buffer->capacity ? buffer->capacity * 2 : 128;
        if (capacity > MAX_EXPANSION)
            capacity = MAX_EXPANSION;
        if (capacity < buffer->size + n)
            capacity = buffer->size + n;
        buffer->text = host_resize(buffer->text, capacity + 1);
        buffer->capacity = capacity;
    }
    memcpy(buffer->text + buffer->size, data, n);
    buffer->size += n;
    buffer->text[buffer->size] = 0;
}

static void end_line(Preprocessor *p, Location loc)
{
    CSource *out = p->out;
    emit(&p->text, "\n", 1, loc);
    if (out->line_count == p->line_capacity) {
        p->line_capacity = p->line_capacity ? p->line_capacity * 2 : 128;
        out->lines = host_resize(out->lines, p->line_capacity * sizeof *out->lines);
    }
    out->lines[out->line_count++] = (SourceLine){loc.path, loc.line};
}

static Macro *lookup(Preprocessor *p, const char *name, size_t size)
{
    unsigned i;
    for (i = 0; i < p->macros; ++i)
        if (strlen(p->macro[i].name) == size && !memcmp(p->macro[i].name, name, size))
            return &p->macro[i];
    return NULL;
}

static const char *token_end(const char *s)
{
    const char *end;
    if (!*s)
        return s;
    end = s + 1;
    if (letter(*s))
        return word(s);
    if (*s == '\'' || *s == '"')
        return quoted(s);
    if (digit(*s) || (*s == '.' && digit(*end))) {
        while (letter(*end) || digit(*end) || *end == '.' ||
               ((*end == '+' || *end == '-') && strchr("eEpP", end[-1])))
            end++;
        return end;
    }
    if ((*s == '<' || *s == '>') && *end == *s)
        return end + 1 + (end[1] == '=');
    if ((*end == '=' && strchr("=!<>+-*/%&|^", *s)) ||
        (*end == *s && strchr("+-&|#:", *s)) || (*s == '-' && *end == '>'))
        return end + 1;
    if (*s == '.' && *end == '.' && end[1] == '.')
        return end + 2;
    return end;
}

static int paste(const char *s)
{
    return s[0] == '#' && s[1] == '#';
}

static int parameter(const Macro *m, const char *name, size_t size)
{
    unsigned i;
    for (i = 0; i < m->count; ++i) {
        const char *param = m->parameters + i * NAME_SIZE;
        if (strlen(param) == size && !memcmp(param, name, size))
            return (int)i;
    }
    return -1;
}

static size_t trimmed(const char *text, size_t size)
{
    while (size && !*space(text + size - 1))
        size--;
    return size;
}

static Input *opening_paren(Input *part, const char **opening)
{
    for (; part; part = part->next) {
        const char *s = space(part->cursor);
        if (*s) {
            *opening = s;
            return *s == '(' ? part : NULL;
        }
    }
    return NULL;
}

static unsigned arguments(Input *input, const Macro *m, Argument args[MAX_ARGS], Location loc)
{
    unsigned count = 0, nesting = 0;
    while (input) {
        const char *s = input->cursor, *end;
        if (!*s) {
            input = input->next;
            if (input && args[count].raw.size)
                emit(&args[count].raw, " ", 1, loc);
            continue;
        }
        end = token_end(s);
        input->cursor = end;
        if (!nesting && (*s == ',' || *s == ')')) {
            if (*s == ')') {
                const char *raw = args[count].raw.text;
                return count || m->count || (raw && *space(raw)) ? count + 1 : 0;
            }
            if (++count == MAX_ARGS)
                fail(loc, "too many macro arguments", m->name);
            continue;
        }
        if (*s == '(')
            nesting++;
        else if (*s == ')')
            nesting--;
        emit(&args[count].raw, s, (size_t)(end - s), loc);
    }
    fail(loc, "unterminated macro invocation", m->name);
}

static void stringify(Buffer *out, const char *s, Location loc)
{
    emit(out, "\"", 1, loc);
    s = space(s);
    while (*s) {
        const char *end = token_end(s), *next = space(end);
        for (; s < end; ++s) {
            if (*s == '\\' || *s == '"')
                emit(out, "\\", 1, loc);
            emit(out, s, 1, loc);
        }
        if (next != end && *next)
            emit(out, " ", 1, loc);
        s = next;
    }
    emit(out, "\"", 1, loc);
}

static void expand(Preprocessor *p, Buffer *out, Input *input, Location loc, unsigned depth);

static const char *argument_text(Preprocessor *p, Argument *arg, int raw,
                                 Location loc, unsigned depth)
{
    const char *text = arg->raw.text ? arg->raw.text : "";
    if (raw)
        return text;
    if (!arg->expanded.text && *text) {
        Input input = {text, NULL};
        expand(p, &arg->expanded, &input, loc, depth + 1);
    }
    return arg->expanded.text ? arg->expanded.text : "";
}

static void append_operand(Buffer *out, const char *text, size_t len, int joining,
                           size_t *previous, Location loc)
{
    size_t start, last = *previous;
    const char *token = text;
    if (!len) {
        if (!joining)
            *previous = SIZE_MAX;
        return;
    }
    if (out->size && (!joining || last == SIZE_MAX))
        emit(out, " ", 1, loc);
    start = out->size;
    emit(out, text, len, loc);
    if (joining && last != SIZE_MAX) {
        size_t first_end = start + (size_t)(token_end(token) - token);
        if (token_end(out->text + last) != out->text + first_end)
            fail(loc, "macro paste does not form a preprocessing token", NULL);
        token = text + (first_end - start);
    } else {
        last = start;
    }
    while ((token = space(token)) < text + len) {
        last = start + (size_t)(token - text);
        token = token_end(token);
    }
    *previous = last;
}

static void replacement(Preprocessor *p, Buffer *out, const Macro *m, Argument *args,
                        Location loc, unsigned depth)
{
    const char *s = space(m->body);
    size_t previous = SIZE_MAX;
    int joining = 0;
    while (*s) {
        const char *end = token_end(s), *text = s, *next = space(end);
        size_t len = (size_t)(end - s);
        int index;
        Buffer quoted_arg = {0};
        if (paste(s)) {
            if (s == m->body || joining || !*next)
                fail(loc, "invalid macro paste operator", m->name);
            joining = 1;
            s = next;
            continue;
        }
        if (*s == '#' && m->function_like) {
            end = token_end(next);
            index = parameter(m, next, (size_t)(end - next));
            if (index < 0)
                fail(loc, "macro stringification requires a parameter", m->name);
            stringify(&quoted_arg, argument_text(p, &args[index], 1, loc, depth), loc);
            text = quoted_arg.text;
            len = quoted_arg.size;
            next = space(end);
        } else if (letter(*s) && (index = parameter(m, s, len)) >= 0) {
            text = space(argument_text(p, &args[index], joining || paste(next), loc, depth));
            len = trimmed(text, strlen(text));
        }
        append_operand(out, text, len, joining, &previous, loc);
        host_resize(quoted_arg.text, 0);
        joining = 0;
        s = next;
    }
}

static void expand_macro(Preprocessor *p, Buffer *out, Input *input, Macro *m,
                         Location loc, unsigned depth)
{
    Buffer body = {0};
    const char *text = m->body;
    Input part;
    if (m->function_like) {
        Argument args[MAX_ARGS] = {0};
        unsigned i, count = arguments(input, m, args, loc);
        if (count != m->count)
            fail(loc, "wrong number of macro arguments", m->name);
        replacement(p, &body, m, args, loc, depth);
        for (i = 0; i < count; ++i) {
            host_resize(args[i].raw.text, 0);
            host_resize(args[i].expanded.text, 0);
        }
        text = body.text ? body.text : "";
    } else if (strchr(text, '#')) {
        replacement(p, &body, m, NULL, loc, depth);
        text = body.text ? body.text : "";
    }

    part = (Input){text, input};
    m->expanding = 1;
    emit(out, " ", 1, loc);
    expand(p, out, &part, loc, depth + 1);
    emit(out, " ", 1, loc);
    m->expanding = 0;
    host_resize(body.text, 0);
}

static void expand(Preprocessor *p, Buffer *out, Input *input, Location loc, unsigned depth)
{
    if (depth == MAX_DEPTH)
        fail(loc, "preprocessor expansion is too deeply nested", NULL);
    while (*input->cursor) {
        const char *s = input->cursor, *end = token_end(s);
        Macro *m = letter(*s) ? lookup(p, s, (size_t)(end - s)) : NULL;
        input->cursor = end;
        if (m && !m->expanding) {
            const char *opening;
            Input *part = m->function_like ? opening_paren(input, &opening) : input;
            if (part) {
                if (m->function_like) {
                    Input *skip;
                    for (skip = input; skip != part; skip = skip->next)
                        skip->cursor += strlen(skip->cursor);
                    part->cursor = opening + 1;
                }
                expand_macro(p, out, input, m, loc, depth);
                continue;
            }
        }
        emit(out, s, (size_t)(end - s), loc);
    }
}

static char *copy(const char *text, size_t n)
{
    char *s = host_resize(NULL, n + 1);
    memcpy(s, text, n);
    s[n] = 0;
    return s;
}

static void define_macro(Preprocessor *p, const char *arg, Location loc)
{
    const char *end = word(arg), *body = space(end);
    size_t length = (size_t)(end - arg), size;
    char parameters[MAX_ARGS][NAME_SIZE];
    int function_like = *end == '(';
    unsigned count = 0;
    Macro *m;
    if (!letter(*arg) || length >= NAME_SIZE)
        fail(loc, "invalid macro name", arg);
    if (function_like) {
        body = space(end + 1);
        if (*body != ')') {
            for (;;) {
                const char *tail = word(body);
                size_t len = (size_t)(tail - body);
                unsigned i;
                if (!letter(*body) || len >= NAME_SIZE || count == MAX_ARGS)
                    fail(loc, "invalid macro parameter list", arg);
                memset(parameters[count], 0, NAME_SIZE);
                memcpy(parameters[count], body, len);
                for (i = 0; i < count; ++i)
                    if (!strcmp(parameters[i], parameters[count]))
                        fail(loc, "duplicate macro parameter", parameters[count]);
                count++;
                body = space(tail);
                if (*body != ',')
                    break;
                body = space(body + 1);
            }
        }
        if (*body != ')')
            fail(loc, "invalid macro parameter list", arg);
        body = space(body + 1);
    }
    size = trimmed(body, strlen(body));
    m = lookup(p, arg, length);
    if (m) {
        if (m->function_like != function_like || m->count != count ||
            (count && memcmp(m->parameters, parameters, count * NAME_SIZE)) ||
            strlen(m->body) != size || memcmp(m->body, body, size))
            fail(loc, "incompatible macro redefinition", arg);
        return;
    }
    if (p->macros == MAX_MACROS)
        fail(loc, "too many preprocessor macros", NULL);
    m = &p->macro[p->macros++];
    memcpy(m->name, arg, length);
    m->name[length] = 0;
    m->body = copy(body, size);
    m->parameters = count ? copy((const char *)&parameters, count * NAME_SIZE) : NULL;
    m->count = count;
    m->function_like = function_like;
    m->expanding = 0;
}

static Macro *macro_argument(Preprocessor *p, const char *arg, Location loc)
{
    const char *end = word(arg);
    if (!letter(*arg) || *space(end))
        fail(loc, "expected a macro name after directive", arg);
    return lookup(p, arg, (size_t)(end - arg));
}

static int simple_if(Preprocessor *p, const char *arg, Location loc)
{
    unsigned depth = 0;
    int negate = 0;
    for (;;) {
        const char *end;
        Macro *m;
        arg = space(arg);
        while (*arg == '!' && arg[1] != '=') {
            negate = !negate;
            arg = space(arg + 1);
        }
        if (arg[0] == '0' && !*space(arg + 1))
            return negate;
        if (arg[0] == '1' && !*space(arg + 1))
            return !negate;
        if (!letter(*arg))
            break;
        end = word(arg);
        if (end - arg == 7 && !memcmp(arg, "defined", 7)) {
            const char *name = space(end);
            int parens = *name == '(';
            if (parens)
                name = space(name + 1);
            end = word(name);
            if (letter(*name)) {
                const char *tail = space(end);
                if (parens && *tail == ')')
                    tail = space(tail + 1);
                else if (parens)
                    break;
                if (!*tail)
                    return (lookup(p, name, (size_t)(end - name)) != NULL) ^ negate;
            }
            break;
        }
        if (*space(end))
            break;
        m = lookup(p, arg, (size_t)(end - arg));
        if (!m || m->function_like)
            return negate;
        if (++depth == MAX_DEPTH)
            fail(loc, "cyclic macro in preprocessor condition", arg);
        arg = m->body;
    }
    fail(loc, "unsupported preprocessor condition", arg);
}

static void process_file(Preprocessor *p, const char *path, char *source, unsigned depth);

static int try_include(Preprocessor *p, const char *dir, size_t prefix, int insert_slash,
                       const char *name, size_t length, Location loc, unsigned depth)
{
    char *path, *source;
    if (prefix + (size_t)insert_slash + length > 4096)
        fail(loc, "include path exceeds length limit", NULL);
    path = host_resize(NULL, prefix + (size_t)insert_slash + length + 1);
    memcpy(path, dir, prefix);
    if (insert_slash)
        path[prefix++] = '/';
    memcpy(path + prefix, name, length);
    path[prefix + length] = 0;
    source = host_read_optional(path);
    if (!source) {
        host_resize(path, 0);
        return 0;
    }
    if (p->out->path_count == sizeof p->out->paths / sizeof p->out->paths[0])
        fail(loc, "too many included files", NULL);
    p->out->paths[p->out->path_count++] = path;
    process_file(p, path, source, depth + 1);
    return 1;
}

static void include_file(Preprocessor *p, const char *arg, Location loc, unsigned depth)
{
    const char *end, *slash;
    size_t length;
    unsigned i;
    int quoted_path = *arg == '"';
    if (!quoted_path && *arg != '<')
        fail(loc, "expected a quoted or angle-bracket include path", arg);
    end = strchr(arg + 1, quoted_path ? '"' : '>');
    if (!end || end == arg + 1 || *space(end + 1))
        fail(loc, "invalid include path", arg);
    length = (size_t)(end - arg - 1);
    if (arg[1] == '/') {
        if (try_include(p, "", 0, 0, arg + 1, length, loc, depth))
            return;
    } else {
        if (quoted_path) {
            size_t prefix;
            slash = strrchr(loc.path, '/');
            prefix = slash ? (size_t)(slash + 1 - loc.path) : 0;
            if (try_include(p, loc.path, prefix, 0, arg + 1, length, loc, depth))
                return;
        }
        for (i = 0; i < p->directory_count; ++i) {
            const char *dir = p->directories[i];
            size_t n = strlen(dir);
            if (try_include(p, dir, n, n && dir[n - 1] != '/', arg + 1, length, loc, depth))
                return;
        }
    }
    fail(loc, "include file not found", arg);
}

static int directive(Preprocessor *p, const char *line, Location loc, unsigned depth,
                     Conditional stack[MAX_DEPTH], unsigned *levels, int active)
{
    const char *id = space(line + 1), *end = word(id), *arg = space(end);
    char command[NAME_SIZE];
    size_t length = (size_t)(end - id);
    if (!length && !*id)
        return active;
    if (!length || length >= NAME_SIZE || !letter(*id))
        fail(loc, "invalid preprocessor directive", id);
    memcpy(command, id, length);
    command[length] = 0;
    if (!strcmp(command, "ifdef") || !strcmp(command, "ifndef") || !strcmp(command, "if")) {
        int yes = 0;
        if (*levels == MAX_DEPTH)
            fail(loc, "too many nested preprocessor conditionals", NULL);
        if (active) {
            if (!strcmp(command, "if"))
                yes = simple_if(p, arg, loc);
            else
                yes = (macro_argument(p, arg, loc) != NULL) ^ !strcmp(command, "ifndef");
        }
        stack[(*levels)++] = (Conditional){active, yes, 0};
        return active && yes;
    }
    if (!strcmp(command, "else") || !strcmp(command, "elif") || !strcmp(command, "endif")) {
        Conditional *top;
        int yes;
        if (!*levels)
            fail(loc, "unmatched preprocessor directive", command);
        top = &stack[*levels - 1];
        if (!strcmp(command, "endif")) {
            if (*arg)
                fail(loc, "unexpected tokens after #endif", arg);
            (*levels)--;
            return top->parent;
        }
        if (top->saw_else)
            fail(loc, "conditional directive after #else", command);
        if (!strcmp(command, "else")) {
            if (*arg)
                fail(loc, "unexpected tokens after #else", arg);
            top->saw_else = 1;
        }
        yes = top->parent && !top->matched && (top->saw_else || simple_if(p, arg, loc));
        top->matched |= yes;
        return yes;
    }
    if (!active)
        return 0;
    if (!strcmp(command, "include")) {
        include_file(p, arg, loc, depth);
    } else if (!strcmp(command, "define")) {
        define_macro(p, arg, loc);
    } else if (!strcmp(command, "undef")) {
        Macro *m = macro_argument(p, arg, loc);
        if (m) {
            host_resize(m->body, 0);
            host_resize(m->parameters, 0);
            *m = p->macro[--p->macros];
        }
    } else if (!strcmp(command, "error")) {
        fail(loc, "preprocessor #error", arg);
    } else {
        fail(loc, "unsupported preprocessor directive", command);
    }
    return active;
}

static void process_file(Preprocessor *p, const char *path, char *source, unsigned depth)
{
    char *line;
    const char *s;
    unsigned physical = 1, levels = 0;
    int active = 1, comment = 0;
    Conditional stack[MAX_DEPTH];
    if (depth == MAX_DEPTH)
        fail((Location){path, 0, 0}, "include nesting limit reached", NULL);
    s = source;
    line = host_resize(NULL, strlen(source) + 1);
    while (*s) {
        Location loc = {path, physical, 1};
        const char *first;
        line_text(&s, line, &physical);
        strip_comments(line, &comment);
        first = space(line);
        if (*first == '#') {
            active = directive(p, first, loc, depth, stack, &levels, active);
        } else if (active) {
            Input input_line = {line, NULL};
            expand(p, &p->text, &input_line, loc, 0);
            end_line(p, loc);
        }
    }
    if (levels || comment)
        fail((Location){path, physical, 1}, levels ? "unterminated preprocessor conditional" :
                                                    "unterminated block comment", NULL);
    host_resize(line, 0);
    host_resize(source, 0);
}

void c_preprocess(CSource *s, const char *path, const char *const *directories, unsigned count,
                  const Target *target)
{
    unsigned i;
    Preprocessor *p = host_resize(NULL, sizeof *p);
    memset(p, 0, sizeof *p);
    p->out = s;
    p->directories = directories;
    p->directory_count = count;
    if (target) {
        for (i = 0; i < target->define_count; ++i) {
            char definition[2 * NAME_SIZE];
            strcpy(definition, target->define_names[i]);
            strcat(definition, " ");
            strcat(definition, target->define_values[i]);
            define_macro(p, definition, (Location){path, 0, 0});
        }
    }
    process_file(p, path, host_read(path), 0);
    s->text = p->text.text ? p->text.text : copy("", 0);
    for (i = 0; i < p->macros; ++i) {
        host_resize(p->macro[i].body, 0);
        host_resize(p->macro[i].parameters, 0);
    }
    host_resize(p, 0);
}

void c_source_free(CSource *s)
{
    unsigned i;
    for (i = 0; i < s->path_count; ++i)
        host_resize(s->paths[i], 0);
    host_resize(s->lines, 0);
    host_resize(s->text, 0);
}
