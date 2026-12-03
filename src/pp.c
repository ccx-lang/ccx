#include "ccx.h"

#include <string.h>

enum { MAX_MACROS = 256, MAX_DEPTH = 64, MAX_EXPANSION = 4 * 1024 * 1024 };

typedef struct {
    char name[NAME_SIZE];
    char *body;
    int expanding;
} Macro;

typedef struct {
    CSource *out;
    const char *const *directories;
    unsigned directory_count;
    size_t used, capacity;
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

static void emit(Preprocessor *p, const char *data, size_t n, Location loc)
{
    if (n > MAX_EXPANSION - p->used)
        fail(loc, "preprocessed source exceeds size limit", NULL);
    if (n > p->capacity - p->used) {
        size_t capacity = p->capacity ? p->capacity * 2 : 1024;
        if (capacity > MAX_EXPANSION)
            capacity = MAX_EXPANSION;
        if (capacity < p->used + n)
            capacity = p->used + n;
        p->out->text = host_resize(p->out->text, capacity + 1);
        p->capacity = capacity;
    }
    memcpy(p->out->text + p->used, data, n);
    p->used += n;
    p->out->text[p->used] = 0;
}

static void end_line(Preprocessor *p, Location loc)
{
    CSource *out = p->out;
    emit(p, "\n", 1, loc);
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

static void expand(Preprocessor *p, const char *s, Location loc, unsigned depth)
{
    if (depth == MAX_DEPTH)
        fail(loc, "preprocessor expansion is too deeply nested", NULL);
    while (*s) {
        const char *end = s + 1;
        if (letter(*s)) {
            Macro *m;
            end = word(s);
            m = lookup(p, s, (size_t)(end - s));
            if (m && !m->expanding) {
                m->expanding = 1;
                emit(p, " ", 1, loc);
                expand(p, m->body, loc, depth + 1);
                emit(p, " ", 1, loc);
                m->expanding = 0;
                s = end;
                continue;
            }
        } else if (*s == '\'' || *s == '"') {
            end = quoted(s);
        } else if (digit(*s) || (*s == '.' && digit(s[1]))) {
            while (letter(*end) || digit(*end) || *end == '.' ||
                   ((*end == '+' || *end == '-') && strchr("eEpP", end[-1])))
                end++;
        }
        emit(p, s, (size_t)(end - s), loc);
        s = end;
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
    const char *end = word(arg), *body = space(end), *tail = body + strlen(body);
    size_t length = (size_t)(end - arg);
    Macro *m;
    if (!letter(*arg) || length >= NAME_SIZE)
        fail(loc, "invalid macro name", arg);
    if (*end == '(')
        fail(loc, "function-like macros are not supported yet", arg);
    while (tail > body && !*space(tail - 1))
        tail--;
    m = lookup(p, arg, length);
    if (m) {
        if (strlen(m->body) != (size_t)(tail - body) || memcmp(m->body, body, (size_t)(tail - body)))
            fail(loc, "incompatible macro redefinition", arg);
        return;
    }
    if (p->macros == MAX_MACROS)
        fail(loc, "too many preprocessor macros", NULL);
    m = &p->macro[p->macros++];
    memcpy(m->name, arg, length);
    m->name[length] = 0;
    m->body = copy(body, (size_t)(tail - body));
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
        if (!m)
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
            expand(p, line, loc, 0);
            end_line(p, loc);
        }
    }
    if (levels || comment)
        fail((Location){path, physical, 1}, levels ? "unterminated preprocessor conditional" :
                                                    "unterminated block comment", NULL);
    host_resize(line, 0);
    host_resize(source, 0);
}

void c_preprocess(CSource *s, const char *path, const char *const *directories, unsigned count)
{
    unsigned i;
    Preprocessor *p = host_resize(NULL, sizeof *p);
    memset(p, 0, sizeof *p);
    p->out = s;
    p->directories = directories;
    p->directory_count = count;
    process_file(p, path, host_read(path), 0);
    if (!s->text)
        s->text = copy("", 0);
    for (i = 0; i < p->macros; ++i)
        host_resize(p->macro[i].body, 0);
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
