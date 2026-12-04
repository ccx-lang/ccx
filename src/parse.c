#include "ccx.h"

#include <string.h>

static int letter(char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_';
}

static int digit(char c)
{
    return c >= '0' && c <= '9';
}

static void advance(Parser *p)
{
    if (*p->cursor++ == '\n') {
        p->line++;
        p->column = 1;
    } else {
        p->column++;
    }
}

void next(Parser *p)
{
    const char *start;
    size_t size;
    for (;;) {
        char c = *p->cursor;
        if ((!p->c_mode && c == '#') || (c == '/' && p->cursor[1] == '/')) {
            while (*p->cursor && *p->cursor != '\n')
                advance(p);
        } else if (p->c_mode && c == '/' && p->cursor[1] == '*') {
            Location loc = {p->loc.path, p->line, p->column};
            advance(p);
            advance(p);
            while (*p->cursor && (*p->cursor != '*' || p->cursor[1] != '/'))
                advance(p);
            if (!*p->cursor)
                fail(loc, "unterminated comment", NULL);
            advance(p);
            advance(p);
        } else if (c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == '\v' || c == '\f') {
            advance(p);
        } else {
            break;
        }
    }
    p->loc.line = p->line;
    p->loc.path = p->path;
    if (p->source_lines && p->line <= p->source_line_count) {
        SourceLine orig = p->source_lines[p->line - 1];
        p->loc.path = orig.path;
        p->loc.line = orig.line;
    } else if (p->source_line_count && p->line == p->source_line_count + 1) {
        SourceLine prev = p->source_lines[p->line - 2];
        p->loc.path = prev.path;
        p->loc.line = prev.line + 1;
    }
    p->loc.column = p->column;
    start = p->cursor;
    p->token_start = start;
    p->token_size = 0;
    if (!*start) {
        p->text[0] = '\0';
        return;
    }
    advance(p);
    if (p->c_mode && (*start == '\'' || *start == '"')) {
        while (*p->cursor != *start) {
            if (!*p->cursor || *p->cursor == '\n' || *p->cursor == '\r')
                fail(p->loc, "unterminated quoted literal", NULL);
            if (*p->cursor == '\\' && p->cursor[1])
                advance(p);
            advance(p);
        }
        advance(p);
    } else if ((*start == '-' && *p->cursor == '>') ||
        (p->c_mode && ((*start == ':' && *p->cursor == ':') ||
        (*p->cursor == '=' && strchr("=!<>+-*/%&^|", *start)) ||
        ((*start == '<' || *start == '>') && *p->cursor == *start) ||
        ((*start == '&' || *start == '|' || *start == '+' || *start == '-') &&
         *p->cursor == *start)))) {
        advance(p);
        if (p->c_mode && (*start == '<' || *start == '>') &&
            start[1] == *start && *p->cursor == '=')
            advance(p);
    } else if (letter(*start) || digit(*start) ||
               (!p->c_mode && *start == '-' && digit(*p->cursor))) {
        while (letter(*p->cursor) || digit(*p->cursor) ||
               (!p->c_mode && (*p->cursor == '.' ||
                (*p->cursor == '-' && p->cursor[1] != '>'))))
            advance(p);
    }
    size = (size_t)(p->cursor - start);
    p->token_size = size;
    if (p->c_mode && *start == '"') {
        p->text[0] = '"';
        p->text[1] = 0;
        return;
    }
    if (size >= sizeof p->text)
        fail(p->loc, "token exceeds length limit", NULL);
    memcpy(p->text, start, size);
    p->text[size] = '\0';
}

static void init(Parser *p, const char *path, const char *source, const CSource *mapped)
{
    p->loc.path = path;
    p->path = path;
    p->source_lines = mapped ? mapped->lines : NULL;
    p->source_line_count = mapped ? mapped->line_count : 0;
    p->cursor = source;
    p->line = 1;
    p->column = 1;
    p->c_mode = mapped != NULL;
    next(p);
}

void parser_init(Parser *p, const char *path, const char *source)
{
    init(p, path, source, NULL);
}

void c_parser_init(Parser *p, const char *path, const CSource *source)
{
    init(p, path, source->text, source);
}

int take(Parser *p, const char *text)
{
    if (strcmp(p->text, text))
        return 0;
    next(p);
    return 1;
}

void expect(Parser *p, const char *text)
{
    if (!take(p, text))
        fail(p->loc, "expected token", text);
}

void name(Parser *p, char out[NAME_SIZE])
{
    if (!letter(p->text[0]))
        fail(p->loc, "expected identifier", p->text);
    strcpy(out, p->text);
    next(p);
}

static uint64_t digits(const char *s, unsigned base, uint64_t max, const Parser *p)
{
    uint64_t value = 0;
    if (!*s)
        fail(p->loc, "expected integer", p->text);
    for (; *s; ++s) {
        unsigned d;
        if (digit(*s))
            d = (unsigned)(*s - '0');
        else if (*s >= 'a' && *s <= 'f')
            d = (unsigned)(*s - 'a') + 10;
        else if (*s >= 'A' && *s <= 'F')
            d = (unsigned)(*s - 'A') + 10;
        else
            d = 16;
        if (d >= base || value > (max - d) / base)
            fail(p->loc, "invalid or out-of-range integer", p->text);
        value = value * base + d;
    }
    return value;
}

uint64_t unsigned_number(Parser *p)
{
    const char *s = p->text;
    unsigned base = 10;
    uint64_t value;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        base = 16;
        s += 2;
    }
    value = digits(s, base, UINT64_MAX, p);
    next(p);
    return value;
}

int64_t number(Parser *p)
{
    const char *s = p->text;
    unsigned base = 10;
    int negative = *s == '-';
    uint64_t max = (uint64_t)INT64_MAX + (unsigned)negative;
    uint64_t value;
    if (negative)
        s++;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        base = 16;
        s += 2;
    }
    value = digits(s, base, max, p);
    next(p);
    if (negative)
        return value == max ? INT64_MIN : -(int64_t)value;
    return (int64_t)value;
}

uint64_t c_number(Parser *p, int *is_unsigned, int *is_long)
{
    char *end = p->text + strlen(p->text);
    unsigned base = p->text[0] == '0' ? 8 : 10;
    const char *s = p->text;
    uint64_t value;
    *is_unsigned = 0;
    *is_long = 0;
    while (end > p->text && strchr("uUlL", end[-1])) {
        char suffix = *--end;
        if ((suffix == 'u' || suffix == 'U') && !*is_unsigned)
            *is_unsigned = 1;
        else if ((suffix == 'l' || suffix == 'L') && !*is_long)
            *is_long = 1;
        else
            fail(p->loc, "unsupported integer suffix", p->text);
    }
    *end = 0;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        base = 16;
        s += 2;
    }
    value = digits(s, base, UINT64_MAX, p);
    if (!*is_unsigned && base != 10 &&
        (value > INT64_MAX || (!*is_long && value > INT32_MAX && value <= UINT32_MAX)))
        *is_unsigned = 1;
    if (!*is_unsigned && value > INT64_MAX)
        fail(p->loc, "signed integer literal is out of range", p->text);
    if (value > (*is_unsigned ? (uint64_t)UINT32_MAX : (uint64_t)INT32_MAX))
        *is_long = 1;
    next(p);
    return value;
}

unsigned bounded(Parser *p, unsigned max)
{
    Location loc = p->loc;
    int64_t result = number(p);
    if (result < 0 || (uint64_t)result > max)
        fail(loc, "integer outside permitted range", NULL);
    return (unsigned)result;
}
