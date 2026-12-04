#include "ccx.h"

#include <string.h>

enum { MAX_MACROS = 256, MAX_DEPTH = 64, MAX_EXPANSION = 4 * 1024 * 1024 };

typedef struct {
    char name[NAME_SIZE];
    char *body, *parameters;
    unsigned count;
    int function_like, variadic, expanding;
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
    Input input;
    unsigned number;
} SourceInput;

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
    int signed_char;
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
        if (!nesting && (*s == ')' || (*s == ',' && !(m->variadic && count + 1 == m->count)))) {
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
    int function_like = *end == '(', variadic = 0;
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
                if (count == MAX_ARGS)
                    fail(loc, "invalid macro parameter list", arg);
                memset(parameters[count], 0, NAME_SIZE);
                if (!strncmp(body, "...", 3)) {
                    strcpy(parameters[count++], "__VA_ARGS__");
                    body = space(body + 3);
                    variadic = 1;
                    break;
                }
                if (!letter(*body) || len >= NAME_SIZE)
                    fail(loc, "invalid macro parameter list", arg);
                memcpy(parameters[count], body, len);
                if (!strcmp(parameters[count], "__VA_ARGS__"))
                    fail(loc, "reserved variadic macro parameter", parameters[count]);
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
        if (m->function_like != function_like || m->variadic != variadic || m->count != count ||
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
    m->variadic = variadic;
    m->expanding = 0;
}

static Macro *macro_argument(Preprocessor *p, const char *arg, Location loc)
{
    const char *end = word(arg);
    if (!letter(*arg) || *space(end))
        fail(loc, "expected a macro name after directive", arg);
    return lookup(p, arg, (size_t)(end - arg));
}

typedef struct {
    uint64_t bits;
    int unsigned_value;
} ConditionValue;

static void expand_defined(Preprocessor *p, Buffer *out, const char *s, Location loc)
{
    while (*s) {
        const char *end = token_end(s);
        if (end - s == 7 && !memcmp(s, "defined", 7)) {
            const char *name = space(end);
            int parens = *name == '(';
            int exists;
            if (parens)
                name = space(name + 1);
            if (!letter(*name))
                fail(loc, "defined requires a macro identifier", NULL);
            end = word(name);
            exists = lookup(p, name, (size_t)(end - name)) != NULL;
            if (parens) {
                end = space(end);
                if (*end++ != ')')
                    fail(loc, "expected ')' after defined operand", NULL);
            }
            emit(out, exists ? " 1 " : " 0 ", 3, loc);
        } else {
            emit(out, s, (size_t)(end - s), loc);
        }
        s = end;
    }
}

static int condition_precedence(const char *op)
{
    if (!strcmp(op, "||")) return 1;
    if (!strcmp(op, "&&")) return 2;
    if (!strcmp(op, "|")) return 3;
    if (!strcmp(op, "^")) return 4;
    if (!strcmp(op, "&")) return 5;
    if (!strcmp(op, "==") || !strcmp(op, "!=")) return 6;
    if (!strcmp(op, "<") || !strcmp(op, ">") || !strcmp(op, "<=") || !strcmp(op, ">="))
        return 7;
    if (!strcmp(op, "<<") || !strcmp(op, ">>")) return 8;
    if (!strcmp(op, "+") || !strcmp(op, "-")) return 9;
    if (!strcmp(op, "*") || !strcmp(op, "/") || !strcmp(op, "%")) return 10;
    return 0;
}

static int64_t condition_signed(uint64_t bits)
{
    return bits <= INT64_MAX ? (int64_t)bits : -1 - (int64_t)(UINT64_MAX - bits);
}

static uint64_t condition_math(char op, uint64_t a, uint64_t b, int uns, Location loc)
{
    const uint64_t sign = UINT64_C(1) << 63;
    if (op == '+') {
        uint64_t sum = a + b;
        if (!uns && !((a ^ b) & sign) && ((a ^ sum) & sign))
            fail(loc, "signed overflow in preprocessor condition", NULL);
        return sum;
    }
    if (op == '-') {
        uint64_t difference = a - b;
        if (!uns && ((a ^ b) & sign) && ((a ^ difference) & sign))
            fail(loc, "signed overflow in preprocessor condition", NULL);
        return difference;
    }
    if (op == '*') {
        if (!uns) {
            uint64_t magnitude_a = a & sign ? UINT64_C(0) - a : a;
            uint64_t magnitude_b = b & sign ? UINT64_C(0) - b : b;
            uint64_t max = (a ^ b) & sign ? sign : sign - 1;
            if (magnitude_b && magnitude_a > max / magnitude_b)
                fail(loc, "signed overflow in preprocessor condition", NULL);
        }
        return a * b;
    }
    if (!b)
        fail(loc, "division by zero in preprocessor condition", NULL);
    if (uns)
        return op == '/' ? a / b : a % b;
    if (a == sign && b == UINT64_MAX)
        fail(loc, "signed overflow in preprocessor condition", NULL);
    return op == '/' ? (uint64_t)(condition_signed(a) / condition_signed(b)) :
                       (uint64_t)(condition_signed(a) % condition_signed(b));
}

static uint64_t condition_shift(char op, uint64_t a, uint64_t b, int uns, Location loc)
{
    if (b >= 64)
        fail(loc, "invalid shift count in preprocessor condition", NULL);
    if (op == '<') {
        if (!uns && a > ((uint64_t)INT64_MAX >> b))
            fail(loc, "invalid signed shift in preprocessor condition", NULL);
        return a << b;
    }
    if (!uns && b && a > INT64_MAX)
        return (a >> b) | (UINT64_MAX << (64 - b));
    return a >> b;
}

static ConditionValue condition_binary(ConditionValue left, ConditionValue right, int binding,
                                       const char *op, int evaluate, Location loc)
{
    uint64_t a = left.bits, b = right.bits;
    int uns = left.unsigned_value || right.unsigned_value;
    ConditionValue result = {0, binding == 8 ? left.unsigned_value : uns};
    if (binding <= 2 || binding == 6 || binding == 7)
        result.unsigned_value = 0;
    if (!evaluate)
        return result;
    switch (binding) {
    case 1: result.bits = a || b; break;
    case 2: result.bits = a && b; break;
    case 3: result.bits = a | b; break;
    case 4: result.bits = a ^ b; break;
    case 5: result.bits = a & b; break;
    case 6: result.bits = *op == '=' ? a == b : a != b; break;
    case 7: {
        int less, greater;
        if (uns) {
            less = a < b;
            greater = a > b;
        } else {
            less = condition_signed(a) < condition_signed(b);
            greater = condition_signed(a) > condition_signed(b);
        }
        result.bits = *op == '<' ? less : greater;
        if (op[1] == '=' && a == b)
            result.bits = 1;
        break;
    }
    case 8:
        result.bits = condition_shift(*op, a, b, left.unsigned_value, loc);
        break;
    default:
        result.bits = condition_math(*op, a, b, uns, loc);
        break;
    }
    return result;
}

static ConditionValue condition_expression(Parser *p, int signed_char, int evaluate, unsigned depth);

static ConditionValue condition_unary(Parser *p, int signed_char, int evaluate, unsigned depth)
{
    Location loc = p->loc;
    ConditionValue result = {0};
    if (depth == MAX_DEPTH)
        fail(loc, "preprocessor condition is too deeply nested", NULL);
    if (take(p, "(")) {
        result = condition_expression(p, signed_char, evaluate, depth + 1);
        expect(p, ")");
    } else if (p->text[0] && strchr("!+-~", p->text[0]) && !p->text[1]) {
        char op = p->text[0];
        next(p);
        result = condition_unary(p, signed_char, evaluate, depth + 1);
        if (op == '!') {
            result.bits = !result.bits;
            result.unsigned_value = 0;
        } else if (op == '~') {
            result.bits = ~result.bits;
        } else if (op == '-' && evaluate) {
            result.bits = condition_math('-', 0, result.bits, result.unsigned_value, loc);
        }
    } else if (p->text[0] == '\'') {
        result.bits = (uint64_t)c_character_constant(p, signed_char);
    } else if (digit(p->text[0])) {
        result.bits = preprocessor_number(p, &result.unsigned_value);
    } else if (letter(p->text[0])) {
        next(p);
    } else {
        fail(loc, "expected a preprocessor condition operand", p->text);
    }
    return result;
}

static ConditionValue condition_chain(Parser *p, int signed_char, int evaluate,
                                      unsigned depth, int minimum)
{
    ConditionValue left = condition_unary(p, signed_char, evaluate, depth);
    int binding;
    while ((binding = condition_precedence(p->text)) >= minimum) {
        ConditionValue right;
        Location loc = p->loc;
        char op[3];
        int take_right = evaluate;
        strcpy(op, p->text);
        if ((binding == 1 && left.bits) || (binding == 2 && !left.bits))
            take_right = 0;
        next(p);
        right = condition_chain(p, signed_char, take_right, depth + 1, binding + 1);
        left = condition_binary(left, right, binding, op, evaluate, loc);
    }
    return left;
}

static ConditionValue condition_expression(Parser *p, int signed_char, int evaluate, unsigned depth)
{
    ConditionValue result = condition_chain(p, signed_char, evaluate, depth, 1);
    if (take(p, "?")) {
        ConditionValue yes = condition_expression(p, signed_char, evaluate && result.bits != 0, depth + 1);
        ConditionValue no;
        expect(p, ":");
        no = condition_expression(p, signed_char, evaluate && !result.bits, depth + 1);
        result.bits = result.bits ? yes.bits : no.bits;
        result.unsigned_value = yes.unsigned_value || no.unsigned_value;
    }
    return result;
}

static int evaluate_if(Preprocessor *p, const char *arg, Location loc)
{
    Buffer prepared = {0}, expanded = {0};
    SourceLine line = {loc.path, loc.line};
    CSource source = {0};
    Input input;
    Parser parser;
    ConditionValue result;
    expand_defined(p, &prepared, arg, loc);
    input = (Input){prepared.text ? prepared.text : "", NULL};
    expand(p, &expanded, &input, loc, 0);
    source.text = expanded.text ? expanded.text : (char *)"";
    source.lines = &line;
    source.line_count = 1;
    c_parser_init(&parser, loc.path, &source);
    result = condition_expression(&parser, p->signed_char, 1, 0);
    expect(&parser, "");
    host_resize(expanded.text, 0);
    host_resize(prepared.text, 0);
    return result.bits != 0;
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
                yes = evaluate_if(p, arg, loc);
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
        yes = top->parent && !top->matched && (top->saw_else || evaluate_if(p, arg, loc));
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

static void expand_lines(Preprocessor *p, const char *path, SourceInput *lines, unsigned count)
{
    unsigned i;
    for (i = 0; i + 1 < count; ++i)
        lines[i].input.next = &lines[i + 1].input;
    for (i = 0; i < count; ++i) {
        Location loc = {path, lines[i].number, 1};
        expand(p, &p->text, &lines[i].input, loc, 0);
        end_line(p, loc);
    }
}

static void process_file(Preprocessor *p, const char *path, char *source, unsigned depth)
{
    char *text, *line;
    const char *s = source;
    SourceInput *lines = NULL;
    unsigned physical = 1, levels = 0, count = 0, capacity = 0;
    int active = 1, comment = 0;
    Conditional stack[MAX_DEPTH];
    if (depth == MAX_DEPTH)
        fail((Location){path, 0, 0}, "include nesting limit reached", NULL);
    text = host_resize(NULL, strlen(source) + 1);
    line = text;
    while (*s) {
        Location loc = {path, physical, 1};
        const char *first;
        line_text(&s, line, &physical);
        strip_comments(line, &comment);
        first = space(line);
        if (*first == '#') {
            expand_lines(p, path, lines, count);
            active = directive(p, first, loc, depth, stack, &levels, active);
            count = 0;
            line = text;
        } else if (active) {
            if (count == capacity) {
                capacity = capacity ? capacity * 2 : 128;
                lines = host_resize(lines, capacity * sizeof *lines);
            }
            lines[count++] = (SourceInput){{line, NULL}, loc.line};
            line += strlen(line) + 1;
        }
    }
    expand_lines(p, path, lines, count);
    if (levels || comment)
        fail((Location){path, physical, 1}, levels ? "unterminated preprocessor conditional" :
                                                    "unterminated block comment", NULL);
    host_resize(lines, 0);
    host_resize(text, 0);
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
        p->signed_char = (int)target->char_signed;
        if (!target->char_signed)
            define_macro(p, "__CHAR_UNSIGNED__ 1", (Location){path, 0, 0});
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
